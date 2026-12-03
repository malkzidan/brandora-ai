"""Regression tests for the five E2E rounds: routing, domain-agnostic retrieval, multi-turn state, stock guards.

Everything runs the full signed /v2/ai/respond path offline against a handmade-goods catalog (see handmade_store.py).
"""
import pytest

from tests.handmade_store import HandmadeHarness, HmHarness

HEDGES = ("اتأكدتش", "ممكن يكون فيه اختيارات", "other options I haven't", "مش معنى كده")


def tools(h):
    return [c["tool"] for c in h.calls]


@pytest.fixture
def h():
    return HandmadeHarness()


# ------------------------------------------------------------------ Layer 1: social / presence / emoji / closing
@pytest.mark.parametrize("text", ["هلو", "عاملين اي", "اخباركم اي", "موجودين ؟", "حد هنا ؟", "ممكن اساعدك",
                                  "انا اول مره اكلمكم", "السلامعليكم", "👋", "🌹", "Assalamu alaikim", "Salam 3alekum", "Ahlan"])
def test_social_messages_get_a_friendly_reply_without_any_search(h, text):
    result = h.ask(text)
    assert result["intent"] == "OTHER" and result["requiresReview"] is False and result["orderCandidate"] is None
    assert "مش لاقي" not in result["reply"] and "مش قادر أتحقق" not in result["reply"]
    assert tools(h) == [] and h.model_calls == []


@pytest.mark.parametrize("text", ["تمام", "ماشي", "حاضر", "تمام كده", "أيوه", "Yes", "خلاص", "مش محتاجة حاجة", "بعدين", "هفكر وارجعلكم"])
def test_acknowledgements_without_context_close_politely_and_never_sell(h, text):
    result = h.ask(text)
    assert result["intent"] == "OTHER" and result["orderCandidate"] is None and result["requiresReview"] is False
    assert "?" not in result["reply"] and "؟" not in result["reply"]
    # "تمام"/"yes" may be a checkout confirmation, so the draft is looked up; no product search ever runs
    assert set(tools(h)) <= {"get_conversation_history"}


def test_brand_check_confirms_the_active_business_name(h):
    result = h.ask("Brandora?")
    assert "ركن الحرف اليدوية" in result["reply"] and result["requiresReview"] is False


@pytest.mark.parametrize("text", ["مين هيكسب ماتش الاهلي والزمالك", "اكتبلي كود بايثون يجمع رقمين"])
def test_out_of_scope_is_declined_without_searching(h, text):
    result = h.ask(text)
    assert "منتجات المتجر" in result["reply"] and result["orderCandidate"] is None
    assert tools(h) == []


@pytest.mark.parametrize("text", ["عايزة أكلم حد من العملاء", "خدمة العملاء", "عايز اكلم موظف", "حد يكلمني", "I want to talk to a human"])
def test_human_handoff_requires_review_and_never_creates_an_order(h, text):
    result = h.ask(text)
    assert result["requiresReview"] is True and result["orderCandidate"] is None
    assert "خدمة العملاء" in result["reply"] or "customer service" in result["reply"]
    assert tools(h) == []


def test_policy_question_without_confirmed_info_says_so_and_flags_review(h):
    result = h.ask("ممكن خصم عشان هاخد كمية ؟")
    assert result["reply"] == "معنديش معلومة مؤكدة عن ده دلوقتي."
    assert result["requiresReview"] is True and result["orderCandidate"] is None


def test_return_policy_question_is_not_mistaken_for_politics(h):
    assert "منتجات المتجر" not in h.ask("سياسة الاسترجاع ايه؟")["reply"]


@pytest.mark.parametrize(("message", "answer"), [
    ("السلم عليكم", "وعليكم السلام"),
    ("السلام عليكم، أخباركم إيه؟", "الحمد لله"),
    ("لا خالص، مش عايزة", "لو احتجت"),
])
def test_report_social_messages_do_not_search_or_sell(h, message, answer):
    result = h.ask(message)
    assert answer in result["reply"]
    assert result["requiresReview"] is False and result["orderCandidate"] is None
    assert set(tools(h)) <= {"get_conversation_history"} and not h.model_calls


