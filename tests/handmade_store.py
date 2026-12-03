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


def hm_catalog(business=1):
    """Eight handmade products whose variants are distinguished only by a code option (HM-BRACELET-BEADS-1 ...)."""
    def coded(no, name, base, rows, **kw):
        return _product(business, no, name, base, "الكود", rows, **kw)
    return [
        coded(1, "إسورة خرز ملون هاند ميد", "120.00", [("HM-BRACELET-BEADS-1", "120.00", 6), ("HM-BRACELET-BEADS-2", "130.00", 8)],
              category="اكسسوارات"),
        coded(2, "شنطة كروشيه شبك صيفي", "350.00", [("HM-BAG-MESH-1", "350.00", 5)], category="شنط"),
        coded(3, "مكرمية حائط بوهو", "280.00", [("HM-MACRAME-WALL-1", "280.00", 4)], category="ديكور"),
        coded(4, "طقم شموع هدايا معطرة", "200.00", [("HM-CANDLE-GIFT-1", "200.00", 0)], category="شموع"),
        coded(5, "ميدالية كروشيه", "60.00", [("HM-KEYCHAIN-1", "60.00", 20)], category="اكسسوارات"),
        coded(6, "سلة قش مزخرفة", "520.00", [("HM-BASKET-1", "520.00", 3)], category="ديكور"),
        coded(7, "كوستر خشب مطرز", "90.00", [("HM-COASTER-1", "90.00", 12)], category="ديكور"),
        coded(8, "حقيبة قماش مطبوعة", "240.00", [("HM-TOTE-1", "240.00", 7)], category="شنط"),
    ]


class HmHarness(HandmadeHarness):
    def __init__(self, **patch):
        super().__init__(**patch)
        self.backend.products[1] = hm_catalog(1)


def report_catalog(business=1):
    """The eight products in the report replay export, including the fully sold-out gift set."""
    def coded(no, name, base, rows, category=None):
        return _product(business, no, name, base, "كود", rows, category=category)
    return [
        coded(1, "مكرمية بوهو قطن بعقد زخرفية", "350.00",
              [("HM-MACRAME-BOHO-2", "350.00", 2), ("HM-MACRAME-BOHO-1", "350.00", 4)], category="ديكور"),
        coded(2, "معلقة مكرمية حائط قطن", "450.00",
              [("HM-MACRAME-WALL-2", "650.00", 2), ("HM-MACRAME-WALL-1", "450.00", 3)], category="ديكور"),
        coded(3, "طقم شموع هدايا معطرة", "280.00",
              [("HM-CANDLE-GIFT-2", "280.00", 0), ("HM-CANDLE-GIFT-1", "280.00", 0)], category="شموع"),
        coded(4, "شمعة صويا معطرة في برطمان", "220.00",
              [("HM-CANDLE-SOY-2", "240.00", 1), ("HM-CANDLE-SOY-1", "220.00", 7)], category="شموع"),
        coded(5, "إسورة خرز أحجار ستايل بوهو", "180.00",
              [("HM-BRACELET-STONE-1", "180.00", 6), ("HM-BRACELET-STONE-2", "190.00", 2)], category="اكسسوارات"),
        coded(6, "إسورة خرز ملون هاند ميد", "120.00",
              [("HM-BRACELET-BEADS-2", "130.00", 4), ("HM-BRACELET-BEADS-1", "120.00", 10)], category="اكسسوارات"),
        coded(7, "شنطة كروشيه شبك صيفي", "275.00",
              [("HM-BAG-MESH-2", "275.00", 0), ("HM-BAG-MESH-1", "275.00", 5)], category="شنط"),
        coded(8, "شنطة كروشيه عباد الشمس", "450.00",
              [("HM-BAG-SUNFLOWER-2", "480.00", 3), ("HM-BAG-SUNFLOWER-1", "450.00", 8)], category="شنط"),
    ]


class ReportHarness(HandmadeHarness):
    """The catalog from the Brandora report replay, with public store identity configured."""

    def __init__(self, **patch):
        super().__init__(**patch)
        self.backend.products[1] = report_catalog(1)
        self.backend.business_info[1]["business"].update(
            name="Brandora Test", address="Cairo, Egypt", phone="01012345678")
