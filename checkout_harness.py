"""Offline end-to-end harness for the WhatsApp ordering conversation.

A fake Backend (httpx.MockTransport) mimics /internal/ai/data: the 7-product Brandora
handmade catalog, conversation history (customer + AI rows) and the persisted
`orderDraft` the Backend stores from the previous AI response.  Each customer turn runs
the real `execute_conversation` path, exactly like POST /v2/ai/respond.
"""
import hashlib
import json
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import httpx

from app.clients.backend_client import BackendClient, CONVERSATION_TOOLS
from app.chat.natural import NaturalResponder
from app.chat.understanding import ConversationInterpreter
from app.config import Settings
from app.conversation_api import execute_conversation
from app.data.backend import BackendDataAccess
from app.providers.structured import StructuredOutputError
from app.schemas.suggestions import CanonicalAiResponse

BUSINESS = UUID("37f721bc-3509-4806-8974-1c3fd9ac838c")
CUSTOMER = UUID("00000000-0000-4000-8000-000000000101")
CONVERSATION = UUID("00000000-0000-4000-8000-000000000102")
TOKEN = "harness-context-token-" + "x" * 16
T0 = datetime(2026, 12, 2, 10, 0, 0, tzinfo=timezone.utc)


def _uuid(group, number):
    return str(UUID(f"{group:08d}-0000-4000-8000-{number:012d}"))


def _page(items, limit, offset):
    end = offset + limit
    return {"items": deepcopy(items[offset:end]), "pagination": {
        "limit": limit, "offset": offset, "totalCount": len(items),
        "hasMore": end < len(items), "nextOffset": end if end < len(items) else None}}


CATALOG = [  # (name, [(options, price, stock)], option names)
    ("مكرمية بوهو قطن بعقد زخرفية", [({}, "350.00", 20)]),
    ("معلقة مكرمية حائط قطن", [({"size": "30x40"}, "450.00", 5), ({"size": "50x70"}, "650.00", 5)]),
    ("شمعة صويا معطرة في برطمان", [({"scent": "لافندر"}, "220.00", 9), ({"scent": "فانيليا"}, "240.00", 9)]),
    ("إسورة خرز أحجار ستايل بوهو", [({"color": "Blue"}, "180.00", 4), ({"color": "Red"}, "190.00", 4)]),
    ("إسورة خرز ملون هاند ميد", [({"color": "Mixed"}, "120.00", 7), ({"color": "Pastel"}, "130.00", 7)]),
    ("شنطة كروشيه شبك صيفي", [({}, "275.00", 6)]),
    ("شنطة كروشيه عباد الشمس", [({"color": "Yellow"}, "450.00", 3), ({"color": "White"}, "480.00", 3)]),
]


def build_products():
    products = []
    for index, (name, variants) in enumerate(CATALOG, start=1):
        pid = _uuid(4, index)
        rows = []
        options = {}
        for vindex, (opts, price, stock) in enumerate(variants, start=1):
            for key, value in opts.items():
                options.setdefault(key, []).append(value)
            rows.append({"id": _uuid(5, index * 10 + vindex), "businessId": str(BUSINESS), "catalogItemId": pid,
                         "optionValues": opts, "unitPrice": price, "effectivePrice": price,
                         "trackInventory": True, "stockQuantity": stock, "isActive": True})
        products.append({"id": pid, "businessId": str(BUSINESS), "name": name, "description": None,
                         "basePrice": variants[0][1], "options": options, "attributes": {},
                         "isActive": True, "isSellable": True, "variants": rows,
                         "variantsPagination": _page(rows, 20, 0)["pagination"]})
    return products


