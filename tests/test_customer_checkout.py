"""Checkout protocol and optional real-Backend offline bridge. Never live providers/data."""
import asyncio
from decimal import Decimal
import json
import os
from pathlib import Path
import subprocess

import httpx
import pytest
from google.auth import jwt
from pydantic import ValidationError

from app.clients.backend_client import BackendClient, CONVERSATION_TOOLS, BackendResponseError
from app.conversation_api import _customer_slots
from app.offline_demo import OfflineHarness
from app.schemas.order_draft import (
    CheckoutConfirmation, CONFIRMATION_PHRASES, OrderDraft, OrderDraftItem,
    is_checkout_confirmation,
)
from app.chat.synthetic import identifier


@pytest.mark.parametrize('text', ['تمام', 'أيوه', 'نعم', 'نعم أكد الطلب', 'ماشي يلا ابعت', ' YES! '])
def test_explicit_confirmation(text):
    assert is_checkout_confirmation(text)


@pytest.mark.parametrize('text', ['تمام بس غير اللون', 'yes but remove one', 'لا مش موافق', 'do not confirm'])
def test_mixed_or_negative_text_is_not_confirmation(text):
    assert not is_checkout_confirmation(text)


@pytest.mark.parametrize('phone', ['01000000001', '+201000000001', '201000000001'])
def test_phone_normalization(phone):
    assert _customer_slots([phone])['customerPhone'] == '201000000001'


def test_combined_arabic_checkout_fields_preserve_their_boundaries():
    slots = _customer_slots(["الاسم ملك والعنوان مدينة نصر ورقمي ٠١٠٠٠٠٠٠٠٠١"])
    assert slots == {
        "customerName": "ملك",
        "shippingAddress": "مدينة نصر",
        "customerPhone": "201000000001",
        "notes": None,
    }


def request_payload():
    return dict(draftRevision=1, confirmationSnapshot='a' * 64,
                items=[dict(productId=identifier(4, 10), variantId=identifier(5, 101), quantity=2)],
                customerName='Synthetic Customer', customerPhone='201000000001',
                shippingAddress='12 Synthetic Street Cairo', notes=None)


def test_composed_confirmation_keeps_pending_backend_summary_without_a_write():
    harness = OfflineHarness()
    product = harness.backend.products[1][0]
    variant = product["variants"][0]
    payload = request_payload()
    revision = payload.pop("draftRevision")
    payload["items"] = [dict(productId=product["id"], variantId=variant["id"], quantity=1,
                             productName=product["name"], variantLabel="", unitPrice=variant["effectivePrice"])]
    draft = OrderDraft.model_validate({**payload, "stage": "CONFIRMING", "revision": revision})
    harness.history_patch = lambda page, _: page.update(orderDraft=draft.model_dump(mode="json"))
    response = harness.send(harness.body("ايوه اكد"))
    assert response.status_code == 200
    checked = response.json()
    assert "«أكد»" in checked["reply"]
    assert "orderDraft" not in checked and "confirmedOrder" not in checked
    assert not any(call["tool"] == "confirm_customer_order" for call in harness.calls)


def test_prices_are_serialized_as_two_decimal_strings_and_revision_starts_at_one():
    item = OrderDraftItem(productId=identifier(4, 10), variantId=identifier(5, 101), quantity=2,
                          productName='Synthetic', variantLabel='', unitPrice=Decimal('0'))
    draft = OrderDraft(items=(item,))
    assert draft.revision == 1
    assert draft.model_dump(mode='json')['items'][0]['unitPrice'] == '0.00'
    with pytest.raises(ValidationError):
        OrderDraft(items=(item,), revision=0)


@pytest.mark.parametrize('patch', [dict(customerPhone='+201000000001'), dict(shippingAddress='X'),
                                dict(draftRevision=0), dict(confirmationSnapshot='fake'), dict(businessId=identifier(1, 2))])
def test_confirmation_request_rejects_contract_violations(patch):
    with pytest.raises(ValidationError):
        CheckoutConfirmation.model_validate({**request_payload(), **patch})


