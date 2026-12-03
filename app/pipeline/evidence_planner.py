"""Standalone read-only planning from scoped Backend evidence. No tool execution.

Draft statements are deterministic material for later generation/guarding, not a
new live response path. Legacy Planner, Guard and v1 behavior remain unchanged.
"""
import re
from dataclasses import dataclass, field, replace
from decimal import Decimal
from enum import Enum
from uuid import UUID

from pydantic import ValidationError

from ..data.history import PreparedHistory, is_contextual_followup
from ..data.options import resolve_options, variant_matches_options, variant_options_valid
from ..data.retrieval import RetrievalDecision, RetrievalQuery, RetrievalResult, SearchCoverage, VariantCoverage
from ..nlu import detect_language, extract_entities, normalize
from ..data.routing import inquiry_intent
from ..data.catalog_view import all_variants_out_of_stock, categories, price_range, product_in_stock
from ..data.price_filter import parse_price_filter
from ..data.search import search_terms
from ..layer1 import closing_kind, social_kind, split_greeting
from ..prompts.templates import t
from ..schemas import E03Intent, Intent, OWNER_REVIEW_INTENTS
from ..schemas.backend import APPLICATION_CURRENCY, BusinessInformation, InventoryState, Page, Product, ProductVariant, RetrievalStatus
from ..schemas.response import AiResponse, ReviewReason
from ..schemas.inquiry import Inquiry as PlanningInquiry  # compatibility name


class Resolution(str, Enum):
    SIMPLE_RESPONSE = "simple_response"
    BUSINESS_INFO = "business_info"
    PRODUCT_AMBIGUITY = "product_ambiguity"
    SINGLE_VARIANT = "single_variant"
    MULTIPLE_VARIANTS = "multiple_variants"
    NO_MATCH_EXHAUSTED = "no_match_exhausted"
    NO_MATCH_PARTIAL = "no_match_partial"
    MISSING_DETAIL = "missing_detail"
    INACTIVE = "inactive"
    CLARIFY = "clarify"
    UNSUPPORTED = "unsupported"
    CATALOG_LISTING = "catalog_listing"
    OUT_OF_STOCK = "out_of_stock"
    UNAVAILABLE = "unavailable"
    INVALID = "invalid"
    AUTHORIZATION_FAILED = "authorization_failed"
    SCOPE_MISMATCH = "scope_mismatch"


@dataclass(frozen=True)
class EvidenceSource:
    tool: str
    envelope_index: int | None
    path: str = field(repr=False)


@dataclass(frozen=True)
class ProductFact:
    product_id: UUID = field(repr=False)
    business_id: UUID = field(repr=False)
    name: str = field(repr=False)
    base_price: Decimal | None
    active: bool
    sellable: bool
    declared_options: tuple[tuple[str, tuple[str, ...]], ...] = field(repr=False)
    source: EvidenceSource


@dataclass(frozen=True)
class VariantFact:
    product_id: UUID = field(repr=False)
    variant_id: UUID = field(repr=False)
    option_values: tuple[tuple[str, str], ...] = field(repr=False)
    effective_price: Decimal | None
    currency: str
    inventory: InventoryState
    recorded_quantity: int | None
    active: bool
    parent_active: bool
    options_verified: bool
    source: EvidenceSource
    parent_source: EvidenceSource


@dataclass(frozen=True)
class CandidateReference:
    product_id: UUID = field(repr=False)
    variant_id: UUID | None = field(repr=False)
    origin: str
    revalidated: bool


@dataclass(frozen=True)
class GroundedStatement:
    kind: str
    text: str = field(repr=False)
    sources: tuple[EvidenceSource, ...]
    product_id: UUID | None = field(default=None, repr=False)
    variant_id: UUID | None = field(default=None, repr=False)


@dataclass(frozen=True)
class EvidencePlan:
    intent: E03Intent
    language: str
    resolution: Resolution
    products: tuple[ProductFact, ...] = field(default=(), repr=False)
    variants: tuple[VariantFact, ...] = field(default=(), repr=False)
    references: tuple[CandidateReference, ...] = field(default=(), repr=False)
    matching_variant_ids: tuple[UUID, ...] = field(default=(), repr=False)
    selected_variant_id: UUID | None = field(default=None, repr=False)
    requested_quantity: int | None = None  # customer request, never reserved inventory
    requires_clarification: bool = False
    requires_review: bool = False
    missing_facts: tuple[str, ...] = ()
    ambiguities: tuple[str, ...] = ()
    limitations: tuple[str, ...] = ()
    catalog_coverage: SearchCoverage = SearchCoverage.NOT_SEARCHED
    variant_coverage: tuple[VariantCoverage, ...] = field(default=(), repr=False)
    statements: tuple[GroundedStatement, ...] = field(default=(), repr=False)
    comparison: bool = False
    reply_focus: str = "discovery"
    show_price: bool = True
    reply_script: str = "native"
    comparison_metric: str = "preference"
    comparison_alternatives: tuple[tuple[str, tuple[str, ...]], ...] = field(default=(), repr=False)
    review_reason: ReviewReason | None = None
    allow_stock_quantity_disclosure: bool = False

    @property
    def draft(self) -> str:
        return "\n".join(statement.text for statement in self.statements)

    def to_response(self) -> AiResponse:
        """Schema-compatible deterministic draft; never creates an order candidate."""
        return AiResponse(intent=self.intent, reply=self.draft, requiresReview=self.requires_review, orderCandidate=None)


_POLICY = EvidenceSource("application_policy", None, "currency.EGP")
_TEMPLATE = EvidenceSource("deterministic_template", None, "read_only_safety")
_AUTH = {RetrievalStatus.AUTHORIZATION_FAILED, RetrievalStatus.SCOPE_MISMATCH}
_UNSUPPORTED = {Intent.ORDER_STATUS, Intent.ORDER_MODIFY, Intent.ORDER_CANCEL}
_UTILITY_HINTS = {"GUIDED_CHOICE", "BEST_SELLER", "SET_CONTENTS", "COMPOUND_PRODUCTS", "PRICE_AND_DELIVERY",
                  "IMAGE_REQUEST", "SIMPLIFY", "INCOMPLETE_CONTACT", "CALLBACK_REQUEST", "BROAD_PURCHASE"}


