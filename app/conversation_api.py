"""On-demand authorized history and request-local selector reconstruction.

Uses ChatSession, never an independent conversation engine or global registry.
Only customer messages reconstruct selectors, using fresh scoped product reads.
"""
from copy import deepcopy
import hmac
import logging
import re
from dataclasses import replace
from decimal import Decimal
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictStr, model_validator, field_validator

from .chat.application import ChatSession
from .chat.understanding import ConversationInterpreter,needs_conversation_history,rules_meaning,Selection
from .chat.understanding import declines_selection, has_letters, pick_shown_product, ordinal_index
from .chat.natural import NaturalResponder
from .data.search import product_anchors, search_terms
from .data.routing import route_current_inquiry
from .schemas import Intent
from .layer1 import layer1_intent
from .nlu import is_pure_confirmation, extract_entities, normalize
from .clients.backend_client import PRODUCT_TOOLS,CONVERSATION_TOOLS
from .data.history import HistoryService,HistoryCoverage,HistoryLimits
from .schemas.backend import Identifier, ExpectedScope, RetrievalOutcome, RetrievalStatus
from .pipeline.order_manager import OrderManager
from .schemas.order_draft import (
    OrderDraft, OrderDraftItem, OrderStage, CheckoutConfirmation, ConfirmedOrder,
    is_backend_checkout_confirmation,
)


logger = logging.getLogger("brandora.conversation")

# One HTTP request may legitimately read history pages, the catalog page and a handful of products while it
# rebuilds selector context; every read is cached per request, so this bounds distinct Backend reads only.
REQUEST_CALL_LIMIT = 24
# Real chats pass 60 rows quickly; a PARTIAL history disables selector context, so allow a longer window.
CONVERSATION_HISTORY_LIMITS = HistoryLimits(max_pages=5, max_messages=100, max_characters=24000,
                                            max_elapsed_seconds=8.0)
_BROWSE_SKIP = frozenset({Intent.GREETING, Intent.THANKYOU, Intent.SMALL_TALK, Intent.HUMAN_HANDOFF,
                          Intent.OUT_OF_SCOPE, Intent.HELP})


class HistoryEntry(BaseModel):
    model_config = ConfigDict(extra="forbid",frozen=True)
    id: Identifier
    senderType: Literal["CUSTOMER","AI","OWNER"]
    content: StrictStr = Field(min_length=1,max_length=2000,repr=False)

    @field_validator("content")
    @classmethod
    def nonblank(cls,value):
        if not value.strip():
            raise ValueError("History content must not be blank")
        return value


class ConversationFields(BaseModel):
    customerId: Identifier
    conversationId: Identifier
    history: list[HistoryEntry] = Field(default_factory=list,max_length=16,repr=False)
    historyStatus: Literal["complete","partial","unavailable"] = "unavailable"

    @model_validator(mode="after")
    def bounded_history(self):
        if sum(len(row.content) for row in self.history) > 12000:
            raise ValueError("History character budget exceeded")
        if self.historyStatus == "unavailable" and self.history:
            raise ValueError("Unavailable history must be empty")
        seen={}
        for row in self.history:
            value=(row.senderType,row.content)
            if row.id in seen and seen[row.id] != value:
                raise ValueError("Conflicting history message identity")
            seen[row.id]=value
            if row.id == self.messageId and value != ("CUSTOMER",self.message):
                raise ValueError("Current history message conflicts with request")
        return self


class ConversationIdentityFields(BaseModel):
    customerId: Identifier
    conversationId: Identifier