@pytest.mark.parametrize("message", ["Hiiii ya", "Halooo", "هيلو", "heyyy there"])
def test_stretched_greetings_are_social_turns(h, message):
    result = h.ask(message)
    assert result["intent"] == "OTHER" and not result["requiresReview"]
    assert not tools(h) and not h.model_calls


@pytest.mark.parametrize("message", [
    "إيه الفرق بين مكرمية بوهو حائط وسلة قش مزخرفة؟",
    "Compare مكرمية بوهو حائط and سلة قش مزخرفة",
])
def test_named_comparison_shows_only_the_two_grounded_products(h, message):
    result = h.ask(message)
    assert "مكرمية بوهو حائط" in result["reply"] and "280" in result["reply"]
    assert "سلة قش مزخرفة" in result["reply"] and "خلص من المخزون" in result["reply"]
    assert "شنطة" not in result["reply"] and result["orderCandidate"] is None


@pytest.mark.parametrize("message", [
    "عايزة 0 شنطة", "عايزة ٠ شنطة", "I want 10001 pieces of this bag", "عايزة 101 شنطة", "عايزة -2 شنطة",
])
def test_invalid_purchase_quantity_asks_for_a_valid_count(h, message):
    result = h.ask(message)
    assert "١٠٠ قطعة" in result["reply"] or "100 pieces" in result["reply"]
    assert result["orderCandidate"] is None and result["requiresReview"] is False
    assert set(tools(h)) <= {"get_conversation_history"} and not h.model_calls


@pytest.mark.parametrize("size", ["مقاس ٦٠×٨٠", "60 × 80", "60x80", "الكبير", "خليه الكبير", "the larger one"])
def test_dimensions_resolve_against_the_active_products_declared_sizes(h, size):
    product = h.backend.products[1][0]
    product["options"] = {"المقاس": ["40×60 سم", "60×80 سم"]}
    product["variants"] = product["variants"][:2]
    for variant, value in zip(product["variants"], product["options"]["المقاس"]):
        variant["optionValues"] = {"المقاس": value}
    product["variants"][1].update(unitPrice="365.00", effectivePrice="365.00")
    product["variantsPagination"]["totalCount"] = len(product["variants"])
    listed = h.ask(product["name"] + " بكام؟")
    assert "40×60" in listed["reply"] and "60×80" in listed["reply"]
    selected = h.ask(size)
    assert "60×80" in selected["reply"] and "365" in selected["reply"]
    assert "40×60" not in selected["reply"] and selected["orderCandidate"] is None


@pytest.mark.parametrize("message", ["أي ألوان/اختيارات متاحة عندكم؟", "ايه المقاسات؟"])
def test_option_question_without_an_active_product_asks_for_the_product(h, message):
    result = h.ask(message)
    assert result["reply"] == "تقصد أنهي منتج؟"
    assert result["orderCandidate"] is None and result["requiresReview"] is False
    assert tools(h) == ["get_conversation_history"] and not h.model_calls


def test_incomplete_availability_question_asks_for_clarification_without_a_lookup(h):
    result = h.ask("عندكم؟ (من غير إيه)")
    assert "ممكن توضحلي" in result["reply"]
    assert result["orderCandidate"] is None and not result["requiresReview"]
    assert tools(h) == [] and not h.model_calls


def test_option_question_uses_active_product(h):
    first, selected = h.conversation("شنطة كروشية شيك صيفي بكام؟", "وفيه ألوان ايه")
    assert "الأبيض" in first["reply"] and "الأبيض" in selected["reply"]
    assert selected["orderCandidate"] is None and selected["requiresReview"] is False


def test_acknowledgment_with_purchase_keeps_the_active_product_and_variant(h):
    product = h.backend.products[1][0]
    h.ask(product["name"] + " بكام؟")
    result = h.ask("حلو، عايزة اتنين بيج")
    assert result["orderCandidate"]["items"] == [{
        "productId": product["id"], "variantId": product["variants"][0]["id"], "quantity": 2,
    }]
    added = h.ask("زودي واحدة")
    assert added["orderCandidate"]["items"] == [{
        "productId": product["id"], "variantId": product["variants"][0]["id"], "quantity": 3,
    }]
    reduced = h.ask("لا خليها واحدة")
    assert reduced["orderCandidate"]["items"] == [{
        "productId": product["id"], "variantId": product["variants"][0]["id"], "quantity": 1,
    }]


