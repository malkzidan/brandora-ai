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
from .chat.understanding import ConversationInterpreter,needs_conversation_history,rules_meaning,Selection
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
from .schemas.order_draft import OrderDraft, OrderDraftItem, OrderStage, CheckoutConfirmation, ConfirmedOrder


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
                if self.calls >= 12:
                    return RetrievalOutcome(status=RetrievalStatus.UNAVAILABLE,error="request_call_limit")
                self.calls += 1
                return await self._data.confirm_customer_order(*args, scope=scope, context_token=context_token)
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
                    self.has_order_draft = 'orderDraft' in page.model_fields_set
                    self.order_draft = page.orderDraft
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
            digits = phone.group(0).lstrip('+')
            slots["customerPhone"] = '20' + digits[1:] if digits.startswith('01') else digits
        else:
            international = re.search(r"(?:phone|رقمي|رقم الهاتف)\s*(?:is|هو)?\s*[:：-]?\s*\+?([1-9][0-9 ]{7,20})", text, re.I)
            if international:
                digits = international.group(1).replace(' ', '')
                if re.fullmatch(r'[1-9][0-9]{7,14}', digits):
                    slots['customerPhone'] = digits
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


def _draft_from_cart(cart, texts, previous=None):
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
    fields = {key: getattr(previous, key) for key in ("customerName", "customerPhone", "shippingAddress", "notes")} if previous else {}
    fields.update({key: value for key, value in _customer_slots(texts).items() if value is not None})
    # Stage selection follows validation of incomplete data; do not instantiate
    # a CONFIRMING model until the required customer fields have been checked.
    draft = OrderDraft(items=tuple(items), revision=(previous.revision + 1 if previous else 1), **fields)
    return OrderManager.collecting_or_confirming(draft)


async def _apply_checkout_state(turn, cart, customer_texts, bounded, scope, token, *, complete):
    from .chat.suggestions import draft_action
    from .schemas.suggestions import CanonicalAiResponse
    # Legacy Backends may still offer owner suggestions, but cannot attest a
    # customer checkout snapshot. Never manufacture authority from old prose.
    if not complete or not bounded.has_order_draft:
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

    if action == 'confirm' and previous and previous.stage in {OrderStage.CONFIRMING, OrderStage.CONFIRMED} and previous.confirmationSnapshot:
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
            return finish(orderDraft=OrderManager.cancel(active), confirmedOrder=None)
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
    reply = ('راجع بيانات الطلب وأكد بعد استلام الملخص النهائي.' if arabic else 'Review the order details and confirm after receiving the final summary.')
    if draft.stage == OrderStage.COLLECTING:
        labels = {'customerName': 'الاسم' if arabic else 'name', 'customerPhone': 'رقم التواصل' if arabic else 'phone', 'shippingAddress': 'العنوان الكامل' if arabic else 'complete address'}
        missing = [labels[key] for key in draft.missing_fields() if key in labels]
        reply = ('من فضلك ابعت ' if arabic else 'Please provide ') + ('، ' if arabic else ', ').join(missing) + '.'
    return finish(reply=reply, orderDraft=draft, confirmedOrder=None)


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
    if contextual or requested_action is not None or checkout_fields:
        prepared=await HistoryService(bounded).prepare_authorized(body.messageId,scope=scope,context_token=token)
        if prepared.failure in {RetrievalStatus.AUTHORIZATION_FAILED,RetrievalStatus.SCOPE_MISMATCH}:
            raise HTTPException(403,'Backend history authorization rejected')
        status=prepared.coverage.value
        if prepared.coverage==HistoryCoverage.COMPLETE:
            prior_customer_texts = [row.content for row in prepared.messages if row.sender_type == 'CUSTOMER']
            from datetime import datetime
            checkout=bounded.order_draft
            draft=checkout if checkout and checkout.stage in {OrderStage.COLLECTING, OrderStage.CONFIRMING} else (bounded.purchase_draft if checkout is None else None)
            draft_safe=checkout is not None or not bounded.has_purchase_draft or draft is not None
            if draft is not None:
                await cart.seed(draft,bounded,scope,token)
                draft_safe = not cart.invalid
                selected=cart.selection()
                if selected is not None:
                    replay.selection=selected
            for row in prepared.messages:
                if row.sender_type!='CUSTOMER':
                    continue
                if checkout is not None:
                    continue  # The persisted checkout replaces prose reconstruction.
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
    turn = await _apply_checkout_state(turn, cart, customer_texts, bounded, scope, token,
                                       complete=status == 'complete' and draft_safe)
    return turn,status
