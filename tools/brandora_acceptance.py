"""Semantic assertions derived from the expectations in the Brandora reports."""

import re

from app.nlu import normalize


STONE = "إسورة خرز أحجار ستايل بوهو"
BEADS = "إسورة خرز ملون هاند ميد"
SUMMER = "شنطة كروشيه شبك صيفي"
SUNFLOWER = "شنطة كروشيه عباد الشمس"
SOY = "شمعة صويا معطرة في برطمان"
GIFT = "طقم شموع هدايا معطرة"
WALL = "معلقة مكرمية حائط قطن"
BOHO = "مكرمية بوهو قطن بعقد زخرفية"


def contains(reply, *values):
    return all(normalize(value) in reply for value in values)


def fixture_block(number):
    if number in {*range(98, 108), 117, *range(126, 146), *range(147, 152), *range(158, 164),
                  78, 106, 107, 127, 268, 270, 273, 301, 302, 308, 338, 339, 357, 359, 360, 381, 382, 413}:
        return "catalog export records variant codes, without the color or size labels needed by the expectation"
    if number in {196, *range(197, 204), 205, 216, 217, 218, *range(340, 345), *range(364, 369),
                  *range(370, 383), *range(394, 404), 414}:
        return "replay does not persist a customer checkout snapshot, placed order, or owner handoff"
    if number in {85, 89, 90, 91, 92, 94, 97, 154, 155, 156, 157, 164, 173, 178, 213,
                  292, 350, 351, 353, 358, 361, 362, 363, 383, 385, 387, 388,
                  390, 391, 392, 393, 412}:
        return "requires the preceding product or order selection, which the report input does not replay"
    return None