def test_bracelet_query_matches_catalog_across_language_and_plural_forms():
    h = HmHarness()
    product = h.backend.products[1][0]
    result = h.ask("عندكم اساور")
    assert product["name"] in result["reply"]
    result = h.ask("Do you have a colorful bead bracelet?")
    assert product["name"] in result["reply"]


@pytest.mark.parametrize(("message", "answer"), [
    ("اسم المتجرر ايه", "ركن الحرف اليدوية"),
    ("اسم البرند ايه", "ركن الحرف اليدوية"),
    ("انتو اسمكم ايه", "ركن الحرف اليدوية"),
    ("السلام عليكم، اسم المتجر ايه؟", "وعليكم السلام! اسم المتجر"),
    ("عنوانكم فين؟", "القاهرة"),
    ("رقم التليفون ايه", "01012345678"),
    ("التوصيل للمحافظات بكام؟", "35.00"),
    ("بتقبلوا كاش؟", "الدفع النقدي"),
    ("ينفع استرجاع؟", "خلال سبعة أيام"),
    ("ينفع استلم من الفرع؟", "الاستلام من الفرع غير متاح"),
    ("مواعيد الشغل النهاردة", "09:00"),
])
def test_report_store_questions_use_public_business_data(h, message, answer):
    info = h.backend.business_info[1]
    info["business"].update(address="القاهرة", phone="01012345678")
    business_id = info["business"]["id"]
    info["settings"] = dict(
        businessId=business_id, deliveryEnabled=True, deliveryFee="35.00",
        acceptsCash=True, pickupEnabled=False, returnPolicy="الاسترجاع خلال سبعة أيام.",
    )
    info["workingHours"] = [dict(
        businessId=business_id, dayOfWeek="MONDAY", isOpen=True, opensAt="09:00", closesAt="17:00",
    )]
    result = h.ask(message)
    assert answer in result["reply"]
    assert result["requiresReview"] is False and result["orderCandidate"] is None
    assert tools(h) == ["get_business_info"] and not h.model_calls


@pytest.mark.parametrize("message", [
    "هل عندكم ضمان لمدة سنة؟", "ينفع افتح الشحنة قبل ما ادفع؟",
    "عندكم صفحة على انستجرام؟", "ينفع توصل الخميس؟", "بتشحنوا لانهي محافظات",
])
def test_report_missing_specific_policy_does_not_fall_back_to_general_delivery(h, message):
    info = h.backend.business_info[1]
    info["settings"] = dict(businessId=info["business"]["id"], deliveryEnabled=True, deliveryFee="35.00")
    result = h.ask(message)
    assert "معنديش معلومة مؤكدة" in result["reply"] and "35.00" not in result["reply"]
    assert result["requiresReview"] is True and result["orderCandidate"] is None
    assert tools(h) == ["get_business_info"] and not h.model_calls


# ------------------------------------------------------------------ Layer 2: model-classified unmatched messages
def test_unmatched_message_goes_to_the_classifier_not_to_product_search():
    h = HandmadeHarness()
    text = "ايه رأيك في الجو النهارده يا فندم"
    h.intent_replies[text] = "OUT_OF_SCOPE"
    result = h.ask(text)
    assert "منتجات المتجر" in result["reply"] and "TurnIntent" in h.model_calls and tools(h) == []