def _say(language, en, ar):
    return ar if language == "ar" else en


def _statement(kind, text, *sources, product_id=None, variant_id=None):
    return GroundedStatement(kind, text, sources or (_TEMPLATE,), product_id, variant_id)


def _index(result):
    """Read only typed envelopes; candidates/history cannot introduce facts.

    Later whole records replace earlier observations without merging fields.
    Product/variant identities may not change business or parent across records.
    """
    products, variants, businesses = {}, {}, []
    identities = {}
    invalid = False

    def add_product(product, source):
        nonlocal invalid
        old = identities.setdefault(("product", product.id), (product.businessId,))
        if old != (product.businessId,):
            raise PermissionError
        products[product.id] = (product, source)
        for index, variant in enumerate(product.variants):
            if variant.catalogItemId != product.id or variant.businessId != product.businessId:
                raise PermissionError
            add_variant(variant, EvidenceSource(source.tool, source.envelope_index, source.path + f".variants[{index}]"))

    def add_variant(variant, source):
        old = identities.setdefault(("variant", variant.id), (variant.businessId, variant.catalogItemId))
        if old != (variant.businessId, variant.catalogItemId):
            raise PermissionError
        variants[variant.id] = (variant, source)

    for index, outcome in enumerate(result.evidence):
        if outcome.status in _AUTH:
            raise PermissionError
        if outcome.envelope is None:
            continue
        tool, data = outcome.envelope.tool, outcome.envelope.data
        source = EvidenceSource(tool, index, "data")
        try:
            if tool == "get_product_details" and isinstance(data, Product):
                add_product(Product.model_validate(data.model_dump(mode="json")), source)
            elif tool == "get_variant_details" and isinstance(data, ProductVariant):
                add_variant(ProductVariant.model_validate(data.model_dump(mode="json")), source)
            elif tool in {"get_products", "get_product_variants"} and isinstance(data, Page):
                model = Product if tool == "get_products" else ProductVariant
                # Validate the entire page before admitting any of its records.
                parsed = Page[model].model_validate(data.model_dump(mode="json"))
                for position, item in enumerate(parsed.items):
                    item_source = EvidenceSource(tool, index, f"data.items[{position}]")
                    (add_product if model is Product else add_variant)(item, item_source)
            elif tool == "get_business_info" and isinstance(data, BusinessInformation):
                businesses.append((BusinessInformation.model_validate(data.model_dump(mode="json")), source))
            else:
                invalid = True
        except ValidationError:
            invalid = True
    business_ids = {p.businessId for p, _ in products.values()} | {v.businessId for v, _ in variants.values()} | {b.business.id for b, _ in businesses}
    if len(business_ids) > 1:
        raise PermissionError
    for variant, _ in variants.values():
        if variant.catalogItemId in products and products[variant.catalogItemId][0].businessId != variant.businessId:
            raise PermissionError
    return products, variants, businesses, invalid


def _fmt(value) -> str:
    text = format(value, "f")
    return text[:-3] if text.endswith(".00") else text


def _product_line(language, product) -> str:
    rng = price_range(product)
    if rng is None:
        return product.name
    low, high = rng
    if low == high:
        return _say(language, f"{product.name}: {_fmt(low)} EGP", f"{product.name} بـ{_fmt(low)} جنيه")
    return _say(language, f"{product.name}: {_fmt(low)}-{_fmt(high)} EGP", f"{product.name} من {_fmt(low)} لـ{_fmt(high)} جنيه")


_MAX_LISTED = 8


