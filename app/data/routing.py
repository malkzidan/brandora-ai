"""Shared current-turn routing for standalone retrieval and evidence planning.

Reuse the legacy classifier; keep its existing standalone safety overrides in
one place. This does not change the live RulesRouter or Gemini Router.
"""
import re

from ..layer1 import layer1_intent
from ..nlu import RuleContext, classify_rules, normalize
from ..schemas import Intent, OWNER_REVIEW_INTENTS, RouterResult
from .business_info import business_topics


def inquiry_intent(query) -> Intent:
    """Primary intent of an Inquiry: the decided hint (Layer 1 / Layer 2) first, else the rule router."""
    hint = getattr(query, "intent_hint", None)
    if hint in {"PRODUCT_GUESS", "PRODUCT_COMPARISON", "SET_CONTENTS"}:
        return Intent.PRODUCT_INQUIRY
    if hint in {"INVALID_QUANTITY", "WHICH_PRODUCT", "SIMPLIFY", "IMAGE_REQUEST", "INCOMPLETE_CONTACT",
                "CALLBACK_REQUEST", "BROAD_PURCHASE"}:
        return Intent.UNKNOWN
    if hint in {"GUIDED_CHOICE", "BEST_SELLER"}:
        return Intent.DISCOVERY
    if hint == "COMPOUND_PRODUCTS":
        return Intent.PRICE_INQUIRY
    if hint == "PRICE_AND_DELIVERY":
        return Intent.GENERAL_INFO
    if hint:
        return Intent(hint)
    result = route_current_inquiry(query.text)
    return result.intents[0] if result.intents else Intent.UNKNOWN


def route_current_inquiry(text: str) -> RouterResult:
    decided = layer1_intent(text)   # Layer 1: conversational messages never reach the product classifier
    if decided in {Intent.GREETING, Intent.SMALL_TALK, Intent.HUMAN_HANDOFF, Intent.OUT_OF_SCOPE}:
        return RouterResult(intents=[decided], confidence=0.9)
    result = classify_rules(text, RuleContext())
    intent = result.intents[0] if result.intents else Intent.UNKNOWN
    normalized = normalize(text)
    if normalized in {"how do i use this bot", "how does this bot work"}:
        result.intents = [Intent.HELP]
    elif normalized in {"i have a complaint", normalize("عندي شكوى")}:
        result.intents = [Intent.COMPLAINT]
    elif intent not in {Intent.HUMAN_HANDOFF, Intent.LEGAL_THREAT, Intent.PAYMENT_DISPUTE} and re.search(
        r"(?:مبترد\S*|مش بترد\S*|محدش (?:رد|بيرد)\S*|محدش رد علي)"
        r"|(?:اوردر|طلب|اوردرك|منتج)\S*\s.*(?:اتاخر|متاخر|تاخر|وصل\S*\s*(?:بايظ|غلط|ناقص)|بايظ)"
        r"|(?:بقالي|بقالى|من)\s+(?:فترة\s+)?(?:اسبوع|يوم|ايام|شهر)\s+.*(?:مستني|منتظر|مستنيه|منتظره)"
        r"|(?:نصاب|نصابين|احتيال|هشتكي|هشكي|هشتكى|شكوى|شكوي|\bcomplain)"
        r"|(?:دفعت)\S*\s.*(?:محدش|مفيش|مرضاش|مردوش)",
        normalized,
    ):
        result.intents = [Intent.COMPLAINT]
    elif intent not in OWNER_REVIEW_INTENTS and re.search(
            r"\b(?:order|delivery)\b.*\b(?:late|delayed|wrong|damaged|never arrived)\b", normalized):
        result.intents = [Intent.COMPLAINT]
    elif intent not in OWNER_REVIEW_INTENTS | {Intent.COMPLAINT, Intent.ORDER_STATUS, Intent.ORDER_CANCEL, Intent.ORDER_MODIFY} and re.search(
        r"(?:^|\s|ب)لون (?:تاني|تانيه|مختلف|مختلفه)\b.*\b(?:الصوره|photo|picture)\b", normalized
    ):
        result.intents = [Intent.CUSTOM_REQUEST]
    elif re.fullmatch(r"(?:(?:فيه|في|هل في|عندكم) )?(?:خصم|تخفيض|خصومات|تخفيضات)(?: متاح)?", normalized):
        result.intents = [Intent.GENERAL_INFO]
    elif (intent == Intent.ORDER_STATUS and business_topics(text) == ("delivery_detail",)
          and not re.search(r"طلبي|اوردر|order", normalized)):
        # "when will it arrive?" asks about the store's delivery duration, not a placed order.
        result.intents = [Intent.GENERAL_INFO]
    elif intent not in OWNER_REVIEW_INTENTS | {Intent.COMPLAINT, Intent.ORDER_STATUS, Intent.ORDER_CANCEL, Intent.ORDER_MODIFY} and (
        topics := business_topics(text)
    ):
        result.intents = [Intent.RETURNS_POLICY if topics == ("returns",) else Intent.GENERAL_INFO]
    elif decided is not None:
        result.intents = [decided]
    elif intent == Intent.UNKNOWN and normalized and normalized.split()[0] in {"3ayez", "3ayza", "3awz", "3andkom", "bekam", "bkam"}:
        result.intents = [Intent.PRICE_INQUIRY if normalized.split()[0] in {"bekam", "bkam"} else Intent.PRODUCT_INQUIRY]
    return result