# ------------------------------------------------------------------ retrieval: partial names, typos, plurals, variants, Franco
@pytest.mark.parametrize("text,expected", [
    ("مكرمية بوه", "مكرمية بوهو حائط"), ("مكرمية حايط", "مكرمية بوهو حائط"), ("شنطو كروشية شيك صيفي", "الأبيض"),
    ("هل طقم الشموع موجد ؟", "لافندر"), ("شموع", "لافندر"), ("شمعة", "لافندر"), ("شنطة كروشية طبيعي", "360"),
    ("3andkom makrameh boho?", "مكرمية بوهو حائط"), ("Sham3et soya", "لافندر"), ("makrame cotton", "مكرمية بوهو حائط"),
])
def test_fuzzy_partial_typo_plural_variant_and_franco_queries_find_the_catalog_product(h, text, expected):
    reply = h.ask(text)["reply"]
    assert expected in reply and "مش لاقي" not in reply and "couldn't find" not in reply


def test_english_words_are_translated_by_the_catalog_grounded_expander():
    h = HandmadeHarness()
    h.term_replies["Lavender jar"] = ["شمعة", "شموع", "لافندر"]
    reply = h.ask("Lavender jar")["reply"]
    assert "190" in reply and "CatalogTerms" in h.model_calls and "couldn't find" not in reply


def test_untranslatable_query_lists_what_is_in_stock_instead_of_a_dead_end(h):
    reply = h.ask("blorp zzz")["reply"]
    assert "ميدالية كروشية" in reply and "سلة قش" not in reply   # sold-out items are not offered


def test_no_hedging_disclaimer_anywhere(h):
    for text in ["مكرمية بوه", "شنطة كروشية عباد الشمس", "شموع", "3andkom makrameh boho?", "فيه حاجات متاحة ؟"]:
        assert not any(phrase in h.ask(text)["reply"] for phrase in HEDGES), text


# ------------------------------------------------------------------ catalog list / discovery / price filters
@pytest.mark.parametrize("text", ["فيه حاجات متاحة ؟", "ايه المنتجات الموجودة عندكم دلوقتي", "What is available now", "إيه اللي موجود ف المخزون"])
def test_catalog_questions_list_only_in_stock_items(h, text):
    result = h.ask(text)
    reply = result["reply"]
    assert "ميدالية كروشية" in reply and "طقم شموع صويا" in reply
    assert "سلة قش" not in reply and "تقصد أنهي" not in reply and "Which" not in reply
    assert result["orderCandidate"] is None


@pytest.mark.parametrize("text", ["عايزة حاجة للبيت", "عايزه حاجة ألبسها", "ممكن ترشحولي حاجة؟"])
def test_open_ended_discovery_shows_categories_and_asks_for_a_preference(h, text):
    reply = h.ask(text)["reply"]
    assert "شموع" in reply and ("ميزانية" in reply or "قسم" in reply)


def test_price_filters_use_effective_variant_prices(h):
    assert "ميدالية كروشية" in h.ask("إيه أرخص حاجة عندكم؟")["reply"] and "60" in h.ask("إيه أرخص حاجة عندكم؟")["reply"]
    priciest = h.ask("إيه أغلى حاجة عندكم؟")["reply"]
    assert "شنطة كروشية شيك صيفي" in priciest and "430" in priciest and "سلة قش" not in priciest
    under = h.ask("إيه المنتجات اللي سعرها أقل من 300؟")["reply"]
    assert all(name in under for name in ("ميدالية كروشية", "طقم شموع صويا", "مكرمية بوهو حائط"))
    assert "شنطة" not in under


# ------------------------------------------------------------------ stock guard
def test_ordering_a_fully_sold_out_product_does_not_ask_for_variant_or_quantity(h):
    result = h.ask("عايز اطلب سلة قش مزخرفة")
    reply = result["reply"]
    assert "مش متاح حاليًا" in reply and "المتاح بدله" in reply and "طقم شموع صويا" in reply
    assert "كام قطعة" not in reply and "تقصد أنهي" not in reply and "الحجم" not in reply
    assert result["orderCandidate"] is None