class EvidencePlanner:
    """Stateless injectable planner; scoped retrieval is its trusted input boundary."""
    def plan(self, inquiry: str | RetrievalQuery, result: RetrievalResult,
             history: PreparedHistory | None = None) -> EvidencePlan:
        query = PlanningInquiry(text=inquiry) if isinstance(inquiry, str) else inquiry
        language = detect_language(query.text)
        entities = extract_entities(query.text)
        intent = inquiry_intent(query)
        purchase = intent == Intent.CREATE_ORDER
        e03 = E03Intent.PURCHASE_INTENT if purchase else E03Intent.INQUIRY
        review = intent in OWNER_REVIEW_INTENTS or intent == Intent.COMPLAINT
        base = dict(intent=e03, language=language, requires_review=review,
                    requested_quantity=entities.quantity, catalog_coverage=result.catalog_coverage,
                    variant_coverage=result.variant_coverage)

        def simple(resolution, kind, en, ar, *, missing=(), limitations=()):
            references = []
            if resolution not in {Resolution.AUTHORIZATION_FAILED, Resolution.SCOPE_MISMATCH}:
                references.extend(CandidateReference(identifier, None, "request", False) for identifier in query.product_ids)
                references.extend(CandidateReference(ref.product_id, ref.variant_id, "request", False) for ref in query.variant_references)
                if history is not None and is_contextual_followup(query.text):
                    references.extend(CandidateReference(h.product_id, h.variant_id, "history", False)
                                      for h in history.references if h.product_id is not None)
            return EvidencePlan(**base, resolution=resolution, missing_facts=missing, limitations=limitations,
                                references=tuple(references),
                                requires_clarification=resolution in {Resolution.CLARIFY, Resolution.MISSING_DETAIL, Resolution.NO_MATCH_EXHAUSTED, Resolution.NO_MATCH_PARTIAL},
                                statements=(_statement(kind, _say(language, en, ar)),))

        failure = result.failure or result.status
        if failure in _AUTH or (history and history.failure in _AUTH):
            rejected = failure if failure in _AUTH else history.failure
            return simple(Resolution.AUTHORIZATION_FAILED if rejected == RetrievalStatus.AUTHORIZATION_FAILED else Resolution.SCOPE_MISMATCH,
                          "authorization_unavailable", "I cannot verify that information here.", "مش قادر أتحقق من المعلومات دي هنا.", limitations=("authorization_rejected",))
        if result.inquiry is not None and query != result.inquiry:
            return simple(Resolution.MISSING_DETAIL, "information_unverified",
                          "The requested selections changed; current matching details need verification.",
                          "الاختيارات المطلوبة اتغيرت؛ محتاج أتحقق من التفاصيل المطابقة الحالية.",
                          missing=("inquiry_selection_mismatch",), limitations=("retrieval_inquiry_mismatch",))
        if intent in OWNER_REVIEW_INTENTS or intent == Intent.COMPLAINT:
            base["intent"] = E03Intent.OTHER
            if intent == Intent.COMPLAINT:
                # A delayed-order complaint should ask for the order number; other complaints ask for details.
                delayed = bool(re.search(r"تاخر|متاخر|لسه|مجاش|late|delay|still not", normalize(query.text)))
                key = "COMPLAINT" if delayed else "COMPLAINT_GENERIC"
            else:
                key = intent.value
            return simple(Resolution.SIMPLE_RESPONSE, "owner_review", t("en", key), t("ar", key))
        conversational = intent in {Intent.GREETING, Intent.THANKYOU, Intent.SMALL_TALK, Intent.CLOSING, Intent.OUT_OF_SCOPE} or (
            intent == Intent.UNKNOWN and query.intent_hint in {"UNKNOWN", "INVALID_QUANTITY", "WHICH_PRODUCT"})
        if conversational and result.decision == RetrievalDecision.SKIP:
            base["intent"] = E03Intent.OTHER
            if intent == Intent.GREETING:
                key = social_kind(query.text) or "GREETING"
            elif intent == Intent.SMALL_TALK:
                key = social_kind(query.text) or "SMALL_TALK"
            elif intent == Intent.CLOSING:
                key = closing_kind(query.text) or "CLOSING"
            else:
                key = query.intent_hint if intent == Intent.UNKNOWN and query.intent_hint else intent.value
            return simple(Resolution.SIMPLE_RESPONSE, "hard_rule", t("en", key), t("ar", key))
        if intent == Intent.ORDER_STATUS:
            return self._order_status_plan(query, base, language)
        if intent == Intent.ORDER_MODIFY:
            return self._order_modify_plan(query, base, language)
        if query.intent_hint in _UTILITY_HINTS:
            utility = self._utility_plan(query, result, base, language)
            if utility is not None:
                return utility
        if intent == Intent.HELP:
            return simple(Resolution.SIMPLE_RESPONSE, "help", "I can help identify products and explain recorded prices and stock. I cannot create or change orders.",
                          "أقدر أساعدك تحدد المنتجات وأوضح الأسعار والمخزون المسجل. مش بقدر أنشئ أو أعدل طلبات.")
        if intent in _UNSUPPORTED or result.decision == RetrievalDecision.UNSUPPORTED:
            return simple(Resolution.UNSUPPORTED, "unsupported", "I don't have confirmed information or an action available for that.",
                          "معنديش معلومات مؤكدة أو إجراء متاح بخصوص ده.", missing=("unsupported_policy_or_action",))
        try:
            products, variants, businesses, invalid = _index(result)
        except PermissionError:
            return simple(Resolution.SCOPE_MISMATCH, "scope_mismatch", "I cannot verify that information here.",
                          "مش قادر أتحقق من المعلومات دي هنا.", limitations=("inconsistent_scope",))
        if intent == Intent.BRAND_CHECK:
            base["intent"] = E03Intent.OTHER
            base["requires_review"] = False
            if businesses:
                business, source = businesses[-1]
                text = t(language, "BRAND_CHECK", name=business.business.name)
            else:
                text, source = t(language, "BRAND_CHECK_NONAME"), _TEMPLATE
            return EvidencePlan(**base, resolution=Resolution.BUSINESS_INFO, statements=(
                _statement("business_identity", text, source),))
        if result.decision == RetrievalDecision.CATALOG:
            return self._catalog_plan(query, result, intent, products, base, language, failure)
        if result.decision == RetrievalDecision.BUSINESS:
            from ..data.business_info import business_answer, missing_business_answer
            if businesses:
                business, source = businesses[-1]
                text, review = business_answer(business, query.text, language)
            else:
                text, review, source = missing_business_answer(language), True, _TEMPLATE
            greeting, _ = split_greeting(query.text)
            if greeting:
                welcome = _say(language, "Hello!", "وعليكم السلام!" if social_kind(greeting) == "GREETING_SALAM" else "أهلاً!")
                text = welcome + " " + text
            base['requires_review'] = review
            return EvidencePlan(**base, resolution=Resolution.BUSINESS_INFO, statements=(
                _statement("business_identity", text, source),))
        limitations = ["recorded_observations_not_reservations", "no_stable_snapshot"]
        if result.inquiry is None:
            # Compatibility for earlier isolated, manually built component fixtures.
            # The assembled flow refuses results without an exact inquiry binding.
            limitations.append("unbound_retrieval_inquiry")
        if result.catalog_coverage == SearchCoverage.PARTIAL:
            limitations.append("partial_catalog_not_globally_unique")
        if result.failure:
            limitations.append("retrieval_failure")
        if invalid:
            limitations.append("invalid_evidence_omitted")
        wanted = {p.id for p in result.candidates} | set(query.product_ids) | {r.product_id for r in query.variant_references}
        wanted.update(identifier for identifier, (_, source) in products.items() if source.tool == "get_product_details")
        chosen = [(p, source) for identifier, (p, source) in products.items() if identifier in wanted]
        if not chosen:
            resolution = (Resolution.INVALID if invalid or failure == RetrievalStatus.INVALID else
                          Resolution.UNAVAILABLE if failure == RetrievalStatus.UNAVAILABLE else
                          Resolution.MISSING_DETAIL if wanted or any(v.catalogItemId not in products for v, _ in variants.values()) else
                          Resolution.NO_MATCH_EXHAUSTED if result.catalog_coverage == SearchCoverage.EXHAUSTED else Resolution.NO_MATCH_PARTIAL)
            unavailable = resolution in {Resolution.UNAVAILABLE, Resolution.INVALID}
            if query.intent_hint == "PRODUCT_GUESS" and businesses and not wanted:
                from ..data.business_info import business_answer
                answer, needs_review = business_answer(businesses[-1][0], query.text, language)
                if not needs_review:
                    return EvidencePlan(**base, resolution=Resolution.BUSINESS_INFO, statements=(
                        _statement("business_identity", answer, businesses[-1][1]),))
            has_refs = bool(query.product_ids or query.variant_references or query.option_alternatives or
                            (history is not None and is_contextual_followup(query.text)) or
                            re.search(r"\b(?:vs|versus|compare|comparison|between)\b|قارن|مقارنه|بين|ولا", normalize(query.text)))
            if (resolution in {Resolution.NO_MATCH_EXHAUSTED, Resolution.NO_MATCH_PARTIAL} and not wanted and not has_refs
                    and any(product_in_stock(p) for p in result.catalog_sample)):
                return self._no_match_plan(base, result, products, language, resolution, tuple(limitations))
            return simple(resolution, "information_unverified",
                          "Current product information could not be verified." if unavailable else "I couldn't verify a matching product in the retrieved information. Which product do you mean?",
                          "مش قادر أتحقق من معلومات المنتج الحالية." if unavailable else "مش قادر أتحقق من منتج مطابق في المعلومات اللي وصلت. تقصد أنهي منتج؟",
                          missing=("product_detail",), limitations=tuple(limitations))
        if len(chosen) == 1 and all_variants_out_of_stock(chosen[0][0]):
            return self._out_of_stock_plan(base, result, products, chosen[0], language, tuple(limitations), purchase)
        product_facts, variant_facts, statements, missing, ambiguities = [], [], [], [], []
        matching = []
        inactive_match = False
        active_products = [p for p, _ in chosen if p.isActive]
        coverage = {item.product_id: item.coverage for item in result.variant_coverage}
        explicit_variants = {ref.variant_id for ref in query.variant_references}
        for product, source in chosen:
            product_facts.append(ProductFact(product.id, product.businessId, product.name, product.basePrice,
                                            product.isActive, product.isSellable,
                                            tuple((k, tuple(v)) for k, v in product.options.items()), source))
            statements.append(_statement("product_identity", _say(language, f'Product: "{product.name}".', f'المنتج: "{product.name}".'), source, product_id=product.id))
            if not product.isActive:
                statements.append(_statement("inactive_product", _say(language, "This product is inactive; it is not offered for purchase.", "المنتج ده غير نشط ومش معروض للشراء."), source, product_id=product.id))
            selection = resolve_options(product, query.text, query.option_values, query.option_alternatives)
            if selection.unresolved:
                ambiguities.append("unresolved_option_request")
            observations = [(v, s) for v, s in variants.values() if v.catalogItemId == product.id]
            if not observations:
                missing.append("variant_detail")
            for variant, variant_source in observations:
                verified_options = variant_options_valid(product, variant)
                variant_facts.append(VariantFact(product.id, variant.id, tuple(variant.optionValues.items()), variant.effectivePrice,
                                                 APPLICATION_CURRENCY, variant.inventory_state, variant.stockQuantity,
                                                 variant.isActive, product.isActive, verified_options, variant_source, source))
                relevant = not explicit_variants or variant.id in explicit_variants
                matched = relevant and variant_matches_options(product, variant, selection)
                if relevant and not verified_options:
                    missing.append("variant_option_metadata")
                if matched or (relevant and not selection.values):
                    if variant.effectivePrice is None:
                        missing.append("variant_price")
                    if not variant.trackInventory:
                        missing.append("confirmed_availability")
                if matched and (not product.isActive or not variant.isActive):
                    inactive_match = True
                    if product.isActive:
                        statements.append(_statement("inactive_variant", _say(language, "This matching variant is inactive; it is not offered for purchase.",
                            "الاختيار المطابق ده غير نشط ومش معروض للشراء."), source, variant_source, product_id=product.id, variant_id=variant.id))
                if matched and product.isActive and variant.isActive:
                    matching.append(variant.id)
                if not product.isActive or not variant.isActive:
                    continue
                if not matched:
                    continue
                label = ", ".join(f'{k}="{v}"' for k, v in variant.optionValues.items())
                price = (f"{variant.effectivePrice:.2f} EGP" if variant.effectivePrice is not None else
                         _say(language, "price unconfirmed", "السعر غير مؤكد"))
                inventory = (_say(language, "recorded stock: 0; no recorded stock remains", "الكمية المسجلة: 0؛ مفيش مخزون مسجل متبقي") if variant.trackInventory and variant.stockQuantity == 0 else
                             _say(language, f"recorded stock: {variant.stockQuantity}", f"الكمية المسجلة: {variant.stockQuantity}")
                             if variant.trackInventory else _say(language, "inventory untracked; availability unconfirmed", "المخزون غير متتبع والتوافر غير مؤكد"))
                statements.append(_statement("variant_observation", f'"{product.name}" [{label}]: {price}; {inventory}.',
                                             source, variant_source, _POLICY, product_id=product.id, variant_id=variant.id))
            if coverage.get(product.id, SearchCoverage.NOT_SEARCHED) != SearchCoverage.EXHAUSTED:
                limitations.append("variant_search_incomplete")
            if not product.isSellable:
                limitations.append("product_not_metadata_sellable")
        followup = is_contextual_followup(query.text)
        if history is not None and followup:
            limitations.append("provisional_history")
        references = [CandidateReference(p.id, None, "retrieval", p.id in products) for p in result.candidates]
        if history is not None and followup:
            references.extend(CandidateReference(h.product_id, h.variant_id, "history",
                h.product_id in products and (h.variant_id is None or h.variant_id in variants and variants[h.variant_id][0].catalogItemId == h.product_id))
                for h in history.references if h.product_id is not None)
        if len(active_products) > 1:
            resolution = Resolution.PRODUCT_AMBIGUITY
            ambiguities.append("multiple_products")
        elif not active_products:
            resolution = Resolution.INACTIVE
        elif selection.unresolved:
            resolution = Resolution.CLARIFY
        elif len(matching) == 1:
            resolution = Resolution.SINGLE_VARIANT
        elif len(matching) > 1:
            resolution = Resolution.MULTIPLE_VARIANTS
            ambiguities.append("multiple_variants")
        elif inactive_match:
            resolution = Resolution.INACTIVE
        elif "variant_option_metadata" in missing:
            resolution = Resolution.MISSING_DETAIL
        elif not variant_facts:
            resolution = Resolution.MISSING_DETAIL
        elif all(not v.active for v in variant_facts):
            resolution = Resolution.INACTIVE
        else:
            resolution = Resolution.NO_MATCH_EXHAUSTED if all(coverage.get(p.id) == SearchCoverage.EXHAUSTED for p in active_products) else Resolution.NO_MATCH_PARTIAL
        clarify = bool(result.needs_clarification or followup or ambiguities or len(matching) != 1
                       or result.catalog_coverage == SearchCoverage.PARTIAL or missing or result.failure or invalid
                       or (not explicit_variants and any(coverage.get(p.id) != SearchCoverage.EXHAUSTED for p in active_products)))
        if not explicit_variants and any(p.options and not resolve_options(p, query.text, query.option_values, query.option_alternatives).values for p in active_products):
            clarify = True
        if clarify:
            keys = [key for product in active_products for key in product.options
                    if key not in dict(resolve_options(product, query.text, query.option_values, query.option_alternatives).values)]
            question = (_say(language, "Which product do you mean?", "تقصد أنهي منتج؟") if len(active_products) != 1 or followup or result.catalog_coverage == SearchCoverage.PARTIAL else
                        _say(language, "Please specify " + ", ".join(dict.fromkeys(keys)) + ".", "ممكن تحدد " + "، ".join(dict.fromkeys(keys)) + "؟") if keys else
                        _say(language, "Current variant details could not be fully verified.", "مش قادر أتحقق من كل تفاصيل الاختيار الحالي.") if missing or result.failure or invalid else
                        _say(language, "Which variant do you mean? Availability is unconfirmed.", "تقصد أنهي اختيار؟ التوافر غير مؤكد."))
            statements.append(_statement("clarification", question))
        statements.append(_statement("observation_limit", _say(language, "Recorded information only; stock may change. No reservation is made.",
                                      "دي بيانات مسجلة؛ المخزون ممكن يتغير، ومفيش حجز.")))
        selected_fact = next((v for v in variant_facts if len(matching) == 1 and v.variant_id == matching[0]), None)
        selected = matching[0] if (selected_fact and not clarify and active_products[0].isSellable
                                   and selected_fact.effective_price is not None and selected_fact.inventory == InventoryState.RECORDED_POSITIVE) else None
        return EvidencePlan(**base, resolution=resolution, products=tuple(product_facts), variants=tuple(variant_facts),
                            references=tuple(references), matching_variant_ids=tuple(matching), selected_variant_id=selected,
                            requires_clarification=clarify, missing_facts=tuple(dict.fromkeys(missing)),
                            ambiguities=tuple(dict.fromkeys(ambiguities)), limitations=tuple(dict.fromkeys(limitations)),
                            statements=tuple(statements))

    # ------------------------------------------------------------------ catalog-wide replies (no selector needed)

    @staticmethod
    def _fact(product, source):
        return ProductFact(product.id, product.businessId, product.name, product.basePrice, product.isActive,
                           product.isSellable, tuple((k, tuple(v)) for k, v in product.options.items()), source)

    def _listing(self, language, products, index, limit=_MAX_LISTED):
        facts, statements = [], []
        for product in products[:limit]:
            if product.id not in index:
                continue
            source = index[product.id][1]
            facts.append(self._fact(product, source))
            statements.append(_statement("catalog_listing", _product_line(language, product), source, product_id=product.id))
        return facts, statements

    def _catalog_plan(self, query, result, intent, index, base, language, failure):
        sample = [p for p in result.catalog_sample if product_in_stock(p)]
        base = {**base, "intent": E03Intent.INQUIRY}

        def plain(kind, text, resolution=Resolution.SIMPLE_RESPONSE):
            return EvidencePlan(**base, resolution=resolution, statements=(_statement(kind, text),))

        if query.intent_hint == "PRODUCT_COMPARISON":
            if result.failure:
                return plain("information_unverified", _say(language, "I couldn't verify the products for that comparison.",
                                                               "مش قادر أتحقق من بيانات المنتجين للمقارنة."), Resolution.UNAVAILABLE)
            focus = tuple(dict.fromkeys(result.catalog_focus))
            if len(focus) != 2 or any(identifier not in index for identifier in focus):
                return plain("clarification", _say(language, "Which two products would you like to compare?",
                                                    "تحب تقارن بين أنهي منتجين؟"))
            compared = [index[identifier][0] for identifier in focus]
            facts, lines = self._listing(language, compared, index)
            for position, product in enumerate(compared):
                if all_variants_out_of_stock(product):
                    availability = _say(language, "Out of stock.", "خلص من المخزون.")
                elif product.isSellable and any(v.isActive and v.trackInventory and v.stockQuantity for v in product.variants):
                    availability = _say(language, "In stock.", "متاح في المخزون.")
                else:
                    availability = _say(language, "Availability needs checking.", "التوفر محتاج تأكيد.")
                lines[position] = replace(lines[position], text=f"{lines[position].text}. {availability}")
            return EvidencePlan(**base, resolution=Resolution.CATALOG_LISTING, products=tuple(facts),
                                requires_clarification=True,
                                statements=(*lines, _statement("clarification", _say(
                                    language,
                                    "Who is the gift for, or what will it be used for? I can help you choose.",
                                    "لمين الهدية أو الاستخدام إيه؟ أقدر أساعدك تختار."))))

        if not result.catalog_sample:
            if failure in {RetrievalStatus.UNAVAILABLE, RetrievalStatus.INVALID} or result.failure:
                return EvidencePlan(**base, resolution=Resolution.UNAVAILABLE, limitations=("retrieval_failure",), statements=(
                    _statement("information_unverified", _say(language, "Current product information could not be verified.",
                                                              "مش قادر أتحقق من معلومات المنتجات الحالية."), _TEMPLATE),))
            return plain("hard_rule", t(language, "CATALOG_EMPTY"))
        if intent == Intent.PRICE_FILTER and parse_price_filter(query.text) is not None:
            return self._price_plan(query, result, sample, index, base, language)
        if intent == Intent.DISCOVERY:
            focus = [p for p in sample if p.id in set(result.catalog_focus)] or []
            shown = focus or sample
            facts, lines = self._listing(language, shown, index, limit=5)
            statements = []
            cats = categories(sample)
            if cats and not focus:
                statements.append(_statement("hard_rule", t(language, "CATEGORIES_LINE", items=_say(language, ", ", "، ").join(cats))))
            if lines:
                statements.append(_statement("hard_rule", t(language, "CATALOG_HEADER")))
                statements.extend(lines)
            statements.append(_statement("clarification" if not focus else "hard_rule", t(language, "DISCOVERY_ASK")))
            return EvidencePlan(**base, resolution=Resolution.CATALOG_LISTING, products=tuple(facts), statements=tuple(statements))
        facts, lines = self._listing(language, sample, index)
        if not lines:
            return plain("hard_rule", t(language, "CATALOG_EMPTY"))
        statements = [_statement("hard_rule", t(language, "CATALOG_HEADER")), *lines]
        if len(sample) > len(lines):
            statements.append(_statement("hard_rule", t(language, "CATALOG_MORE")))
        return EvidencePlan(**base, resolution=Resolution.CATALOG_LISTING, products=tuple(facts), statements=tuple(statements))

    def _price_plan(self, query, result, sample, index, base, language):
        flt = parse_price_filter(query.text)
        pool = sample
        if flt is not None and flt.terms:
            focus = set(result.catalog_focus)
            pool = [p for p in sample if p.id in focus]
        priced = [(price_range(p), p) for p in pool]
        priced = [(rng, p) for rng, p in priced if rng is not None]
        if flt is None or not priced:
            return EvidencePlan(**base, resolution=Resolution.SIMPLE_RESPONSE,
                                statements=(_statement("hard_rule", t(language, "PRICE_NONE")),))

        def single(key, ordered):
            idx = 0 if key == "PRICE_CHEAPEST" else 1
            ties = [p for rng, p in ordered if rng[idx] == ordered[0][0][idx]][:3]
            facts, lines = self._listing(language, ties, index)
            text = _say(language, " / ", " ، ").join(line.text for line in lines)
            first = lines[0]
            return EvidencePlan(**base, resolution=Resolution.CATALOG_LISTING, products=tuple(facts), statements=(
                _statement("catalog_listing", t(language, key, line=text), *first.sources, product_id=first.product_id),))

        if flt.mode == "cheapest":
            return single("PRICE_CHEAPEST", sorted(priced, key=lambda x: x[0][0]))
        if flt.mode == "most_expensive":
            return single("PRICE_PRICIEST", sorted(priced, key=lambda x: -x[0][1]))
        if flt.mode == "range" and flt.max_amount is not None:
            low, high = flt.amount, flt.max_amount
            hits = sorted([(r, p) for r, p in priced if r[0] >= low and r[1] <= high], key=lambda x: x[0][0])
            header = t(language, "PRICE_RANGE", low=_fmt(low), high=_fmt(high))
            if not hits:
                return EvidencePlan(**base, resolution=Resolution.SIMPLE_RESPONSE,
                                    statements=(_statement("hard_rule", t(language, "PRICE_NONE")),))
            facts, lines = self._listing(language, [p for _, p in hits], index)
            return EvidencePlan(**base, resolution=Resolution.CATALOG_LISTING, products=tuple(facts),
                                statements=(_statement("hard_rule", header), *lines))
        limit = flt.amount
        if flt.mode == "under":
            hits = sorted([(r, p) for r, p in priced if r[0] < limit], key=lambda x: x[0][0])
            header = t(language, "PRICE_UNDER", limit=_fmt(limit))
        else:
            hits = sorted([(r, p) for r, p in priced if r[1] > limit], key=lambda x: x[0][1])
            header = t(language, "PRICE_ABOVE", limit=_fmt(limit))
        if not hits:
            statements = [_statement("hard_rule", t(language, "PRICE_NONE"))]
            facts = []
            if flt.mode == "under":
                cheapest = sorted(priced, key=lambda x: x[0][0])[0][1]
                facts, lines = self._listing(language, [cheapest], index)
                if lines:
                    statements.append(_statement("catalog_listing", t(language, "PRICE_CHEAPEST", line=lines[0].text),
                                                 *lines[0].sources, product_id=lines[0].product_id))
            return EvidencePlan(**base, resolution=Resolution.CATALOG_LISTING, products=tuple(facts), statements=tuple(statements))
        facts, lines = self._listing(language, [p for _, p in hits], index)
        return EvidencePlan(**base, resolution=Resolution.CATALOG_LISTING, products=tuple(facts),
                            statements=(_statement("hard_rule", header), *lines))

    def _order_status_plan(self, query, base, language):
        references = re.findall(r"\d{2,}", normalize(query.text))
        reference = references[-1] if references else None
        if reference:
            text = _say(language,
                        f"I don't have order-status access right now, so I can't verify order {reference}. "
                        "Could you confirm the order number or send the correct one?",
                        f"معنديش وصول لحالة الطلبات دلوقتي، فمش قادر أتأكد من طلب رقم {reference}. "
                        "ممكن تتأكد من الرقم أو تبعتلي رقم الطلب الصحيح؟")
        else:
            text = _say(language, "Could you send me the order number so I can help with it?",
                        "ممكن تبعتلي رقم الطلب عشان أقدر أساعدك فيه؟")
        return EvidencePlan(**{**base, "requires_review": True}, resolution=Resolution.SIMPLE_RESPONSE,
                            missing_facts=("order_status_lookup_unavailable",),
                            statements=(_statement("hard_rule", text),))

    def _order_modify_plan(self, query, base, language):
        text = _say(language,
                    "Changing an order after it is placed needs the store owner to approve it. "
                    "Could you write the change you need in detail?",
                    "تعديل الطلب بعد تسجيله محتاج صاحب المحل يأكده بنفسه. "
                    "ممكن تكتبلي التعديل المطلوب بالتفصيل؟")
        return EvidencePlan(**{**base, "requires_review": True}, resolution=Resolution.SIMPLE_RESPONSE,
                            missing_facts=("post_order_change_requires_owner",),
                            statements=(_statement("hard_rule", text),))

    @staticmethod
    def _best_product(products, terms, *, available_only=True):
        best = None
        best_score = 0
        for product, source in products.values():
            if available_only and (not product.isActive or not product_in_stock(product)):
                continue
            category = str((product.attributes or {}).get("category") or "")
            haystack = normalize(" ".join(part for part in (product.name, category, product.description or "") if part))
            score = sum(1 for term in terms if term in haystack)
            if score > best_score:
                best, best_score = (product, source), score
        return best

    def _compound_products(self, products, text, limit=2):
        terms = [term for term in search_terms(text)
                 if term not in {"بكام", "بكم", "سعر", "price", "cost", "الاتنين", "both", "total", "اجمالي", "إجمالي"}]
        remaining = set(terms)
        chosen, seen = [], set()
        while len(chosen) < limit and remaining:
            best, best_score, best_matched = None, 0, set()
            for product, source in products.values():
                if product.id in seen or not product.isActive or not product_in_stock(product):
                    continue
                category = str((product.attributes or {}).get("category") or "")
                haystack = normalize(" ".join(part for part in (product.name, category, product.description or "") if part))
                matched = {term for term in remaining if term in haystack}
                if len(matched) > best_score:
                    best, best_score, best_matched = (product, source), len(matched), matched
            if best is None or not best_matched:
                break
            chosen.append(best)
            seen.add(best[0].id)
            remaining -= best_matched
        return chosen

    def _utility_plan(self, query, result, base, language):
        hint = query.intent_hint
        ar = language == "ar"

        def message(kind, text, *, review=False, resolution=Resolution.SIMPLE_RESPONSE,
                    clarification=False, missing=(), facts=(), statements=()):
            return EvidencePlan(**{**base, "requires_review": review}, resolution=resolution,
                                products=tuple(facts), requires_clarification=clarification,
                                missing_facts=tuple(missing), statements=tuple(statements) or
                                (_statement(kind, text),))

        if hint == "IMAGE_REQUEST":
            return message("hard_rule", _say(
                language,
                "I can't send product photos from here. If you need a photo, I can pass your request to the store owner.",
                "مش قادر أبعت صور من هنا. لو محتاج صورة المنتج، ممكن أحول طلبك لصاحب المحل يبعتهالك."),
                review=True, missing=("image_delivery_unavailable",))
        if hint == "SIMPLIFY":
            return message("clarification", _say(
                language,
                "No problem, let me simplify it. What would you like me to explain: the products, prices, delivery, or how to order?",
                "تمام، هحاول أبسطها. تحب أوضحلك إيه بالظبط: المنتجات، الأسعار، التوصيل، ولا طريقة الطلب؟"))
        if hint == "INCOMPLETE_CONTACT":
            return message("clarification", _say(
                language,
                "The mobile number you sent looks incomplete. Could you send the full number so we can contact you?",
                "رقم الموبايل اللي كتبته ناقص. ممكن تبعتلي الرقم كامل عشان نقدر نتواصل معاك؟"))
        if hint == "CALLBACK_REQUEST":
            return message("hard_rule", _say(
                language,
                "Sure, I can record a callback request. Could you send me your full mobile number?",
                "تمام، أقدر أسجل طلب تواصل. ممكن تبعتلي رقم الموبايل الكامل؟"), review=True,
                missing=("contact_number",))
        if hint == "BROAD_PURCHASE":
            return message("clarification", _say(
                language,
                "Sure! To prepare your order, tell me exactly which products you want and how many of each.",
                "تمام! عشان أجهز طلبك، قولي تحب تطلب أنهي منتجات بالظبط وكام قطعة من كل واحد."),
                clarification=True, resolution=Resolution.CLARIFY)
        try:
            products, variants, businesses, invalid = _index(result)
        except PermissionError:
            return None
        available = [(product, source) for product, source in products.values()
                     if product.isActive and product_in_stock(product)]
        if not available:
            available = [(product, None) for product in result.catalog_sample
                         if product.isActive and product_in_stock(product) and product.id in products]
            available = [(product, products[product.id][1]) for product, _ in available]

        if hint == "SET_CONTENTS":
            terms = [term for term in search_terms(query.text)
                     if term not in {"جوه", "داخل", "في", "اللي", "ايه", "اي", "ايش", "طقم", "set", "contents", "of",
                                     "محتويات", "بوكس", "box"}]
            def score(item):
                product, _ = item
                haystack = normalize(product.name + " " + (product.description or ""))
                return sum(1 for term in terms if term in haystack)
            sets = [(product, source) for product, source in products.values()
                    if "طقم" in normalize(product.name) or "set" in normalize(product.name)]
            pool = sets or available or list(products.values())
            if not pool:
                return None
            product, source = max(pool, key=score)
            description = (product.description or "").strip()
            text = (f"{product.name}. {description}" if description else
                    f"{product.name}. " + ("الوصف المسجل مش متاح." if ar else "No recorded description is available."))
            facts = [self._fact(product, source)]
            statements = [_statement("catalog_listing", text, source, product_id=product.id)]
            return EvidencePlan(**base, resolution=Resolution.CATALOG_LISTING, products=tuple(facts),
                                statements=tuple(statements))

        if hint == "COMPOUND_PRODUCTS":
            chosen = self._compound_products(products, query.text, limit=2)
            if len(chosen) < 2:
                return None
            facts, statements, lows, highs = [], [], [], []
            for product, source in chosen:
                facts.append(self._fact(product, source))
                statements.append(_statement("catalog_listing", _product_line(language, product), source,
                                             product_id=product.id))
                rng = price_range(product)
                if rng is not None:
                    lows.append(rng[0])
                    highs.append(rng[1])
            if len(lows) == len(chosen):
                low, high = sum(lows), sum(highs)
                total = (_say(language, f"Total: {_fmt(low)} EGP.", f"الإجمالي: {_fmt(low)} جنيه.")
                         if low == high else
                         _say(language, f"Estimated total: {_fmt(low)}-{_fmt(high)} EGP.",
                              f"الإجمالي التقريبي: من {_fmt(low)} لـ{_fmt(high)} جنيه."))
                statements.append(_statement("hard_rule", total))
            return EvidencePlan(**base, resolution=Resolution.CATALOG_LISTING, products=tuple(facts),
                                statements=tuple(statements))

        if hint == "PRICE_AND_DELIVERY":
            from ..data.business_info import business_answer, missing_business_answer
            terms = [term for term in search_terms(query.text)
                     if term not in {"توصيل", "شحن", "delivery", "shipping", "بكام", "بكم", "سعر", "price", "cost"}]
            found = self._best_product(products, terms) or self._best_product(products, terms, available_only=False)
            if found is None:
                return None
            product, source = found
            facts = [self._fact(product, source)]
            statements = [_statement("catalog_listing", _product_line(language, product), source,
                                     product_id=product.id)]
            review = False
            if businesses:
                business, business_source = businesses[-1]
                text, missing = business_answer(business, query.text, language)
                if missing:
                    text = _say(language,
                                "Delivery information isn't recorded for this store, so the owner needs to confirm it.",
                                "معلومات التوصيل مش متسجلة عندي، فمحتاج صاحب المحل يأكدها.")
                    review = True
            else:
                text, business_source = missing_business_answer(language), _TEMPLATE
                review = True
            statements.append(_statement("business_identity", text, business_source))
            return EvidencePlan(**{**base, "requires_review": review}, resolution=Resolution.SIMPLE_RESPONSE,
                                products=tuple(facts), statements=tuple(statements))

        if hint == "BEST_SELLER":
            lines = [statement for statement in self._listing(language, [p for p, _ in available], products, limit=3)[1]]
            intro = _say(language,
                         "I don't have recorded sales data, so I can't honestly name a best-seller. Here's what's available:",
                         "معنديش بيانات مبيعات مسجلة عندي، فمش هقدر أقولك الأكثر مبيعًا بصدق. بس من المتاح عندنا:")
            facts = self._listing(language, [p for p, _ in available], products, limit=3)[0]
            return EvidencePlan(**base, resolution=Resolution.CATALOG_LISTING, products=tuple(facts),
                                statements=(_statement("hard_rule", intro), *lines))

        if hint == "GUIDED_CHOICE":
            picks, categories = [], set()
            for product, source in available:
                category = (product.attributes or {}).get("category")
                if not picks or category not in categories:
                    picks.append((product, source))
                    categories.add(category)
                if len(picks) == 2:
                    break
            if len(picks) < 2:
                for item in available:
                    if item not in picks:
                        picks.append(item)
                    if len(picks) == 2:
                        break
            facts, lines = self._listing(language, [p for p, _ in picks], products, limit=2)
            question = _say(language,
                            "Sure, I can help you choose. What will you use it for, and roughly what budget?",
                            "أكيد أساعدك تختار. تحب تقولي استخدامها إيه وميزانيتك تقريبًا كام؟")
            header = _say(language, "Here's what's available:", "من المتاح عندنا:")
            return EvidencePlan(**base, resolution=Resolution.CATALOG_LISTING, products=tuple(facts),
                                requires_clarification=True,
                                statements=(_statement("hard_rule", header), *lines,
                                            _statement("clarification", question)))
        return None

    def _out_of_stock_plan(self, base, result, index, chosen, language, limitations, purchase=False):
        product, source = chosen
        base = {**base, "intent": E03Intent.PURCHASE_INTENT if purchase else E03Intent.INQUIRY}
        alternatives = [p for p in result.catalog_sample if p.id != product.id and product_in_stock(p)]
        facts = [self._fact(product, source)]
        statements = [_statement("out_of_stock", t(language, "OUT_OF_STOCK_PRODUCT", name=product.name), source, product_id=product.id)]
        alt_facts, lines = self._listing(language, alternatives, index, limit=4)
        if lines:
            facts += alt_facts
            statements += [_statement("hard_rule", t(language, "IN_STOCK_ALTERNATIVES")), *lines]
        return EvidencePlan(**base, resolution=Resolution.OUT_OF_STOCK, products=tuple(facts), limitations=limitations,
                            statements=tuple(statements))

    def _no_match_plan(self, base, result, index, language, resolution, limitations):
        sample = [p for p in result.catalog_sample if product_in_stock(p)]
        facts, lines = self._listing(language, sample, index, limit=5)
        text = t(language, "NO_MATCH_SUGGEST" if lines else "NO_MATCH_PLAIN")
        return EvidencePlan(**base, resolution=resolution, products=tuple(facts), requires_clarification=True,
                            missing_facts=("product_detail",), limitations=limitations,
                            statements=(_statement("information_unverified", text), *lines))