def test_checkout_client_is_explicitly_enabled_and_keeps_signed_headers():
    calls = []
    def handler(request):
        calls.append(request)
        assert request.headers['X-AI-Context'] == 'synthetic-context'
        assert request.headers['Authorization'] == 'Bearer synthetic-service'
        body = json.loads(request.content)
        assert body == {'tool': 'confirm_customer_order', 'arguments': request_payload()}
        return httpx.Response(200, json={'tool': body['tool'], 'data': {'created': True, 'orderId': identifier(9, 1), 'status': 'PENDING_APPROVAL', 'total': '10.00'}})
    client = BackendClient('https://synthetic.invalid', 'synthetic-service', transport=httpx.MockTransport(handler))
    with pytest.raises(ValueError):
        asyncio.run(client.confirm_customer_order(request_payload(), context_token='synthetic-context'))
    assert calls == []
    client = BackendClient('https://synthetic.invalid', 'synthetic-service', allowed_tools=CONVERSATION_TOOLS, transport=httpx.MockTransport(handler))
    assert asyncio.run(client.confirm_customer_order(request_payload(), context_token='synthetic-context'))['data']['created'] is True
    assert len(calls) == 1


@pytest.mark.parametrize('data', [dict(created=True), dict(created=1, orderId=identifier(9, 1), status='PENDING_APPROVAL', total='1.00'),
                                dict(created=True, orderId=identifier(9, 1), status='APPROVED', total='1.00'),
                                dict(created=True, orderId=identifier(9, 1), status='PENDING_APPROVAL', total=1)])
def test_invalid_backend_success_is_not_trusted(data):
    with pytest.raises(BackendResponseError):
        BackendClient.validate_envelope('confirm_customer_order', {'tool': 'confirm_customer_order', 'data': data}, request_payload())


