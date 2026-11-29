"""Regression tests for the five E2E rounds: routing, domain-agnostic retrieval, multi-turn state, stock guards.

Everything runs the full signed /v2/ai/respond path offline against a handmade-goods catalog (see handmade_store.py).
"""
import pytest

from tests.handmade_store import HandmadeHarness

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
    h.term_replies["Soy candle"] = ["شمعة", "شموع", "صويا"]
    reply = h.ask("Soy candle")["reply"]
    assert "190" in reply and "CatalogTerms" in h.model_calls and "couldn't find" not in reply


def test_untranslatable_query_lists_what_is_in_stock_instead_of_a_dead_end(h):
    reply = h.ask("Soy candle")["reply"]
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