# ------------------------------------------------------------------ multi-turn state
def test_order_flow_keeps_product_variant_and_quantity_across_turns(h):
    first, second, third, fourth = h.conversation(
        "عايزه أطلب شنطة كروشية عباد الشمس", "هاتلي 2 من البيج", "لأ خليها 1 من الأسود بدل البيج", "أيوه تمام أكد الطلب")
    assert first["orderCandidate"] is None and "تقصد أنهي منتج" not in first["reply"]
    beige, black = h.product(1)["variants"][0]["id"], h.product(1)["variants"][1]["id"]
    assert second["orderCandidate"]["items"] == [{"productId": h.product(1)["id"], "variantId": beige, "quantity": 2}]
    assert third["orderCandidate"]["items"] == [{"productId": h.product(1)["id"], "variantId": black, "quantity": 1}]
    # confirmation goes through the checkout workflow: same draft, nothing is created by the AI itself
    assert fourth["orderCandidate"]["items"] == third["orderCandidate"]["items"] and "هراجع تفاصيل الطلب" in fourth["reply"]


def test_confirmation_with_nothing_selected_does_not_invent_an_order(h):
    result = h.ask("أيوه تمام أكد الطلب")
    assert result["orderCandidate"] is None and "مفيش منتجات مختارة" in result["reply"] and "تقصد أنهي" not in result["reply"]


def test_short_availability_follow_up_answers_about_the_active_product(h):
    h.ask("شنطة كروشية عباد الشمس بكام؟")
    reply = h.ask("متاح ؟")["reply"]
    assert "البيج" in reply and "متاح" in reply and "ميدالية" not in reply and "تقصد أنهي منتج" not in reply



# ------------------------------------------------------------------ real-catalog bugs (variants distinguished by a code)
@pytest.mark.parametrize("text", ["إيه المتاح عندكم؟", "ايه المتاح عندكم", "المتاح عندكم", "عندكم إيه", "المنتجات", "الكتالوج",
                                  "بتبيعوا إيه", "what do you have", "catalog"])
def test_general_catalog_phrases_list_in_stock_items_and_skip_sold_out_ones(text):
    reply = HmHarness().ask(text)["reply"]
    assert "إسورة خرز ملون هاند ميد" in reply and "شنطة كروشيه شبك صيفي" in reply
    assert "طقم شموع هدايا معطرة" not in reply and "مش قادر أتحقق" not in reply and "تقصد أنهي" not in reply


@pytest.mark.parametrize("follow_up", ["بكام دي؟", "عايزة واحدة", "فيه واحدة متاحة؟"])
def test_pronoun_follow_up_after_variant_list_keeps_the_product(follow_up):
    h = HmHarness()
    first = h.ask("عندكم إسورة خرز ملون؟")["reply"]
    assert first.count("إسورة خرز ملون هاند ميد") == 1 and "HM-BRACELET-BEADS-1" in first   # the list names its product
    reply = h.ask(follow_up)["reply"]
    assert "إسورة خرز ملون هاند ميد" in reply and "HM-BRACELET-BEADS-2" in reply
    assert "مش قادر أتحقق" not in reply and "مش لاقي" not in reply


@pytest.mark.parametrize("text", ["عايزة أطلب إسورة خرز ملون هاند ميد", "عايزة شنطة كروشيه شبك",
                                  "عايزه اطلب اسورة خرز ملون الاسم ملك العنوان مدينة نصر رقمي 01000000000"])
def test_purchase_intent_on_a_known_product_lists_variants_instead_of_failing(text):
    result = HmHarness().ask(text)
    assert result["intent"] == "PURCHASE_INTENT" and result["orderCandidate"] is None
    assert "HM-" in result["reply"] and "تقصد أنهي منتج" not in result["reply"] and "لم يتم إنشاء" not in result["reply"]


def test_requested_quantity_above_total_stock_is_called_out():
    reply = HmHarness().ask("عايزة 100 واحدة من إسورة خرز ملون")["reply"]
    assert "أكتر من المتاح" in reply and "100" in reply and "14" not in reply   # no stock number unless disclosure is enabled
    assert "أكتر من المتاح" not in HmHarness().ask("عايزة 3 من إسورة خرز ملون")["reply"]


def test_tracked_stock_limit_blocks_an_order_candidate(h):
    product = h.backend.products[1][0]
    result = h.ask(f"عايزة 7 من {product['name']} بيج")
    assert "الكمية دي مش متاحة بالكامل" in result["reply"]
    assert result["orderCandidate"] is None and result["requiresReview"] is True