class FakeBackend:
    """Stateful per-conversation fake. `attest_drafts=False` models a Backend without orderDraft."""
    def __init__(self, attest_drafts=True, loose_confirmation=False):
        self.loose_confirmation = loose_confirmation
        self.rejected = []
        self.products = build_products()
        self.rows = []              # history rows (dicts)
        self.order_draft = None
        self.attest_drafts = attest_drafts
        self.tool_calls = []
        self.confirmed = []
        self.clock = T0

    def tick(self):
        self.clock += timedelta(seconds=7)
        return self.clock

    def add_row(self, sender, content, row_id=None):
        stamp = self.tick()
        row = {"id": row_id or str(uuid4()), "conversationId": str(CONVERSATION), "senderType": sender,
               "content": content, "messageType": "TEXT", "createdAt": stamp.isoformat().replace("+00:00", "Z"),
               "externalMessageId": None}
        self.rows.append(row)
        return row

    def data(self):
        client = BackendClient("http://127.0.0.1:3000", "harness-service-token-" + "y" * 16,
                               allowed_tools=CONVERSATION_TOOLS, transport=httpx.MockTransport(self.handle))
        return BackendDataAccess(client)

    def handle(self, request):
        payload = json.loads(request.content)
        tool, args = payload["tool"], payload["arguments"]
        self.tool_calls.append(tool)
        if tool == "get_products":
            return self._ok(tool, _page(self.products, args["limit"], args["offset"]))
        product = next((p for p in self.products if p["id"] == args.get("productId")), None)
        if tool == "get_product_details" and product:
            return self._ok(tool, product)
        if tool == "get_product_variants" and product:
            return self._ok(tool, _page(product["variants"], args["limit"], args["offset"]))
        if tool == "get_variant_details" and product:
            variant = next((v for v in product["variants"] if v["id"] == args["variantId"]), None)
            return self._ok(tool, variant) if variant else httpx.Response(404)
        if tool == "get_business_info":
            return self._ok(tool, {"business": {"id": str(BUSINESS), "name": "Brandora Handmade"}})
        if tool == "get_conversation_history":
            return self._history(args)
        if tool == "confirm_customer_order":
            return self._confirm(args)
        return httpx.Response(404)

    PHRASES = {"نعم", "ايوه", "أيوه", "اكد", "أكد", "تأكيد", "موافق", "تمام", "confirm", "yes", "نعم أكد الطلب",
               "نعم اكد الطلب", "yeah", "yep", "ok", "okay", "confirmed", "approve", "اه", "آه", "اكدي", "أكدي"}

    def _phrase_ok(self, text):
        import re
        cleaned = re.sub(r"[.!،؟?]", "", text.strip().lower()).strip()
        if cleaned in self.PHRASES or (self.loose_confirmation and cleaned in {"أوكي", "اوكي", "اوكى", "أوكى"}):
            return True
        tokens = cleaned.split()
        verbs = {"اكد", "أكد", "اكدي", "تأكيد", "confirm", "موافق"}
        filler = {"الطلب", "الاوردر", "الأوردر", "order", "the", "it"}
        yes = {"نعم", "ايوه", "أيوه", "تمام", "yes", "ok", "اه"}
        return (self.loose_confirmation and any(t in verbs for t in tokens)
                and all(t in verbs | filler | yes for t in tokens))

    def _confirm(self, args):
        draft = self.order_draft
        ok = (draft and draft["confirmationSnapshot"] == args.get("confirmationSnapshot")
              and draft["revision"] == args.get("draftRevision") and self._phrase_ok(self.rows[-1]["content"]))
        if not ok:
            self.rejected.append(self.rows[-1]["content"])
            return self._ok("confirm_customer_order", {"created": False, "code": "CONFIRMATION_REQUIRED"})
        self.confirmed.append(args)
        return self._ok("confirm_customer_order", {"created": True, "orderId": str(uuid4()),
                                                   "status": "PENDING_APPROVAL", "total": "0.00"})

    def persist(self, response):
        """Mirror the Backend's checkout.canonical(): revision continuity and server-computed snapshot."""
        draft = response.orderDraft
        if draft is None:
            return
        data = json.loads(draft.model_dump_json())
        previous = self.order_draft["revision"] if self.order_draft else 0
        if data["stage"] == "CONFIRMED":
            if response.confirmedOrder is not None:
                self.order_draft = {**(self.order_draft or data), "stage": "CONFIRMED"}
            return
        if data["revision"] != previous + 1:
            self.rejected.append(f"STALE_CONFIRMATION rev={data['revision']} prev={previous}")
            return
        data["confirmationSnapshot"] = None
        if data["stage"] == "CONFIRMING":
            data["confirmationSnapshot"] = hashlib.sha256(json.dumps(
                [data["revision"], data["items"], data["customerName"], data["customerPhone"],
                 data["shippingAddress"]], sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        self.order_draft = data

    def _ok(self, tool, data):
        return httpx.Response(200, json={"tool": tool, "data": deepcopy(data)})

    def _history(self, args):
        current = self.rows[-1]   # the current customer message is already stored by the Backend
        past = [r for r in self.rows[:-1]]
        past.sort(key=lambda r: (r["createdAt"], UUID(r["id"]).int), reverse=True)
        page = _page(past, args["limit"], args["offset"])
        data = {"businessId": str(BUSINESS), "customerId": str(CUSTOMER), "conversationId": str(CONVERSATION),
                "beforeMessageId": current["id"], "beforeMessageCreatedAt": current["createdAt"],
                "snapshot": "snap-1", "order": "createdAt_desc_id_desc", "complete": True,
                "pagination": page["pagination"], "items": page["items"]}
        if self.attest_drafts:
            data["orderDraft"] = self.order_draft
            data["purchaseDraft"] = None
        return self._ok("get_conversation_history", data)


class FakeLLM:
    """Stand-in for the Groq chain, including its realistic mistakes on bare numbers."""
    def __init__(self, misclassify_digits=True, mime_unsupported=False):
        self.misclassify_digits, self.mime_unsupported = misclassify_digits, mime_unsupported
        self.stages = []

    async def call(self, *, stage, models, system, user, parse, schema=None, temperature=0.0, mime=None, **kw):
        self.stages.append(stage)
        payload = json.loads(user)
        if stage == "turn-intent":
            text = payload["message"]
            label = "HUMAN_HANDOFF" if self.misclassify_digits and text.strip().isdigit() else "PRODUCT_INQUIRY"
            return parse(json.dumps({"intent": label})), "fake"
        if stage == "conversation-understanding":
            return parse(json.dumps(payload["rulesHint"], ensure_ascii=False)), "fake"
        if stage == "conversation-reply":
            ids = [f["id"] for f in payload["facts"]]
            return parse(json.dumps({"sentences": [{"fact_ids": ids, "join": "and"}], "warmth": "friendly",
                                     "question_style": "gentle"})), "fake"
        raise StructuredOutputError("unsupported_stage")


class Conversation:
    def __init__(self, *, with_llm=True, attest_drafts=True, loose_confirmation=False, settings=None, **llm_kw):
        self.backend = FakeBackend(attest_drafts=attest_drafts, loose_confirmation=loose_confirmation)
        self.settings = settings or Settings(ai_provider="rules")
        self.llm = FakeLLM(**llm_kw) if with_llm else None
        self.interpreter = ConversationInterpreter(self.llm, self.settings)
        self.responder = NaturalResponder(self.llm, self.settings)
        self.log = []

    async def say(self, text):
        row = self.backend.add_row("CUSTOMER", text)
        body = _Body(text, row["id"])
        before = len(self.backend.tool_calls)
        turn, status = await execute_conversation(body, TOKEN, self.backend.data(), self.interpreter,
                                                  self.responder, self.settings)
        response = CanonicalAiResponse.model_validate(turn.response.model_dump(mode="json"))
        self.backend.add_row("AI", response.reply)
        self.backend.persist(response)
        self.log.append((text, response, len(self.backend.tool_calls) - before))
        return response


class _Body:
    def __init__(self, message, message_id):
        self.message, self.messageId = message, UUID(message_id)
        self.businessId, self.customerId, self.conversationId = BUSINESS, CUSTOMER, CONVERSATION
