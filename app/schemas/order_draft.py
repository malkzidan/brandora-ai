"""AI-side checkout draft contract.

This is request/state reconstruction data, not a persisted order. Product IDs,
variant IDs and prices must originate from Backend catalog evidence; the model
never provides a substitute for Backend authorization or final order creation.
"""
from __future__ import annotations

from decimal import Decimal
from enum import Enum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr, model_validator


class OrderStage(str, Enum):
    COLLECTING = "COLLECTING"
    CONFIRMING = "CONFIRMING"
    CONFIRMED = "CONFIRMED"
    CANCELLED = "CANCELLED"


class OrderDraftItem(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    productId: UUID
    variantId: UUID
    productName: StrictStr = Field(min_length=1, max_length=200)
    variantLabel: StrictStr = Field(min_length=1, max_length=300)
    unitPrice: Decimal = Field(ge=Decimal("0"), decimal_places=2, max_digits=12)
    quantity: StrictInt = Field(ge=1, le=100)


class OrderDraft(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    stage: OrderStage = OrderStage.COLLECTING
    items: tuple[OrderDraftItem, ...] = Field(max_length=50)
    customerName: StrictStr | None = Field(default=None, max_length=200)
    customerPhone: StrictStr | None = Field(default=None, max_length=30)
    shippingAddress: StrictStr | None = Field(default=None, max_length=1000)
    notes: StrictStr | None = Field(default=None, max_length=500)
    revision: StrictInt = Field(default=0, ge=0)
    confirmationSnapshot: StrictStr | None = Field(default=None, max_length=128)

    @model_validator(mode="after")
    def valid_state(self) -> "OrderDraft":
        variants = [item.variantId for item in self.items]
        if len(set(variants)) != len(variants):
            raise ValueError("Duplicate order variant")
        if self.stage == OrderStage.CONFIRMING and self.missing_fields():
            raise ValueError("Cannot confirm a draft with missing fields")
        if self.stage == OrderStage.CONFIRMED and self.missing_fields():
            raise ValueError("Cannot confirm an incomplete draft")
        if self.stage == OrderStage.CONFIRMED and not self.confirmationSnapshot:
            raise ValueError("Confirmed draft requires a confirmation snapshot")
        return self

    def subtotal(self) -> Decimal:
        return sum((item.unitPrice * item.quantity for item in self.items), Decimal("0.00")).quantize(Decimal("0.01"))

    def missing_fields(self) -> tuple[str, ...]:
        missing: list[str] = []
        if not self.items:
            missing.append("items")
        if any(item.quantity < 1 for item in self.items):
            missing.append("quantity")
        if not self.customerName or len(self.customerName.split()) < 1:
            missing.append("customerName")
        if not self.customerPhone or len("".join(ch for ch in self.customerPhone if ch.isdigit())) < 8:
            missing.append("customerPhone")
        if not self.shippingAddress or len(self.shippingAddress.split()) < 2:
            missing.append("shippingAddress")
        return tuple(missing)
