from decimal import Decimal
from uuid import uuid4

import pytest

from app.pipeline.order_manager import OrderManager
from app.schemas.order_draft import OrderDraft, OrderDraftItem, OrderStage
from app.chat.suggestions import draft_action


def draft(**overrides):
    values = {
        "items": (OrderDraftItem(productId=uuid4(), variantId=uuid4(), productName="T-shirt",
                                  variantLabel="Black / L", unitPrice=Decimal("275.00"), quantity=2),),
        "customerName": "Ahmed Mohamed",
        "customerPhone": "201000000001",
        "shippingAddress": "12 Main Street Nasr City",
    }
    values.update(overrides)
    return OrderManager.collecting_or_confirming(OrderDraft(**values))


def test_missing_slots_keep_draft_collecting():
    current = draft(customerName=None, shippingAddress=None)
    assert current.stage == OrderStage.COLLECTING
    assert OrderManager.missing(current) == ("customerName", "shippingAddress")


def test_complete_draft_moves_to_confirming_and_calculates_authoritative_math():
    current = draft()
    assert current.stage == OrderStage.CONFIRMING
    assert current.subtotal() == Decimal("550.00")
    assert OrderManager.summary(current)["subtotal"] == "550.00"


def test_modify_invalidates_confirmation_snapshot():
    current = draft()
    modified = OrderManager.modify(current, customerName="Sara Ali")
    assert modified.stage == OrderStage.CONFIRMING
    assert modified.confirmationSnapshot is None
    assert modified.revision == current.revision + 1


def test_confirm_requires_complete_draft_and_prepares_backend_payload():
    current = draft().model_copy(update={"confirmationSnapshot": "a" * 64})
    confirmed, payload = OrderManager.confirm(current)
    assert confirmed.stage == OrderStage.CONFIRMING
    assert confirmed.confirmationSnapshot == "a" * 64
    assert confirmed.revision == current.revision
    assert payload["items"][0]["quantity"] == 2
    assert "unitPrice" not in payload
    assert "total" not in payload


def test_confirm_cannot_invent_a_backend_snapshot():
    with pytest.raises(ValueError, match="Backend snapshot"):
        OrderManager.confirm(draft())


def test_cancel_clears_items_without_creating_order():
    cancelled = OrderManager.cancel(draft())
    assert cancelled is not None
    assert cancelled.stage == OrderStage.CANCELLED
    assert cancelled.items == ()


def test_confirm_rejects_incomplete_draft():
    with pytest.raises(ValueError):
        OrderManager.confirm(draft(customerPhone=None))


@pytest.mark.parametrize("text", ["تمام", "موافق", "ماشي يلا ابعت", "توكلنا على الله", "ok", "confirmed"])
def test_confirmation_phrases_are_classified_without_catalog_resolution(text):
    assert draft_action(text) == "confirm"