class RequestProductData:
    """One HTTP request's budget/cache, shared by bounded selector replay/current turn.

    Cache entries are current Backend observations fetched within this request,
    never facts supplied by historical prose. No credentials in diagnostic repr.
    """
    def __init__(self,data,scope,token,*,allowed_tools=PRODUCT_TOOLS):
        self._data,self._scope,self._token=data,scope,token
        self._cache={}
        self.calls=0
        self.purchase_draft=None
        self.has_purchase_draft=False
        self.order_draft=None
        self.has_order_draft=False
        self._allowed_tools=allowed_tools

    def __getattr__(self,name):
        if name not in self._allowed_tools:
            async def denied(*args,**kwargs):
                return RetrievalOutcome(status=RetrievalStatus.INVALID,error="unsupported_tool")
            return denied
        async def read(*args,scope,context_token,**trusted_arguments):
            if scope != self._scope or not hmac.compare_digest(context_token,self._token):
                return RetrievalOutcome(status=RetrievalStatus.SCOPE_MISMATCH,error="scope_mismatch")
            if name == 'confirm_customer_order':
                # Writes are not cached or replayed automatically. Backend uniqueness
                # owns idempotency, including an uncertain transport outcome.
                if self.calls >= REQUEST_CALL_LIMIT:
                    return RetrievalOutcome(status=RetrievalStatus.UNAVAILABLE,error="request_call_limit")
                self.calls += 1
                return await self._data.confirm_customer_order(*args, scope=scope, context_token=context_token)
            key=(name,args,tuple(sorted(trusted_arguments.items())))
            if key in self._cache:
                return deepcopy(self._cache[key])
            if self.calls >= REQUEST_CALL_LIMIT:
                return RetrievalOutcome(status=RetrievalStatus.UNAVAILABLE,error="request_call_limit")
            self.calls+=1
            value=await getattr(self._data,name)(*args,scope=scope,context_token=context_token,**trusted_arguments)
            if value.envelope is not None:
                if name == 'get_conversation_history':
                    page = value.envelope.data
                    self.has_purchase_draft = 'purchaseDraft' in page.model_fields_set
                    self.purchase_draft = page.purchaseDraft
                    self.has_order_draft = 'orderDraft' in page.model_fields_set
                    self.order_draft = page.orderDraft
                self._cache[key]=deepcopy(value)
            return value
        return read


def _log_failure(stage, error):
    """Diagnostics without customer text: exception type and the innermost source line only."""
    tb = error.__traceback__
    while tb is not None and tb.tb_next is not None:
        tb = tb.tb_next
    where = f"{tb.tb_frame.f_code.co_filename.rsplit('/',1)[-1]}:{tb.tb_lineno}" if tb else "?"
    logger.error("conversation stage=%s failed type=%s at=%s", stage, type(error).__name__, where)


def check_authorization(execution):
    if execution.retrieval.failure in {RetrievalStatus.AUTHORIZATION_FAILED,RetrievalStatus.SCOPE_MISMATCH}:
        raise HTTPException(403,"Backend authorization rejected")


# "أنا عايز أطلب" / "انا في شبين" must not become a customer name.
_NOT_NAME_WORDS = frozenset(normalize(w) for w in (
    "عايز عايزه عايزة عاوز عاوزه عاوزة محتاج محتاجه محتاجة هاخد اخد اطلب طلب اوردر في من ف عند مش لسه بس تمام موافق "
    "اكد اشتري اشتريت عاملة عامل ساكن ساكنة بسأل اسأل هل ممكن لو كنت want need order buy from at in live").split())


def _customer_slots(texts):
    """Extract only customer-provided slots; catalog facts never come from text."""
    slots = {"customerName": None, "customerPhone": None, "shippingAddress": None, "notes": None}
    for text in texts:
        text = re.sub(r"\d", lambda match: str(int(match.group())), text)
        phone = re.search(r"(?<!\d)(?:\+?20|0)1[0125]\d{8}(?!\d)", text.replace(" ", ""))
        if phone:
            digits = phone.group(0).lstrip('+')
            slots["customerPhone"] = '20' + digits[1:] if digits.startswith('01') else digits
        else:
            international = re.search(r"(?:phone|رقمي|رقم الهاتف)\s*(?:is|هو)?\s*[:：-]?\s*\+?([1-9][0-9 ]{7,20})", text, re.I)
            if international:
                digits = international.group(1).replace(' ', '')
                if re.fullmatch(r'[1-9][0-9]{7,14}', digits):
                    slots['customerPhone'] = digits
        name = re.search(r"(?<!\w)(?:my name is|i am|i'm|اسمي|الاسم|معاك|معاكم|معاكي|أنا|انا|أنى|انى)(?!\w)\s*[:：-]?\s*(?:اسمي\s*)?(.+)", text, re.I)
        if name and not _NOT_NAME_WORDS & set(normalize(name.group(1)).split()):
            value = re.split(r"\s+(?:و?(?:العنوان|عنواني|رقمي|تليفوني)|(?:my )?(?:address|phone)\b)|[,،\n]", name.group(1), maxsplit=1, flags=re.I)[0]
            if re.fullmatch(r"[^\W\d_]+(?:[ '\-]+[^\W\d_]+){0,3}", value.strip()):
                slots["customerName"] = value.strip()
        address = re.search(r"(?<!\w)(?:address is|و?(?:العنوان|عنواني))(?!\w)\s*[:：-]?\s*(.+)$", text, re.I)
        if address:
            value = re.split(r"\s+(?:و?(?:رقمي|تليفوني|رقم الهاتف|ملاحظات)|(?:my )?phone\b)", address.group(1), maxsplit=1, flags=re.I)[0].strip(" ،,")
            if len(value.split()) >= 2 and not value.endswith(("?", "؟")):
                slots["shippingAddress"] = value[:1000]
        notes = re.search(r"(?:note|notes|ملحوظة|ملاحظات)\s*[:：-]?\s*(.+)$", text, re.I)
        if notes:
            slots["notes"] = notes.group(1).strip()[:500]
    return slots