class Bridge:
    def __init__(self, root):
        tool = Path(__file__).resolve().parents[1] / 'tools' / 'checkout_backend_bridge.cjs'
        self.process = subprocess.Popen(['node', str(tool), str(root)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, text=True, encoding='utf-8')

    def call(self, **command):
        self.process.stdin.write(json.dumps(command, ensure_ascii=False) + '\n')
        self.process.stdin.flush()
        line = self.process.stdout.readline()
        assert line, 'Offline Backend bridge exited unexpectedly'
        response = json.loads(line)
        if 'error' in response:
            raise RuntimeError(response['error'])
        return response['result']

    def close(self):
        self.process.stdin.close()
        self.process.wait(timeout=10)
        self.process.stdout.close()
        self.process.stderr.close()


class CheckoutHarness(OfflineHarness):
    def __init__(self, root):
        super().__init__()
        self.bridge = Bridge(root)
        self.last_saved = None
        self.checkout_failure = None
        scopes = [dict(businessId=str(s.business_id), customerId=str(s.customer_id), conversationId=str(s.conversation_id))
                  for b in (1, 2) for c in (1, 2) for s in (self.backend.scope(b, c),)]
        self.bridge.call(action='init', scopes=scopes, products=[p for items in self.backend.products.values() for p in items])

    def persist_current(self, body):
        super().persist_current(body)
        scope = tuple(body[k] for k in ('businessId', 'customerId', 'conversationId'))
        row = next(row for row in self.messages[scope] if row['id'] == body['messageId'])
        self.bridge.call(action='source', message={**row, 'businessId': body['businessId']})

    async def _backend(self, request):
        body = json.loads(request.content) if request.method == 'POST' else {}
        if body.get('tool') not in {'get_conversation_history', 'confirm_customer_order'}:
            return await super()._backend(request)
        assert request.headers['Authorization'] == 'Bearer ' + self.settings.backend_service_token
        claims = jwt.decode(request.headers['X-AI-Context'], certs=self.settings.backend_context_public_key, audience='brandora-ai-tools-v1')
        self.calls.append({'tool': body['tool'], **{k: claims[k] for k in ('businessId', 'customerId', 'conversationId')}})
        if body['tool'] == 'confirm_customer_order' and self.checkout_failure not in {None, 'timeout_after_commit'}:
            if self.checkout_failure == 'unauthorized':
                return httpx.Response(401)
            return httpx.Response(200, json={'tool': body['tool'], 'data': {'created': False, 'code': self.checkout_failure}})
        try:
            result = self.bridge.call(action='tool', claims=claims, body=body)
        except RuntimeError:
            return httpx.Response(401)
        if body['tool'] == 'confirm_customer_order' and self.checkout_failure == 'timeout_after_commit':
            raise httpx.ReadTimeout('Synthetic lost success response', request=request)
        return httpx.Response(200, json=result)

    def send(self, body, **claims_patch):
        result = super().send(body, **claims_patch)
        if result.status_code == 200:
            self.last_saved = self.bridge.call(action='save', **{k: body[k] for k in ('businessId', 'conversationId', 'messageId')}, response=result.json())
        return result

    def say(self, text, **kwargs):
        result = self.send(self.body(text, **kwargs))
        assert result.status_code == 200, result.text
        return result.json()

    def prepare(self):
        self.say('I want 2 black tshirt size L')
        self.say('my name is Synthetic Customer')
        self.say('my phone is +201000000001')
        self.say('my address is 12 Synthetic Street Cairo')
        assert self.last_saved['orderDraft']['stage'] == 'CONFIRMING'
        assert self.last_saved['orderDraft']['revision'] == 4
        assert self.last_saved['orderDraft']['confirmationSnapshot']


@pytest.fixture
def checkout():
    root = os.getenv('BRANDORA_BACKEND_ROOT')
    if not root or not (Path(root) / 'dist' / 'conversations' / 'customer-checkout.service.js').is_file():
        pytest.skip('Set BRANDORA_BACKEND_ROOT to a built local Backend for the offline cross-language check')
    harness = CheckoutHarness(root)
    try:
        yield harness
    finally:
        harness.bridge.close()


def test_shared_confirmation_phrases_match_real_backend(checkout):
    assert set(checkout.bridge.call(action='phrases')) == CONFIRMATION_PHRASES


def test_checkout_creates_once_and_owner_can_edit_the_pending_order(checkout):
    checkout.prepare()
    result = checkout.say('نعم')
    assert result['orderDraft']['stage'] == 'CONFIRMED'
    assert checkout.last_saved['orderDraft']['stage'] == 'CONFIRMED'
    orders = checkout.bridge.call(action='orders')
    assert len(orders) == 1 and orders[0]['status'] == 'PENDING_APPROVAL'
    order = orders[0]
    edited = checkout.bridge.call(action='edit', businessId=order['businessId'], orderId=order['id'],
                                 dto={'expectedVersion': 0, 'items': [dict(productId=order['items'][0]['productId'], variantId=order['items'][0]['variantId'], quantity=3, customUnitPrice='99.00')]})
    assert edited['total'] == '297.00' and edited['version'] == 1
    assert edited['shippingAddress'] == '12 Synthetic Street Cairo'
    assert edited['items'][0]['isCustomPrice'] is True
    assert edited['sourceMessageId'] == order['sourceMessageId']
    checkout.say('نعم')
    assert len(checkout.bridge.call(action='orders')) == 1


def test_duplicate_source_and_lost_backend_success_do_not_duplicate_orders(checkout):
    checkout.prepare()
    checkout.checkout_failure = 'timeout_after_commit'
    body = checkout.body('confirm')
    result = checkout.send(body)
    assert result.status_code == 200
    assert result.json()['orderDraft']['stage'] == 'CONFIRMING'
    assert checkout.last_saved['orderDraft']['stage'] == 'CONFIRMED'
    assert len(checkout.bridge.call(action='orders')) == 1
    checkout.checkout_failure = None
    assert checkout.send(body).status_code == 200
    assert len(checkout.bridge.call(action='orders')) == 1


@pytest.mark.parametrize('failure', ['OUT_OF_STOCK', 'PRICE_CHANGED', 'STALE_CONFIRMATION'])
def test_explicit_backend_failure_never_emits_confirmed_or_creates_order(checkout, failure):
    checkout.prepare()
    checkout.checkout_failure = failure
    result = checkout.say('تمام')
    assert result['orderDraft']['stage'] == 'COLLECTING'
    assert result['orderDraft']['confirmationSnapshot'] is None
    assert result.get('confirmedOrder') is None
    assert checkout.bridge.call(action='orders') == []


def test_backend_authorization_failure_stops_checkout(checkout):
    checkout.prepare(); checkout.checkout_failure = 'unauthorized'
    result = checkout.send(checkout.body('نعم'))
    assert result.status_code == 403
    assert checkout.bridge.call(action='orders') == []


def test_foreign_business_and_customer_cannot_confirm_another_draft(checkout):
    checkout.prepare()
    checkout.say('نعم', business=2)
    checkout.say('نعم', customer=2)
    assert checkout.bridge.call(action='orders') == []


@pytest.mark.parametrize('change', ['price', 'stock'])
def test_real_backend_rechecks_changed_price_or_stock_and_requires_new_confirmation(checkout, change):
    checkout.prepare()
    item = checkout.last_saved['orderDraft']['items'][0]
    if change == 'price':
        patch = {'unitPrice': '301.25', 'effectivePrice': '301.25'}
    else:
        patch = {'trackInventory': True, 'stockQuantity': 0}
    checkout.bridge.call(action='catalog', productId=item['productId'], variantId=item['variantId'], patch=patch)
    for product in checkout.backend.products[1]:
        if product['id'] == item['productId']:
            next(v for v in product['variants'] if v['id'] == item['variantId']).update(patch)
    result = checkout.say('نعم')
    assert result['orderDraft']['stage'] == 'COLLECTING'
    assert checkout.last_saved['orderDraft']['stage'] == 'COLLECTING'
    assert checkout.bridge.call(action='orders') == []
    if change == 'price':
        checkout.say('نعم')  # Refresh the summary, not an order.
        assert checkout.last_saved['orderDraft']['stage'] == 'CONFIRMING'
        assert checkout.bridge.call(action='orders') == []
        checkout.say('نعم')
        assert len(checkout.bridge.call(action='orders')) == 1


def test_shipping_changes_get_a_new_backend_revision_and_snapshot(checkout):
    checkout.prepare()
    previous = checkout.last_saved['orderDraft']
    checkout.say('my address is 99 New Synthetic Street Cairo')
    updated = checkout.last_saved['orderDraft']
    assert updated['revision'] == previous['revision'] + 1
    assert updated['confirmationSnapshot'] != previous['confirmationSnapshot']
    assert updated['shippingAddress'] == '99 New Synthetic Street Cairo'
    assert checkout.bridge.call(action='orders') == []


def test_abandonment_clears_checkout_and_does_not_resurrect_the_order(checkout):
    checkout.prepare(); checkout.say('never mind')
    assert checkout.last_saved['orderDraft']['stage'] == 'CANCELLED'
    checkout.say('نعم')
    assert checkout.bridge.call(action='orders') == []


def test_owner_cannot_edit_an_approved_or_foreign_order(checkout):
    checkout.prepare(); checkout.say('confirm')
    order = checkout.bridge.call(action='orders')[0]
    dto = {'expectedVersion': 0, 'items': [dict(productId=order['items'][0]['productId'], variantId=order['items'][0]['variantId'], quantity=1)]}
    with pytest.raises(RuntimeError, match='ORDER_NOT_FOUND'):
        checkout.bridge.call(action='edit', businessId=identifier(1, 2), orderId=order['id'], dto=dto)
    checkout.bridge.call(action='status', orderId=order['id'], status='IN_PROGRESS')
    with pytest.raises(RuntimeError, match='ORDER_NOT_PENDING'):
        checkout.bridge.call(action='edit', businessId=order['businessId'], orderId=order['id'], dto=dto)
