"""On-demand authorized history and request-local selector reconstruction.

Uses ChatSession, never an independent conversation engine or global registry.
Only customer messages reconstruct selectors, using fresh scoped product reads.
"""
from copy import deepcopy
import hmac
import re
from dataclasses import replace
from decimal import Decimal
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictStr, model_validator, field_validator

from .chat.application import ChatSession
from .chat.understanding import ConversationInterpreter,needs_conversation_history
from .chat.understanding import declines_selection
from .chat.natural import NaturalResponder
from .data.search import product_anchors
from .data.routing import route_current_inquiry
from .schemas import Intent
from .nlu import is_pure_confirmation
from .clients.backend_client import PRODUCT_TOOLS,CONVERSATION_TOOLS
from .data.history import HistoryService,HistoryCoverage
from .schemas.backend import Identifier, ExpectedScope, RetrievalOutcome, RetrievalStatus
from .pipeline.order_manager import OrderManager
from .schemas.order_draft import OrderDraft, OrderDraftItem, OrderStage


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
        self._allowed_tools=allowed_tools

    def __getattr__(self,name):
        if name not in self._allowed_tools:
            async def denied(*args,**kwargs):
                return RetrievalOutcome(status=RetrievalStatus.INVALID,error="unsupported_tool")
            return denied
        async def read(*args,scope,context_token,**trusted_arguments):
            if scope != self._scope or not hmac.compare_digest(context_token,self._token):
                return RetrievalOutcome(status=RetrievalStatus.SCOPE_MISMATCH,error="scope_mismatch")
            key=(name,args,tuple(sorted(trusted_arguments.items())))
            if key in self._cache:
                return deepcopy(self._cache[key])
            if self.calls >= 12:
                return RetrievalOutcome(status=RetrievalStatus.UNAVAILABLE,error="request_call_limit")
            self.calls+=1
            value=await getattr(self._data,name)(*args,scope=scope,context_token=context_token,**trusted_arguments)
            if value.envelope is not None:
                if name == 'get_conversation_history':
                    page = value.envelope.data
                    self.has_purchase_draft = 'purchaseDraft' in page.model_fields_set
                    self.purchase_draft = page.purchaseDraft
                self._cache[key]=deepcopy(value)
            return value
        return read


def check_authorization(execution):
    if execution.retrieval.failure in {RetrievalStatus.AUTHORIZATION_FAILED,RetrievalStatus.SCOPE_MISMATCH}:
        raise HTTPException(403,"Backend authorization rejected")


def _customer_slots(texts):
    """Extract only customer-provided slots; catalog facts never come from text."""
    slots = {"customerName": None, "customerPhone": None, "shippingAddress": None, "notes": None}
    for text in texts:
        phone = re.search(r"(?<!\d)(?:\+?20|0)1[0125]\d{8}(?!\d)", text.replace(" ", ""))
        if phone:
            slots["customerPhone"] = phone.group(0)
        name = re.search(r"(?:my name is|i am|اسمي|انا اسمي)\s*[:：-]?\s*([\wء-ي]+(?:\s+[\wء-ي]+){0,3})", text, re.I)
        if name:
            slots["customerName"] = name.group(1).strip()
        address = re.search(r"(?:address is|my address is|العنوان|عنواني)\s*[:：-]?\s*(.+)$", text, re.I)
        if address and len(address.group(1).split()) >= 2:
            slots["shippingAddress"] = address.group(1).strip()[:1000]
        notes = re.search(r"(?:note|notes|ملحوظة|ملاحظات)\s*[:：-]?\s*(.+)$", text, re.I)
        if notes:
            slots["notes"] = notes.group(1).strip()[:500]
    return slots


def _draft_from_cart(cart, texts):
    items = []
    for item in cart.items.values():
        product = cart.products.get(item.productId)
        variant = next((v for v in getattr(product, "variants", ()) if v.id == item.variantId), None) if product else None
        if product is None or variant is None or variant.effectivePrice is None:
            return None
        label = ", ".join(f"{key}: {value}" for key, value in variant.optionValues.items()) or str(variant.id)
        items.append(OrderDraftItem(productId=product.id, variantId=variant.id, productName=product.name,
                                    variantLabel=label, unitPrice=Decimal(str(variant.effectivePrice)),
                                    quantity=item.quantity))
    return OrderManager.collecting_or_confirming(OrderDraft(items=tuple(items), **_customer_slots(texts)))