def _draft_from_cart(cart, texts, previous=None):
    items = []
    for item in cart.items.values():
        product = cart.products.get(item.productId)
        variant = next((v for v in getattr(product, "variants", ()) if v.id == item.variantId), None) if product else None
        if product is None or variant is None or variant.effectivePrice is None:
            return None
        label = ", ".join(f"{key}: {value}" for key, value in variant.optionValues.items())
        items.append(OrderDraftItem(productId=product.id, variantId=variant.id, productName=product.name,
                                    variantLabel=label, unitPrice=Decimal(str(variant.effectivePrice)),
                                    quantity=item.quantity))
    fields = {key: getattr(previous, key) for key in ("customerName", "customerPhone", "shippingAddress", "notes")} if previous else {}
    fields.update({key: value for key, value in _customer_slots(texts).items() if value is not None})
    # Stage selection follows validation of incomplete data; do not instantiate
    # a CONFIRMING model until the required customer fields have been checked.
    draft = OrderDraft(items=tuple(items), revision=(previous.revision + 1 if previous else 1), **fields)
    return OrderManager.collecting_or_confirming(draft)


_SLOT_ORDER = ("customerName", "customerPhone", "shippingAddress")
_SLOT_QUESTION = {
    "customerName": ("ممكن اسمك بالكامل؟", "May I have your full name?"),
    "customerPhone": ("رقم موبايلك للتواصل؟", "What phone number can we reach you on?"),
    "shippingAddress": ("عنوان التوصيل بالتفصيل (المحافظة، المدينة، الشارع)؟",
                        "What is the full delivery address (governorate, city, street)?"),
}
_QUANTITY_CUE = re.compile(r"(?:كميه|الكميه|خلي|خليها|خليه|خليهم|غير|بدل|اجعل|اعمل|عدل|make|change|set|update|quantity)")


def _expected_field(draft):
    """The checkout field the AI asked for last: the first missing one, in asking order."""
    if draft is None or draft.stage != OrderStage.COLLECTING:
        return None
    missing = draft.missing_fields()
    return next((key for key in _SLOT_ORDER if key in missing), None)


def _is_other_intent(text):
    """Greetings, orders, questions and decisions are never a bare checkout answer."""
    return bool(layer1_intent(text) is not None or declines_selection(text) or is_pure_confirmation(text)
                or draft_action_safe(text) in {"confirm", "abandon", "clear", "remove", "add", "replace", "discount"}
                or rules_meaning_act(text) in {"purchase", "price", "compare"} or product_anchors(text))


def draft_action_safe(text):
    from .chat.suggestions import draft_action
    return draft_action(text)


def rules_meaning_act(text):
    from .chat.understanding import rules_meaning, Selection as _Selection
    return rules_meaning(text, _Selection()).act


def _looks_like_name(text):
    value = text.strip()
    return (bool(re.fullmatch(r"[^\W\d_]+(?:[ '\-]+[^\W\d_]+){0,3}", value))
            and not value.endswith(("?", "؟")) and not _is_other_intent(value))


def _looks_like_address(text):
    value = text.strip()
    return (len(value) >= 10 and len(value.split()) >= 2 and not value.endswith(("?", "؟"))
            and has_letters(value) and not _is_other_intent(value))


def slot_update(draft, text):
    """Checkout details the customer just gave for an active draft, or None when it is another kind of message.

    Returns (updates, invalid_field). Driven by which field the AI is waiting for, so a bare name, phone or
    address is a checkout answer, not a product search and not a handoff request.
    """
    updates = {key: value for key, value in _customer_slots([text]).items() if value is not None}
    expected = _expected_field(draft)
    invalid = None
    value = text.strip()
    if expected and expected not in updates:
        if expected == "customerName" and _looks_like_name(value):
            updates[expected] = value
        elif expected == "shippingAddress":
            if _looks_like_address(value):
                updates[expected] = value[:1000]
            elif not updates and has_letters(value) and len(value.split()) <= 2 and not value.endswith(("?", "؟")) \
                    and not _is_other_intent(value):
                invalid = expected
        elif expected == "customerPhone" and not updates and not has_letters(value) and re.search(r"\d{3,}", value):
            invalid = expected
    if not updates and invalid is None:
        return None
    return updates, invalid


