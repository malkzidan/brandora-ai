"""Read-only views over Backend products: stock, effective prices, categories. No store-specific words."""
from __future__ import annotations

from decimal import Decimal

from ..schemas.backend import Product, ProductVariant


def variant_in_stock(variant: ProductVariant) -> bool:
    """Active and (untracked or recorded quantity above zero)."""
    return variant.isActive and (not variant.trackInventory or (variant.stockQuantity or 0) > 0)


def product_in_stock(product: Product) -> bool:
    if not product.isActive or not product.isSellable:
        return False
    return any(variant_in_stock(v) for v in product.variants) if product.variants else True


def all_variants_out_of_stock(product: Product) -> bool:
    """True only when the product's variant list is complete and every active variant has recorded stock 0."""
    if not product.isActive or not product.variants or product.variantsPagination.hasMore:
        return False
    active = [v for v in product.variants if v.isActive]
    return bool(active) and all(v.trackInventory and (v.stockQuantity or 0) <= 0 for v in active)


def price_range(product: Product) -> tuple[Decimal, Decimal] | None:
    """(min, max) effective price over the in-stock variants (base price when the product has no variant rows)."""
    prices = [v.effectivePrice for v in product.variants if variant_in_stock(v) and v.effectivePrice is not None]
    if not prices and not product.variants and product.basePrice is not None:
        prices = [product.basePrice]
    return (min(prices), max(prices)) if prices else None


def categories(products: list[Product]) -> list[str]:
    seen: list[str] = []
    for product in products:
        value = (product.attributes or {}).get("category")
        if isinstance(value, str) and value.strip() and value.strip() not in seen:
            seen.append(value.strip())
    return seen