def _apply_checkout_state(turn, cart, customer_texts):
    from .chat.suggestions import draft_action
    draft = _draft_from_cart(cart, customer_texts)
    if draft is None or not draft.items:
        return turn
    response = turn.response
    confirmed_turn = draft_action(customer_texts[-1]) == "confirm" if customer_texts else False
    slots = _customer_slots(customer_texts)
    # Keep ordinary product search and legacy purchase proposals on the exact
    # four-field wire contract. Expose checkout state only once the customer
    # actually supplies checkout data or explicitly confirms the summary.
    expose_draft = confirmed_turn or any(value is not None for value in slots.values())
    if confirmed_turn and draft.stage == OrderStage.CONFIRMING:
        confirmed, payload = OrderManager.confirm(draft)
        response = response.model_copy(update={"orderDraft": confirmed if expose_draft else None,
                                               "confirmedOrder": payload if expose_draft else None})
    elif draft.stage == OrderStage.COLLECTING:
        missing = OrderManager.missing(draft)
        labels = {"customerName": "your name", "customerPhone": "your phone number", "shippingAddress": "your complete delivery address"}
        needed = [labels[field] for field in missing if field in labels]
        if needed:
            suffix = "Please send " + ", ".join(needed[:2]) + "."
            if len(needed) > 2:
                suffix += ""
            response = response.model_copy(update={"reply": response.reply + "\n" + suffix,
                                                   "orderDraft": draft if expose_draft else None})
    elif draft.stage == OrderStage.CONFIRMING:
        summary = OrderManager.summary(draft)
        response = response.model_copy(update={"reply": response.reply + "\nPlease confirm or tell me what you would like to change.",
                                               "orderDraft": draft if expose_draft else None})
    return replace(turn, execution=replace(turn.execution, response=response))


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

    async def run(text, session, message_id, *, historical=False, prepared_understanding=None):
        action=draft_action(text)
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
    if contextual or requested_action not in {None,'clear','abandon'}:
        prepared=await HistoryService(bounded).prepare_authorized(body.messageId,scope=scope,context_token=token)
        if prepared.failure in {RetrievalStatus.AUTHORIZATION_FAILED,RetrievalStatus.SCOPE_MISMATCH}:
            raise HTTPException(403,'Backend history authorization rejected')
        status=prepared.coverage.value
        if prepared.coverage==HistoryCoverage.COMPLETE:
            prior_customer_texts = [row.content for row in prepared.messages if row.sender_type == 'CUSTOMER']
            from datetime import datetime
            draft=bounded.purchase_draft
            draft_safe=not bounded.has_purchase_draft or draft is not None
            if draft is not None:
                await cart.seed(draft,bounded,scope,token)
                draft_safe = not cart.invalid
                selected=cart.selection()
                if selected is not None:
                    replay.selection=selected
            for row in prepared.messages:
                if row.sender_type!='CUSTOMER':
                    continue
                if draft is not None and draft.updatedAt:
                    boundary=datetime.fromisoformat(draft.updatedAt.replace('Z','+00:00'))
                    if row.timestamp < boundary or (row.timestamp == boundary and row.message_id <= str(draft.updateMessageId)):
                        continue
                if bounded.has_purchase_draft and draft is None:
                    continue
                # Older Backends cannot attest whether an old purchase was consumed.
                # Still use ordinary selector history, but never resurrect old carts.
                if not bounded.has_purchase_draft and draft_action(row.content) is not None:
                    draft_safe=False
                    continue
                await run(row.content,replay,row.message_id,historical=True)
        if contextual and (prepared.coverage!=HistoryCoverage.COMPLETE or len(replay.selection.products)!=1):
            clarify=interpreter.clarify_context(body.message,'history_unavailable_or_ambiguous')
    session=ChatSession(bounded,scope,interpreter,responder,initial_selection=replay.selection,repeat_current_price=True)
    turn=await run(body.message,session,body.messageId,prepared_understanding=clarify)
    check_authorization(turn.execution)
    customer_texts = prior_customer_texts + [body.message]
    turn = _apply_checkout_state(turn, cart, customer_texts)
    return turn,status