def quantity_update(draft, text):
    """("quantity", items) for "خلي الكمية واحدة"; ("ambiguous", None) if several lines; None otherwise."""
    if draft is None or draft.stage not in {OrderStage.COLLECTING, OrderStage.CONFIRMING} or not draft.items:
        return None
    quantity = extract_entities(text).quantity
    normalized = normalize(text)
    if quantity is None or not 1 <= quantity <= 100 or not _QUANTITY_CUE.search(normalized):
        return None
    if draft_action_safe(text) in {"confirm", "abandon", "clear", "remove", "add"}:
        return None
    terms = set(search_terms(text)) - {"كميه", "quantity", "الكميه"}
    if len(draft.items) == 1:
        target = draft.items[0]
        if product_anchors(text) and not product_anchors(text) <= set(search_terms(target.productName)):
            return None   # it names a different product: the normal cart flow handles that
    else:
        named = [item for item in draft.items if terms & set(search_terms(item.productName))]
        if len(named) != 1:
            return ("ambiguous", None)
        target = named[0]
    return ("quantity", tuple(item.model_copy(update={"quantity": quantity}) if item is target else item
                              for item in draft.items))


def _items_recap(draft, arabic):
    lines = []
    for item in draft.items:
        label = f" ({item.variantLabel})" if item.variantLabel else ""
        lines.append(f"{item.quantity} × {item.productName}{label} = {item.unitPrice * item.quantity:.2f}")
    total = f"{draft.subtotal():.2f}"
    text = "؛ ".join(lines) if arabic else "; ".join(lines)
    if len(draft.items) > 1:
        text += (f" — الإجمالي {total} جنيه" if arabic else f" — total {total} EGP")
    elif arabic:
        text += " جنيه"
    else:
        text += " EGP"
    return text


def _checkout_reply(draft, arabic, *, recap=False, lead=None):
    """AI-led checkout: always ask for exactly the next missing detail, then the summary."""
    field = next((key for key in _SLOT_ORDER if key in draft.missing_fields()), None)
    if field is None:
        return _review_reply(draft, arabic)
    question = _SLOT_QUESTION[field][0 if arabic else 1]
    first = (lead or ("تمام" if arabic else "Great"))
    if recap:
        return f"{first}: {_items_recap(draft, arabic)}. " + ("عشان نسجل الطلب، " if arabic else "To place the order, ") + question
    return f"{first}. {question}"


def _review_reply(draft: OrderDraft, arabic: bool) -> str:
    """Readable order review rendered only from the Backend-attested draft."""
    labels = {'customerName': 'الاسم' if arabic else 'name',
              'customerPhone': 'رقم التواصل' if arabic else 'phone',
              'shippingAddress': 'العنوان الكامل' if arabic else 'complete address'}
    missing = [labels[key] for key in draft.missing_fields() if key in labels]
    if missing:
        joined = '، '.join(missing) if arabic else ', '.join(missing)
        return (f'لسه محتاج {joined} قبل ما أقدر أعرض ملخص الطلب الكامل.' if arabic
                else f'I still need {joined} before I can show the complete order summary.')
    lines = [f'ملخص طلبك (نسخة {draft.revision}):' if arabic
             else f'Your order summary (revision {draft.revision}):']
    subtotal = Decimal('0.00')
    for index, item in enumerate(draft.items, start=1):
        line = item.unitPrice * item.quantity
        subtotal += line
        label = f' ({item.variantLabel})' if item.variantLabel else ''
        lines.append(f'{index}) {item.productName}{label} — '
                     f'{item.quantity} × {item.unitPrice:.2f} = {line:.2f}')
    total = subtotal.quantize(Decimal('0.01'))
    lines.append(('المجموع: ' if arabic else 'Total: ') + f'{total:.2f}')
    lines.append(('الاسم: ' if arabic else 'Name: ') + str(draft.customerName))
    lines.append(('رقم التواصل: ' if arabic else 'Phone: ') + str(draft.customerPhone))
    lines.append(('العنوان: ' if arabic else 'Address: ') + str(draft.shippingAddress))
    if draft.notes:
        lines.append(('ملاحظات: ' if arabic else 'Notes: ') + draft.notes)
    lines.append('لو كل التفاصيل صح، ابعت «أكد» لتأكيد الطلب.' if arabic
                 else 'If everything is correct, reply “confirm” to place the order.')
    return '\n'.join(lines)


