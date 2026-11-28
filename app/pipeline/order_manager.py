"""Centralized, stateless-friendly checkout draft management.

The manager owns draft transitions and mathematical checks inside AI. It does
not write orders, trust model-supplied prices, or bypass Backend validation.
"""
from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from hashlib import sha256
from typing import Iterable

from ..schemas.order_draft import OrderDraft, OrderDraftItem, OrderStage


class OrderManager:
    REQUIRED_FIELDS = ("items", "quantity", "customerName", "customerPhone", "shippingAddress")

    @staticmethod
    def missing(draft: OrderDraft) -> tuple[str, ...]:
        return draft.missing_fields()

    @staticmethod
    def summary(draft: OrderDraft) -> dict:
        return {
            "items": [item.model_dump(mode="json") for item in draft.items],
            "subtotal": f"{draft.subtotal():.2f}",
            "customerName": draft.customerName,
            "customerPhone": draft.customerPhone,
            "shippingAddress": draft.shippingAddress,
            "notes": draft.notes,
        }

    @classmethod
    def collecting_or_confirming(cls, draft: OrderDraft) -> OrderDraft:
        if not draft.items:
            return draft.model_copy(update={"stage": OrderStage.COLLECTING, "confirmationSnapshot": None})
        stage = OrderStage.CONFIRMING if not cls.missing(draft) else OrderStage.COLLECTING
        return draft.model_copy(update={"stage": stage, "confirmationSnapshot": None})

    @classmethod
    def modify(cls, draft: OrderDraft, **updates) -> OrderDraft:
        allowed = {key: value for key, value in updates.items() if key in {
            "items", "customerName", "customerPhone", "shippingAddress", "notes"
        }}
        updated = draft.model_copy(update={**allowed, "revision": draft.revision + 1,
                                           "stage": OrderStage.COLLECTING,
                                           "confirmationSnapshot": None})
        return cls.collecting_or_confirming(updated)

    @staticmethod
    def cancel(draft: OrderDraft | None) -> OrderDraft | None:
        if draft is None:
            return None
        return draft.model_copy(update={"stage": OrderStage.CANCELLED,
                                        "items": tuple(),
                                        "confirmationSnapshot": None,
                                        "revision": draft.revision + 1})

    @classmethod
    def confirm(cls, draft: OrderDraft) -> tuple[OrderDraft, dict]:
        current = cls.collecting_or_confirming(draft)
        if current.stage != OrderStage.CONFIRMING or cls.missing(current):
            raise ValueError("Checkout confirmation requires all draft fields")
        snapshot = sha256(repr(cls.summary(current)).encode("utf-8")).hexdigest()
        confirmed = current.model_copy(update={"stage": OrderStage.CONFIRMED,
                                               "confirmationSnapshot": snapshot,
                                               "revision": current.revision + 1})
        # This payload is deliberately a preparation object. The Backend must
        # independently resolve IDs, prices, stock, customer scope and totals.
        payload = {
            "items": [{"productId": str(item.productId), "variantId": str(item.variantId),
                       "quantity": item.quantity} for item in confirmed.items],
            "customerName": confirmed.customerName,
            "customerPhone": confirmed.customerPhone,
            "shippingAddress": confirmed.shippingAddress,
            "notes": confirmed.notes,
            "confirmationSnapshot": snapshot,
        }
        return confirmed, payload

    @staticmethod
    def from_catalog(items: Iterable[OrderDraftItem], **customer_fields) -> OrderDraft:
        draft = OrderDraft(items=tuple(items), **customer_fields)
        return OrderManager.collecting_or_confirming(draft)
