"""A handmade-goods catalog (Arabic product records) driving the full signed /v2/ai/respond path offline.

It reproduces the product shapes behind the five E2E rounds (crochet bags with colour variants, macrame, candles, one
fully sold-out item) so routing/retrieval/multi-turn regressions can be tested without any network or model key.
"""
from copy import deepcopy

from app.chat.synthetic import identifier, page
from app.offline_demo import OfflineHarness


def _variants(business, product_no, pid, bid, option_name, rows):
    out = []
    for i, (value, price, stock) in enumerate(rows):
        out.append({"id": identifier(5, business * 1000 + product_no * 10 + i), "businessId": bid, "catalogItemId": pid,
                    "optionValues": {option_name: value} if option_name else {},
                    "unitPrice": price, "effectivePrice": price, "trackInventory": stock is not None,
                    "stockQuantity": stock, "isActive": True})
    return out


def _product(business, no, name, base, option_name, rows, *, description=None, category=None):
    bid, pid = identifier(1, business), identifier(4, business * 100 + no)
    variants = _variants(business, no, pid, bid, option_name, rows)
    options = {option_name: [v[0] for v in rows]} if option_name else {}
    return {"id": pid, "businessId": bid, "name": name, "description": description, "basePrice": base,
            "options": options, "attributes": {"category": category} if category else {}, "isActive": True,
            "isSellable": True, "variants": variants, "variantsPagination": page(variants)["pagination"]}


def handmade_catalog(business=1):
    return [
        _product(business, 1, "شنطة كروشية عباد الشمس", "350.00", "اللون",
                 [("بيج", "350.00", 6), ("أسود", "350.00", 4), ("طبيعي", "360.00", 2)],
                 description="شنطة كروشية مصنوعة يدويا", category="شنط"),
        _product(business, 2, "شنطة كروشية شيك صيفي", "420.00", "اللون",
                 [("أبيض", "420.00", 3), ("أزرق", "430.00", 5)], category="شنط"),
        _product(business, 3, "مكرمية بوهو حائط", "280.00", None, [("", "280.00", 7)],
                 description="قطعة مكرمية للتعليق على الحائط من القطن", category="ديكور"),
        _product(business, 4, "طقم شموع صويا", "190.00", "الرائحة",
                 [("لافندر", "190.00", 10), ("فانيليا", "190.00", 8)], category="شموع"),
        _product(business, 5, "ميدالية كروشية", "60.00", None, [("", "60.00", 25)], category="اكسسوارات"),
        _product(business, 6, "سلة قش مزخرفة", "520.00", "الحجم",
                 [("كبير", "520.00", 0), ("صغير", "480.00", 0)], category="ديكور"),   # sold out in every variant
    ]


class HandmadeHarness(OfflineHarness):
    """The offline signed-HTTP harness with the handmade catalog installed for business 1."""

    def __init__(self, **patch):
        super().__init__(**patch)
        self.backend.products[1] = handmade_catalog(1)
        self.backend.business_info[1] = {"business": {"id": identifier(1, 1), "name": "ركن الحرف اليدوية"}}

    def ask(self, text, history_rows=()):
        """One customer turn. Earlier turns are replayed from this harness's own stored conversation."""
        body = self.body(text, history_rows)
        result = self.send(body)
        assert result.status_code == 200, result.text
        return result.json()

    def conversation(self, *texts):
        return [self.ask(t) for t in texts]

    def product(self, no):
        return deepcopy(self.backend.products[1][no - 1])