async def _apply_checkout_state(turn, cart, customer_texts, bounded, scope, token, *, complete, direct=None):
    from .chat.suggestions import draft_action
    from .schemas.suggestions import CanonicalAiResponse
    # Legacy Backends may still offer owner suggestions, but cannot attest a
    # customer checkout snapshot. Never manufacture authority from old prose.
    if not bounded.has_order_draft or (not complete and direct is None):
        return turn
    previous = bounded.order_draft
    action = draft_action(customer_texts[-1]) if customer_texts else None
    current_slots = _customer_slots(customer_texts[-1:])
    # Sticky language: a Latin-letter name or address inside an Arabic conversation must not flip the prompt to English.
    arabic = turn.understanding.meaning.language == 'ar' or any(re.search(r'[\u0600-\u06FF]', text) for text in customer_texts)
    response = turn.response.model_dump(mode='json')
    def finish(**updates):
        # Revalidate updates: model_copy bypasses Pydantic validation.
        model = CanonicalAiResponse.model_validate({**response, **updates})
        return replace(turn, execution=replace(turn.execution, response=model))

    if direct is not None and previous is not None:
        # The customer is answering the checkout question the AI asked (or editing the quantity). This never
        # goes through product search or handoff; only the persisted draft changes, one question at a time.
        quiet = {'requiresReview': False, 'orderCandidate': None, 'confirmedOrder': None}
        kind = direct[0]
        if kind == 'ambiguous':
            return finish(intent='PURCHASE_INTENT', orderDraft=None, **quiet,
                          reply='أنهي منتج تحب أغير كميته؟ اكتب اسمه مع الكمية الجديدة.' if arabic
                          else 'Which product should I change the quantity of? Send its name and the new quantity.')
        if kind == 'slots':
            updates, invalid = direct[1], direct[2]
            if not updates:
                reply = {'customerPhone': ('الرقم ده مش واضح. ممكن تكتب رقم الموبايل كامل؟' if arabic
                                           else "That phone number doesn't look complete. Could you send the full number?"),
                         'shippingAddress': ('محتاج العنوان بتفاصيل أكتر (المحافظة، المدينة، الشارع).' if arabic
                                             else 'I need a more detailed address (governorate, city, street).')}[invalid]
                return finish(intent='PURCHASE_INTENT', orderDraft=None, reply=reply, **quiet)
            updated = OrderManager.modify(previous, **updates)
            name = updates.get('customerName')
            lead = None
            if name and arabic and re.fullmatch(r'[\u0600-\u06FF ]+', name):
                lead = f'تمام يا {name.split()[0]}'
            return finish(intent='PURCHASE_INTENT', orderDraft=updated, reply=_checkout_reply(updated, arabic, lead=lead), **quiet)
        if kind == 'quantity':
            updated = OrderManager.modify(previous, items=direct[1])
            return finish(intent='PURCHASE_INTENT', orderDraft=updated, **quiet,
                          reply=('تمام، عدلت الكمية. ' if arabic else 'Done, I updated the quantity. ') + _checkout_reply(updated, arabic))

    if action == 'review':
        if previous and previous.stage in {OrderStage.COLLECTING, OrderStage.CONFIRMING} and previous.items:
            return finish(reply=_review_reply(previous, arabic), orderCandidate=None,
                          orderDraft=previous, confirmedOrder=None)
        return finish(reply=('مفيش طلب نشط أراجعه دلوقتي. اختار المنتجات الأول.' if arabic
                             else 'There is no active order to review yet. Select products first.'),
                      orderCandidate=None, orderDraft=previous, confirmedOrder=None)

    if action == 'confirm' and previous and previous.stage in {OrderStage.CONFIRMING, OrderStage.CONFIRMED} and previous.confirmationSnapshot:
        if not is_backend_checkout_confirmation(customer_texts[-1]):
            reply = ('لو موافق على ملخص الطلب، ابعت «أكد».' if arabic
                     else 'If the order summary looks right, please reply “confirm”.')
            return finish(reply=reply, orderCandidate=None, orderDraft=None, confirmedOrder=None)
        payload = {key: getattr(previous, key) for key in ('customerName', 'customerPhone', 'shippingAddress', 'notes', 'confirmationSnapshot')}
        payload['items'] = [{'productId': str(item.productId), 'variantId': str(item.variantId), 'quantity': item.quantity} for item in previous.items]
        confirmation = CheckoutConfirmation.model_validate({**payload, 'draftRevision': previous.revision})
        outcome = await bounded.confirm_customer_order(confirmation.model_dump(mode='json'), scope=scope, context_token=token)
        if outcome.status in {RetrievalStatus.AUTHORIZATION_FAILED, RetrievalStatus.SCOPE_MISMATCH}:
            raise HTTPException(403, 'Backend checkout authorization rejected')
        if outcome.envelope is not None and outcome.envelope.data.created:
            result = outcome.envelope.data
            draft = previous.model_copy(update={'stage': OrderStage.CONFIRMED})
            reply = (f'طلبك مسجل برقم {result.orderId}، وفي انتظار مراجعة المتجر.' if arabic else
                     f'Order {result.orderId} is registered and awaiting owner review.') if result.status == 'PENDING_APPROVAL' else (
                     f'طلبك مسجل بالفعل برقم {result.orderId}، وحالته {result.status}.' if arabic else
                     f'Order {result.orderId} already exists with status {result.status}.')
            return finish(intent='PURCHASE_INTENT', reply=reply, orderCandidate=None,
                          orderDraft=draft, confirmedOrder=ConfirmedOrder.model_validate(payload))
        if outcome.envelope is not None:
            # A definite business failure requires a new summary and confirmation.
            # Never mark a failed attempt CONFIRMED or silently retry a changed quote.
            if getattr(outcome.envelope.data, 'code', None) == 'CONFIRMATION_REQUIRED':
                # The Backend did not accept the customer's wording as a confirmation. The draft is still complete and
                # valid: stay in CONFIRMING (never fall back to COLLECTING) and ask for the exact word.
                draft = previous.model_copy(update={'revision': previous.revision + 1, 'confirmationSnapshot': None})
                reply = _review_reply(draft, arabic) + ('\nابعت «أكد» لتأكيد الطلب.' if arabic else '\nReply “confirm” to place the order.')
                return finish(intent='PURCHASE_INTENT', reply=reply, orderCandidate=None, orderDraft=draft, confirmedOrder=None)
            draft = previous.model_copy(update={'stage': OrderStage.COLLECTING, 'revision': previous.revision + 1, 'confirmationSnapshot': None})
            reply = ('محتاجين نراجع المنتجات والأسعار والمخزون ونعرض ملخص جديد قبل تأكيد الطلب.' if arabic else
                     'Please review the products, prices and stock, then confirm a new summary.')
            return finish(reply=reply, orderCandidate=None, orderDraft=draft, confirmedOrder=None)
        # Timeout/unknown result: hand the same idempotent confirmation to Backend
        # persistence for a definitive result. Do not claim success or mint a new key.
        return finish(reply=('لسه مش قادر أتأكد من تسجيل الطلب.' if arabic else 'Order registration is not confirmed yet.'),
                      orderCandidate=None, orderDraft=previous,
                      confirmedOrder=ConfirmedOrder.model_validate(payload))

    active = previous if previous and previous.stage in {OrderStage.COLLECTING, OrderStage.CONFIRMING} else None
    if action in {'abandon', 'clear'}:
        if active:
            cancelled = OrderManager.cancel(active)
            reply = ('تم إلغاء الطلب. مفيش أي طلب اتسجل ومش هيتعمل أي خصم من المخزون.' if action == 'abandon' and arabic
                     else 'The order was cancelled. Nothing was registered and no inventory was changed.' if action == 'abandon'
                     else turn.response.reply)
            return finish(reply=reply, orderCandidate=None, orderDraft=cancelled, confirmedOrder=None)
        return turn
    if cart.invalid or cart.ambiguous:
        return turn
    if action is None and not any(value is not None for value in current_slots.values()):
        return turn
    draft = _draft_from_cart(cart, customer_texts[-1:] if previous else customer_texts, active)
    if draft is None or not draft.items:
        return turn
    # Even a new order after completion/cancellation must advance the watermark.
    if previous:
        draft = draft.model_copy(update={'revision': previous.revision + 1})
    # AI-led checkout: recap what was chosen, then ask for exactly the next missing detail.
    reply = _checkout_reply(draft, arabic, recap=True)
    return finish(intent='PURCHASE_INTENT', requiresReview=False, reply=reply, orderDraft=draft, confirmedOrder=None)