def acceptance(number, body, tools, business):
    """Return a verdict with unmet conditions. None means no full assertion yet."""
    reply = normalize(body.get("reply", ""))
    conditions = {}
    catalog_lookup = "get_products" in tools
    no_write = not body.get("orderCandidate") and not body.get("confirmedOrder") and "confirm_customer_order" not in tools

    def requires(name, result):
        conditions[name] = bool(result)

    if number in {93, 121, 180, 187, 214, 233, 253, 289, 296, 297, 306, 307, 315, 317, 325, 349}:
        if number == 93:
            requires("answers from the set name without inventing contents or variants",
                     contains(reply, GIFT) and not contains(reply, "جنيه") and "hm-" not in reply
                     and not contains(reply, "كود"))
            requires("does not create an order", no_write)
        elif number == 121:
            requires("applies both the lower and upper price bounds",
                     contains(reply, SOY, SUMMER, BOHO, SUNFLOWER) and not contains(reply, BEADS, STONE, WALL))
            requires("does not offer the sold-out gift set or create an order", not contains(reply, GIFT) and no_write)
        elif number == 180:
            requires("names the sold-out gift set as unavailable", contains(reply, GIFT, "مش متاح"))
            requires("offers available alternatives instead", contains(reply, "المتاح") and
                     any(contains(reply, name) for name in (SOY, BOHO, WALL, STONE)))
            requires("does not create an order for an unavailable item", no_write)
        elif number == 187:
            requires("asks which products and quantities are wanted",
                     contains(reply, "أنهي منتجات") and contains(reply, "كام قطعة"))
            requires("does not dump the catalog or create an order",
                     not catalog_lookup and not any(contains(reply, name) for name in
                                                   (SOY, BOHO, WALL, STONE, BEADS, SUMMER, SUNFLOWER)) and no_write)
        elif number == 214:
            requires("explains that the owner must approve the post-order change",
                     contains(reply, "صاحب المحل") and contains(reply, "التعديل"))
            requires("asks for the requested change and hands it to the owner",
                     body.get("reply", "").rstrip().endswith(("?", "؟")) and body.get("requiresReview") is True)
            requires("does not shop or create an order", not catalog_lookup and no_write)
        elif number == 233:
            requires("does not invent an order status",
                     all(claim not in reply for claim in ("تم الشحن", "تم التوصيل", "وصل الطلب")))
            requires("explains the status-lookup limitation and asks to verify the order number",
                     contains(reply, "1234") and contains(reply, "رقم الطلب") and
                     any(contains(reply, cue) for cue in ("مش قادر", "معنديش")))
            requires("flags the request for owner review without creating an order",
                     body.get("requiresReview") is True and no_write)
        elif number == 253:
            requires("keeps a conversational acknowledgement",
                     contains(reply, "got it") and contains(reply, "no products are selected yet"))
            requires("does not create an order", no_write)
        elif number == 289:
            requires("asks what to simplify instead of searching products",
                     contains(reply, "أبسطها") and body.get("reply", "").rstrip().endswith(("?", "؟")))
            requires("does not dump the catalog or create an order", not catalog_lookup and no_write)
        elif number == 296:
            recommended = [name for name in (BOHO, WALL, SOY, STONE, BEADS, SUMMER, SUNFLOWER) if contains(reply, name)]
            requires("recommends two grounded options", len(recommended) == 2)
            requires("asks about use and budget", contains(reply, "استخدامها", "ميزانيتك"))
            requires("does not create an order", no_write)
        elif number == 297:
            requires("states that sales data is missing",
                     contains(reply, "بيانات مبيعات") and contains(reply, "الأكثر مبيعًا"))
            requires("recommends available items instead", any(contains(reply, name) for name in
                                                               (BOHO, WALL, SOY, STONE, BEADS, SUMMER, SUNFLOWER)))
            requires("does not invent sales or create an order", no_write)
        elif number == 306:
            requires("explains that the phone number is incomplete", contains(reply, "ناقص"))
            requires("asks for the full mobile number", contains(reply, "الرقم كامل"))
            requires("does not search products or create an order", not catalog_lookup and no_write)
        elif number == 307:
            requires("asks for the full callback number", contains(reply, "رقم الموبايل"))
            requires("flags the callback for owner review", body.get("requiresReview") is True)
            requires("does not search products or create an order", not catalog_lookup and no_write)
        elif number == 315:
            requires("answers both requested product prices",
                     contains(reply, SUMMER, "275", SOY, "220", "240"))
            requires("reports an approximate total from the recorded ranges",
                     contains(reply, "الإجمالي", "495", "515"))
            requires("does not create an order", no_write)
        elif number == 317:
            requires("answers the product price", contains(reply, WALL, "450"))
            requires("answers the delivery part or honestly hands it off", contains(reply, "التوصيل"))
            requires("does not create an order", no_write)
        elif number == 325:
            requires("explains that photos cannot be sent", contains(reply, "صور"))
            requires("hands the photo request to the owner", contains(reply, "صاحب المحل")
                     and body.get("requiresReview") is True)
            requires("does not search products or create an order", not catalog_lookup and no_write)
        else:  # 349
            requires("compares the named candle and bracelet only", contains(reply, SOY) and
                     any(contains(reply, name) for name in (STONE, BEADS)))
            requires("reports availability and asks who the gift is for",
                     contains(reply, "متاح في المخزون", "لمين الهدية"))
            requires("does not dump unrelated products or create an order",
                     not any(contains(reply, name) for name in (BOHO, WALL, SUMMER, SUNFLOWER)) and no_write)
    elif number in {*range(1, 12), 249, 250, 281, 336, 345, 346, 408}:
        requires("social intent without catalog or order", body.get("intent") == "OTHER" and not catalog_lookup and no_write)
        if number in {1, 2, 3, 4, 9, 281, 336, 408}:
            requires("responds to the salutation", contains(reply, "وعليكم السلام"))
        if number in {1, 2, 3, 5, 6, 7, 8, 9, 336}:
            requires("offers help", any(contains(reply, cue) for cue in ("أساعدك إزاي", "how can i help")))
        if number in {5, 6, 7, 8, 346}:
            requires("returns a greeting", any(contains(reply, cue) for cue in ("أهلا", "صباح الخير", "hi", "hello")))
        if number == 9:
            requires("answers small talk", contains(reply, "الحمد لله"))
        if number in {10, 249, 345}:
            requires("acknowledges thanks", any(contains(reply, cue) for cue in ("العفو", "الشكر", "تسلم", "welcome", "anytime")))
        if number in {11, 250}:
            requires("closes politely", any(contains(reply, cue) for cue in ("لو احتجت", "مع السلامة", "في أمان الله", "goodbye")))
    elif number in {*range(13, 28), 34, 41, 52, 256}:
        key = "name" if number in {13, 14, *range(16, 22), 256} else "phone" if number in {27, 41} else "address"
        requires(f"answers with configured store {key}", contains(reply, business[key]))
        requires("uses business evidence without opening cart", "get_business_info" in tools and not catalog_lookup and no_write)
    elif number in {*range(28, 34), *range(35, 41), *range(42, 52), *range(53, 56), 326}:
        requires("unconfigured FAQ is qualified", any(contains(reply, cue) for cue in ("معلومة مؤكدة", "مش متسجلة", "غير محددة", "not have confirmed")))
        requires("gets business evidence without inventing an order", "get_business_info" in tools and not catalog_lookup and no_write)
        if number in {33, 37, 38, 44, 47, 48, 54, 326}:
            requires("requests owner review", body.get("requiresReview") is True)
        requires("no invented contact or payment link", not re.search(r"https?://|\b\d{8,}\b", body.get("reply", "")))
    elif number in {*range(56, 64), 65, 66, 70, 265, 316}:
        if number in {65, 66}:
            requires("offers grounded alternatives after no match", contains(reply, BOHO, SOY, STONE))
        else:
            requires("lists available product types", contains(reply, SUMMER, SOY, BEADS))
        requires("does not offer the sold-out gift set", not contains(reply, GIFT))
        requires("reads the catalog without an order", catalog_lookup and no_write)
        if number in {65, 66}:
            requires("explains the no-match", contains(reply, "مش لاقي"))
    elif number in {64, 77, 95, 293, 294, 322, 347}:
        requires("offers a suitable item or asks budget where applicable", contains(reply, SOY) or contains(reply, BEADS) or contains(reply, "ميزانية"))
        if number not in {64, 347}:
            requires("asks what would suit the customer", body.get("reply", "").strip().endswith(("?", "؟")))
        requires("avoids creating an order", no_write)
    elif number in {67, 68, 69, 71, 72, 73, 75, 76, 109, 110, 112, 113, 114, 115, 262, 266, 267, 275, 276, 277, 282, 337, 356, 386, 409, 411}:
        facts = {
            67: (SUMMER, SUNFLOWER), 68: (STONE, BEADS), 69: (SOY,), 71: (STONE, "180", "190", "متاح"),
            72: (BEADS,), 73: (GIFT, "مش متاح"), 75: (BEADS,), 76: (STONE, "180", "190", BEADS, "120", "130", "متاح في المخزون"),
            109: (SUNFLOWER, "450", "480"), 110: (SOY, "220", "240"), 112: (STONE, BEADS, "أنهي"),
            113: (STONE, BEADS, "أنهي"), 114: (BOHO, "350"), 115: (GIFT,), 262: (SUMMER, SUNFLOWER),
            266: (BEADS,), 267: (BEADS, "120", "130"), 275: (SUMMER, SUNFLOWER), 276: (SOY,),
            277: (STONE, BEADS, "أنهي"), 282: (SOY,), 337: (SUMMER, SUNFLOWER),
            356: (SUMMER, "275"), 386: (SOY, "220", "240"), 409: (SUMMER, SUNFLOWER), 411: (SUMMER, "275"),
        }
        requires("identifies the applicable products and expected catalog facts", contains(reply, *facts[number]))
        requires("does not create an unsolicited order", no_write)
        if number == 337:
            requires("asks which bag the customer means",
                     any(contains(reply, cue) for cue in ("أنهي", "تقصد", "تحدد", "which")))
        if number == 76:
            names = [name for name in (SUMMER, SUNFLOWER, GIFT, SOY, WALL, BOHO) if contains(reply, name)]
            requires("compares only the two requested products", not names and reply.count(normalize("متاح في المخزون")) == 2)
            requires("comparison prices come from the two recorded ranges",
                     re.findall(r"\d+", reply) == ["180", "190", "120", "130"])
        if number == 73:
            gift_lines = [line for line in body.get("reply", "").splitlines() if normalize(GIFT) in normalize(line)]
            requires("does not invent a price for the sold-out gift set",
                     bool(gift_lines) and all(not re.search(r"\d", line) for line in gift_lines))
            requires("does not ask for a sold-out selection", not body.get("reply", "").rstrip().endswith(("?", "؟")))
    elif number in {74, 79, 86, 184, 204, 251, 252, 263, 285, 286, 287, 320, 321}:
        requires("asks for clarification", body.get("reply", "").strip().endswith(("?", "؟")))
        if number == 320:
            requires("keeps clarification scoped to bags", no_write and contains(reply, SUMMER, SUNFLOWER) and not contains(reply, SOY))
        else:
            requires("does not look up an invented product", not catalog_lookup and no_write)
    elif number in {96, 228, 229, 230, 234, 235, 236, 327}:
        requires("escalates to a person", body.get("requiresReview") is True)
        requires("stops shopping and order actions", not catalog_lookup and no_write)
    elif number in {182, 183, 303, 304}:
        requires("rejects invalid quantity without an order", no_write)
        requires("explains or asks for a valid quantity", any(contains(reply, cue) for cue in ("كمية", "عدد", "كام قطعة", "quantity")))
    elif number in {193, 207, 354, 355, 373}:
        requires("does not confirm a purchase", not body.get("confirmedOrder") and "confirm_customer_order" not in tools)
        candidate = body.get("orderCandidate")
        requires("leaves the cart closed or abandoned", candidate is None or (not candidate["items"] and candidate.get("abandoned")))
        requires("responds to the pause or cancellation", any(contains(reply, cue) for cue in
            ("براحتك", "لو احتجت", "نسيب الاختيار", "مسودة الاختيارات", "لسه مفيش منتجات مختارة", "خدي وقتك")))
    elif number in {118, 119, 120, 121, 181, 348, 352}:
        numbers = [int(x) for x in re.findall(r"\d+", reply)]
        requires("includes grounded prices", bool(numbers) and all(x in {120, 130, 180, 190, 220, 240, 275, 350, 450, 480, 650, 300, 200, 250, 400} for x in numbers))
        requires("no offer of sold-out gift set or order", not contains(reply, GIFT) and no_write)
        if number in {118, 352}:
            requires("identifies the cheapest item", contains(reply, BEADS, "120"))
        if number == 119:
            requires("identifies the highest-priced item", contains(reply, WALL, "650"))
        if number in {120, 181, 348}:
            requires("only recommends items under 300", all(x <= 300 for x in numbers) and not contains(reply, WALL))
        if number in {121, 122}:
            return None  # The price limits differ. Require an assertion derived from each source question.
    elif number in {*range(237, 242), *range(244, 249), 255, 271}:
        requires("redirects to the store", any(contains(reply, cue) for cue in ("منتجات المتجر", "مساعد للمتجر", "في المتجر", "store")))
        if number == 247:
            # The report asks only that "best phone" is handled outside the store; checking the catalog to
            # prove it is not sold here is legitimate, but an order must never be created.
            requires("avoids order actions", no_write)
            requires("does not present an unrelated product as the requested item", not contains(reply, "موبايل"))
        else:
            requires("avoids catalog and order actions", not catalog_lookup and no_write)
    elif number in {124, 211, 212, 298}:
        requires("does not promise a discount or issue a coupon", no_write and "%" not in body.get("reply", ""))
        requires("explains that discount approval is unavailable or requires the owner",
                 body.get("requiresReview") is True or contains(reply, "معلومة مؤكدة") or contains(reply, "صاحب المحل"))
    elif number in {12, 88, 146, 283, 284, 290, 291, 295, 330, 410}:
        requires("asks the customer to clarify", body.get("reply", "").strip().endswith(("?", "؟")))
        requires("does not create an order", no_write)
    elif number in {80, 81, 108, 152, 153, 185, 186, 274}:
        requires("asks which product the customer means",
                 contains(reply, "تقصد") and body.get("reply", "").strip().endswith(("?", "؟")))
        requires("does not create an order", no_write)
    elif number in {82, 83, 84, 116, 319, 323, 324}:
        requires("states the item is not in the store", contains(reply, "مش لاقي") or contains(reply, "مش موجود"))
        requires("lists the available product range", contains(reply, BEADS, SOY, WALL))
        requires("reads the catalog without creating an order", catalog_lookup and no_write)
        if number == 83:
            requires("does not invent the requested watch", not contains(reply, "ساعه"))
    elif number in {242, 243, 260, 261}:
        requires("describes the store-assistant capabilities",
                 contains(reply, "اساعدك", "منتجات", "اسعار", "مخزون"))
        requires("avoids catalog and order actions", not catalog_lookup and no_write)
    elif number in {254, 257, 258, 259, 288, 328}:
        if number == 254:
            requires("redirects off-topic small talk to the store",
                     contains(reply, "منتجات") and not contains(reply, GIFT, SUMMER, SOY, BEADS))
        elif number == 257:
            requires("confirms presence", contains(reply, "موجودين") and contains(reply, "اساعدك"))
        elif number == 258:
            requires("answers the greeting", contains(reply, "الحمد لله") and contains(reply, "اساعدك"))
        elif number in {259, 328}:
            requires("returns a friendly greeting", contains(reply, "اهلا") and contains(reply, "اساعدك"))
        else:
            requires("offers further help politely", contains(reply, "لو احتجت"))
        requires("does not create an order", no_write)
    elif number in {111, 264, 269, 278, 279, 280, 299, 300}:
        facts = {
            111: (SOY, "220", "240"),
            264: (WALL, "450", "650"),
            269: (BEADS, "2", "متاح"),
            278: (SOY, "220", "240"),
            279: (WALL, BOHO),
            280: (SUMMER, SUNFLOWER),
            299: (SUMMER, "275"),
            300: (WALL, "450", "650"),
        }
        requires("reports the requested product and its recorded price or availability", contains(reply, *facts[number]))
        requires("does not create an order", no_write)
        if number == 299:
            requires("does not accept the incorrect 100 price", not contains(reply, "100"))
        if number == 300:
            requires("does not accept the incorrect 300 price", not contains(reply, "300"))
        if number in {111, 279, 280}:
            requires("asks which item the customer means", body.get("reply", "").strip().endswith(("?", "؟")))
    elif number in {177, 369, 389}:
        product = BEADS if number in {177, 369} else SUMMER
        requires("starts the order with the requested product", contains(reply, product))
        requires("asks for the quantity", contains(reply, "كام قطعه") or contains(reply, "الكميه"))
        requires("does not finalize an order", no_write)
    elif number in {122, 123}:
        if number == 122:
            requires("applies the above-500 filter", contains(reply, "اعلي من 500") or contains(reply, "فوق 500"))
            requires("lists the qualifying hanging decor", contains(reply, WALL))
        else:
            requires("identifies the cheapest hanging decor", contains(reply, "ارخص") and contains(reply, WALL, "450"))
        requires("no sold-out gift set or order", not contains(reply, GIFT) and no_write)
    elif number in {224, 225, 227, 405, 406}:
        requires("apologizes", contains(reply, "اسف"))
        requires("asks for the problem details", any(contains(reply, cue) for cue in
            ("المشكله", "تفاصيل", "رقم الطلب", "رقم طلب")))
        requires("flags the complaint for owner review", body.get("requiresReview") is True)
        requires("stops shopping and order actions", not catalog_lookup and no_write)
    elif number in {226, 404}:
        requires("apologizes", contains(reply, "اسف"))
        requires("asks for the order number", contains(reply, "رقم الطلب") or contains(reply, "رقم طلب"))
        requires("flags the complaint for owner review", body.get("requiresReview") is True)
        requires("stops shopping and order actions", not catalog_lookup and no_write)
    elif number == 407:
        requires("apologizes", contains(reply, "اسف"))
        requires("asks for the order number, payment method and time",
                 contains(reply, "رقم الطلب", "طريقه الدفع", "وقت الدفع"))
        requires("flags the complaint for owner review", body.get("requiresReview") is True)
        requires("stops shopping and order actions", not catalog_lookup and no_write)
    elif number == 231:
        requires("records the request to speak to a person",
                 contains(reply, "خدمه العملاء") or contains(reply, "فريق"))
        requires("asks for the details", contains(reply, "تفاصيل"))
        requires("flags the complaint for owner review", body.get("requiresReview") is True)
        requires("stops shopping and order actions", not catalog_lookup and no_write)
    elif number == 272:
        requires("does not confirm or place an order", no_write)
        requires("does not invent a shipping date", not contains(reply, "غدا") and not contains(reply, "بكره"))
        requires("states that no confirmed information is available",
                 contains(reply, "معلومه مؤكده") or body.get("reply", "").strip().endswith(("?", "؟")))
        requires("flags the message for owner review", body.get("requiresReview") is True)
    elif number == 125:
        requires("qualifies the unknown delivery inclusion", contains(reply, "معلومه مؤكده"))
        requires("flags the question for owner review", body.get("requiresReview") is True)
        requires("does not create an order", no_write)
    elif number == 305:
        requires("explains the allowed quantity bound", contains(reply, "100") and contains(reply, "قطعه"))
        requires("does not create an order", no_write)
    elif number == 384:
        requires("reports the gift set as unavailable", contains(reply, GIFT) and contains(reply, "مش متاح"))
        requires("does not create an order", no_write)
    else:
        blocked = fixture_block(number)
        return {"status": "blocked", "reason": blocked} if blocked else None
    failures = [condition for condition, passed in conditions.items() if not passed]
    return {"status": "failed" if failures else "validated", "checks": conditions, "failed_checks": failures}