async def execute_supplied_conversation(body,token,data,interpreter,responder,settings):
    scope=ExpectedScope(business_id=body.businessId,customer_id=body.customerId,conversation_id=body.conversationId)
    bounded=RequestProductData(data,scope,token)
    # Deterministic replay reuses exactly the existing selection/cancel/topic
    # behavior. No historical assistant claims, prompts or model IDs are replayed.
    replay=ChatSession(bounded,scope,ConversationInterpreter(settings=settings),NaturalResponder(None,settings))
    seen=set()
    hard_rule=declines_selection(body.message) or is_pure_confirmation(body.message) or any(
        intent in {Intent.GREETING,Intent.THANKYOU} for intent in route_current_inquiry(body.message).intents)
    if body.historyStatus == "complete" and not hard_rule and not product_anchors(body.message):
        for row in body.history:
            if row.senderType != "CUSTOMER" or row.id == body.messageId or row.id in seen:
                continue
            seen.add(row.id)
            turn=await replay.send(row.content,context_token=token,message_id=row.id)
            check_authorization(turn.execution)
    # Earlier prices are deliberately absent from supplied history semantics.
    # Always show the current price on canonical purchase enquiries rather than
    # implying the customer's previous quote still applies.
    session=ChatSession(bounded,scope,interpreter,responder,initial_selection=replay.selection,repeat_current_price=True)
    turn=await session.send(body.message,context_token=token,message_id=body.messageId)
    check_authorization(turn.execution)
    return turn


async def execute_conversation(body,token,data,interpreter,responder,settings):
    from .chat.suggestions import DraftCart, draft_action, split_items
    from .nlu import detect_language
    import re
    scope=ExpectedScope(business_id=body.businessId,customer_id=body.customerId,conversation_id=body.conversationId)
    bounded=RequestProductData(data,scope,token,allowed_tools=CONVERSATION_TOOLS)
    replay=ChatSession(bounded,scope,ConversationInterpreter(settings=settings),NaturalResponder(None,settings))
    cart=DraftCart()
    status='not_requested'
    clarify=None
    requested_action=draft_action(body.message)
    contextual=needs_conversation_history(body.message)
    draft_safe=True
    prior_customer_texts=[]

    async def run(text, session, message_id, *, historical=False, prepared_understanding=None, selector_only=False):
        if selector_only:
            # Browsing context only (which list/product the customer was looking at): never touches the cart.
            turn=await session.send(text,context_token=token,message_id=message_id)
            check_authorization(turn.execution)
            return turn
        action=draft_action(text)
        if action == 'discount' and not cart.items and not historical:
            # A discount question with nothing selected is a store-policy question, not a draft edit.
            from .chat.understanding import Meaning, Understood
            from .schemas.inquiry import Inquiry
            meaning=rules_meaning(text,Selection()).model_copy(update={"act":"other"})
            prepared_understanding=Understood(Inquiry(text=text,intent_hint="GENERAL_INFO"),meaning,"rules")
            action=None
        before_items, before_labels = dict(cart.items), dict(cart.labels)
        parts=split_items(text) if action in {'set','add'} else [text]
        turn=None
        for index, part in enumerate(parts):
            phrase=part if index==0 else ('عايز ' if detect_language(text)=='ar' else 'I want ') + part
            semantic=phrase
            if action == 'add':
                semantic=re.sub(r'^(?:add|also)\s+', 'I want ', semantic, flags=re.I)
            elif action == 'replace':
                semantic=re.sub(r'^(?:change it to|make it|change|replace)\s+', '', semantic, flags=re.I)
                selected=cart.selection()
                if selected is not None:
                    session.selection=selected
            turn=await session.send(semantic,context_token=token,message_id=message_id,prepared_understanding=prepared_understanding)
            check_authorization(turn.execution)
            if action is not None:
                cart.apply(phrase,turn)
                if action == 'remove' and not cart.invalid:
                    selected=cart.selection()
                    if selected is not None:
                        session.selection=selected
        if cart.invalid:
            cart.items,cart.labels=before_items,before_labels
        if historical:
            cart.invalid=False  # Invalid old proposals did not replace Backend's previous valid draft.
            cart.ambiguous=False
            return turn
        return cart.response(text,turn,action,(status=='complete' and draft_safe) or action in {'clear','abandon'})

    # Full snapshots need complete customer history even when the new turn names
    # another product. No assistant/model assertions become cart contents.
    checkout_fields = any(value is not None for value in _customer_slots([body.message]).values())
    # Any message that is not a plain greeting/closing may be an answer to the checkout question or a reference
    # ("منها", "الأول"), so the persisted draft and recent customer turns are read first.
    needs_history = contextual or requested_action is not None or checkout_fields or layer1_intent(body.message) is None
    if needs_history:
        prepared=await HistoryService(bounded,CONVERSATION_HISTORY_LIMITS).prepare_authorized(body.messageId,scope=scope,context_token=token)
        if prepared.failure in {RetrievalStatus.AUTHORIZATION_FAILED,RetrievalStatus.SCOPE_MISMATCH}:
            raise HTTPException(403,'Backend history authorization rejected')
        status=prepared.coverage.value
        prior_customer_texts = [row.content for row in getattr(prepared,'messages',()) if row.sender_type == 'CUSTOMER']
        checkout=bounded.order_draft
        # The persisted draft is authoritative and needs no prose history: answer the checkout question directly.
        active=checkout if checkout and checkout.stage in {OrderStage.COLLECTING, OrderStage.CONFIRMING} and checkout.items else None
        if bounded.has_order_draft and active is not None and requested_action not in {'confirm','abandon','clear','review'}:
            quantity=quantity_update(active,body.message)
            if quantity is not None:
                direct=quantity
            else:
                slots=slot_update(active,body.message)
                direct=('slots',slots[0],slots[1]) if slots is not None else None
            if direct is not None:
                session=ChatSession(bounded,scope,interpreter,responder,initial_selection=Selection(),repeat_current_price=True)
                turn=await session.send(body.message,context_token=token,message_id=body.messageId,
                                        prepared_understanding=interpreter.clarify_context(body.message,'checkout_answer'))
                check_authorization(turn.execution)
                try:
                    turn=await _apply_checkout_state(turn,cart,prior_customer_texts+[body.message],bounded,scope,token,
                                                     complete=True,direct=direct)
                except HTTPException:
                    raise
                except Exception as error:
                    _log_failure('checkout_direct',error)
                return turn,status
        if prepared.coverage==HistoryCoverage.COMPLETE:
            from datetime import datetime
            draft=checkout if checkout and checkout.stage in {OrderStage.COLLECTING, OrderStage.CONFIRMING} else (bounded.purchase_draft if checkout is None else None)
            # Cart rows are never rebuilt from prose when the Backend attests drafts, so a null purchaseDraft
            # cannot resurrect an old cart: the cart is the attested draft plus this turn only.
            draft_safe=True
            if draft is not None:
                await cart.seed(draft,bounded,scope,token)
                draft_safe = not cart.invalid
            customer_rows=[row for row in prepared.messages if row.sender_type=='CUSTOMER']
            # Browsing context restarts after the customer's last confirmation/cancellation.
            cut=max((i for i,row in enumerate(customer_rows) if draft_action(row.content) in {'confirm','abandon','clear'}),default=-1)
            browse=[]
            for index,row in enumerate(customer_rows):
                if checkout is not None:
                    continue  # The persisted checkout replaces prose reconstruction.
                skip_cart=False
                if draft is not None and draft.updatedAt:
                    boundary=datetime.fromisoformat(draft.updatedAt.replace('Z','+00:00'))
                    if row.timestamp < boundary or (row.timestamp == boundary and row.message_id <= str(draft.updateMessageId)):
                        skip_cart=True
                if bounded.has_purchase_draft and draft is None:
                    skip_cart=True
                if skip_cart:
                    if contextual and index > cut and has_letters(row.content) and layer1_intent(row.content) not in _BROWSE_SKIP:
                        browse.append(row)
                    continue
                # Older Backends cannot attest whether an old purchase was consumed.
                # Still use ordinary selector history, but never resurrect old carts.
                if not bounded.has_purchase_draft and draft_action(row.content) is not None:
                    draft_safe=False
                    continue
                for old in browse[-8:]:
                    await run(old.content,replay,old.message_id,historical=True,selector_only=True)
                browse=[]
                await run(row.content,replay,row.message_id,historical=True)
            for old in browse[-8:]:
                await run(old.content,replay,old.message_id,historical=True,selector_only=True)
            if draft is not None:
                selected=cart.selection()
                if selected is not None:
                    replay.selection=replace(selected,shown=replay.selection.shown)
        if contextual and (prepared.coverage!=HistoryCoverage.COMPLETE or (
                len(replay.selection.products)!=1 and pick_shown_product(body.message,replay.selection) is None)):
            clarify=interpreter.clarify_context(body.message,'history_unavailable_or_ambiguous')
    session=ChatSession(bounded,scope,interpreter,responder,initial_selection=replay.selection,repeat_current_price=True)
    turn=await run(body.message,session,body.messageId,prepared_understanding=clarify)
    check_authorization(turn.execution)
    customer_texts = prior_customer_texts + [body.message]
    try:
        turn = await _apply_checkout_state(turn, cart, customer_texts, bounded, scope, token,
                                           complete=status == 'complete' and draft_safe)
    except HTTPException:
        raise
    except Exception as error:
        # The plain product answer is still correct; a checkout-layer bug must not become a 503/fallback.
        _log_failure('checkout_state',error)
    return turn,status
