"""Regression tests for the report-driven fixes: complaints, help, delivery, enumeration, price filters, custom work."""
import pytest

from tests.handmade_store import HandmadeHarness, HmHarness, ReportHarness


def tools(h):
    return [c["tool"] for c in h.calls]


@pytest.fixture
def h():
    return HandmadeHarness()


def test_delayed_complaint_asks_for_the_order_number(h):
    result = h.ask("الاوردر اتاخر")
    assert "آسف" in result["reply"] and "رقم الطلب" in result["reply"]
    assert result["requiresReview"] is True and result["orderCandidate"] is None
    assert tools(h) == [] and not h.model_calls


def test_generic_complaint_asks_for_details_without_promising_compensation(h):
    result = h.ask("المنتج وصلني بايظ")
    assert "آسف" in result["reply"] and "المشكلة" in result["reply"]
    assert "تعويض" not in result["reply"]
    assert result["requiresReview"] is True and result["orderCandidate"] is None
    assert tools(h) == [] and not h.model_calls


@pytest.mark.parametrize("message", ["انت مين؟", "انت روبوت؟", "ازاي استخدم البوت؟", "ازاي اطلب؟"])
def test_self_intro_and_help_describe_the_store_assistant(h, message):
    result = h.ask(message)
    assert all(word in result["reply"] for word in ("المنتجات", "الأسعار", "المخزون"))
    assert result["requiresReview"] is False and result["orderCandidate"] is None
    assert tools(h) == [] and not h.model_calls


def test_delivery_duration_uses_the_recorded_delivery_notes(h):
    info = h.backend.business_info[1]
    info["settings"] = dict(businessId=info["business"]["id"], deliveryEnabled=True,
                            deliveryNotes="التوصيل خلال 3 أيام عمل.")
    result = h.ask("بتوصلوا القاهرة في كام يوم؟")
    assert "التوصيل خلال 3 أيام عمل" in result["reply"]
    assert result["requiresReview"] is False and result["orderCandidate"] is None
    assert tools(h) == ["get_business_info"] and not h.model_calls


def test_enumerated_product_types_are_matched_one_by_one():
    h = HmHarness()
    h.backend.products[1][3]["name"] = "شمعة صويا معطرة"   # make the candle a strong single-term match
    result = h.ask("عندكم شنط وشموع واسورات؟")
    reply = result["reply"]
    assert "شنطة كروشيه شبك صيفي" in reply
    assert "شمعة صويا معطرة" in reply
    assert "إسورة خرز ملون هاند ميد" in reply
    assert "مش لاقي" not in reply and result["orderCandidate"] is None


def test_cheapest_with_a_definite_plural_keeps_the_price_filter(h):
    result = h.ask("أرخص الشنط عندكم")
    assert "شنطة كروشية عباد الشمس" in result["reply"] and "350" in result["reply"]
    assert "مفيش منتجات" not in result["reply"] and result["orderCandidate"] is None


def test_custom_colour_request_is_a_handoff_not_a_catalog_order():
    h = HmHarness()
    result = h.ask("عايزة الشنطة بلون مخصوص زي الصورة")
    assert "الطلبات المخصوصة" in result["reply"]
    assert result["requiresReview"] is True and result["orderCandidate"] is None
    assert tools(h) == [] and not h.model_calls


def test_no_match_names_the_store_and_offers_alternatives(h):
    result = h.ask("عايزة عطر")
    assert "مش لاقي المنتج ده في المتجر" in result["reply"]
    assert "طقم شموع صويا" in result["reply"]
    assert result["orderCandidate"] is None and "get_products" in tools(h)


@pytest.mark.parametrize(("message", "answer"), [("مكرمه", "HM-MACRAME-WALL-1"), ("كروشي", "شنطة كروشيه")])
def test_common_misspellings_still_reach_the_catalog_message(message, answer):
    reply = HmHarness().ask(message)["reply"]
    assert answer in reply and "مش لاقي" not in reply


def test_franco_price_question_matches_the_arabic_product():
    h = HmHarness()
    h.backend.products[1][2]["name"] = "معلقة مكرمية حائط قطن"
    reply = h.ask("bkam el mo3alaa")["reply"]
    assert "HM-MACRAME-WALL-1" in reply and "280" in reply and "مش لاقي" not in reply


# ------------------------------------------------------------------ report replay cases 93-349
def test_set_contents_describes_only_the_recorded_catalog_data():
    h = ReportHarness()
    result = h.ask("ايه اللي جوه الطقم؟")
    reply = result["reply"]
    assert "طقم شموع هدايا معطرة" in reply
    # The export has no description, so the answer must not invent components, price, stock or variant codes.
    assert "جنيه" not in reply and "HM-" not in reply and "كود" not in reply
    assert result["orderCandidate"] is None and tools(h) == ["get_products"]


def test_price_range_interprets_both_bounds():
    h = ReportHarness()
    reply = h.ask("المنتجات من 200 لحد 500")["reply"]
    for name in ("شمعة صويا معطرة في برطمان", "شنطة كروشيه شبك صيفي",
                 "مكرمية بوهو قطن بعقد زخرفية", "شنطة كروشيه عباد الشمس"):
        assert name in reply
    for name in ("إسورة خرز ملون هاند ميد", "إسورة خرز أحجار ستايل بوهو", "معلقة مكرمية حائط قطن"):
        assert name not in reply
    assert h.ask("المنتجات من 200 لحد 500")["orderCandidate"] is None


def test_gift_recommendation_never_offers_the_sold_out_gift_set_as_purchasable():
    h = ReportHarness()
    result = h.ask("عندكم منتجات هدايا؟")
    reply = result["reply"]
    assert "طقم شموع هدايا معطرة" in reply and "مش متاح" in reply
    assert "المتاح بدله" in reply and "شمعة صويا معطرة في برطمان" in reply
    assert result["orderCandidate"] is None


def test_broad_purchase_asks_for_products_and_quantities_without_dumping_the_catalog():
    h = ReportHarness()
    result = h.ask("عايزة اشتري كل حاجة")
    reply = result["reply"]
    assert "أنهي منتجات" in reply and "كام قطعة" in reply
    assert not any(name in reply for name in ("مكرمية بوهو", "شمعة صويا", "شنطة كروشيه"))
    assert result["orderCandidate"] is None and "get_products" not in tools(h)


def test_post_order_change_requires_owner_approval_and_asks_for_the_details():
    h = ReportHarness()
    result = h.ask("ينفع اغير المقاس بعد الطلب؟")
    reply = result["reply"]
    assert "صاحب المحل" in reply and "التعديل" in reply and reply.rstrip().endswith(("?", "؟"))
    assert result["requiresReview"] is True and result["orderCandidate"] is None
    assert "get_products" not in tools(h)


def test_order_status_is_handled_honestly_and_requests_the_order_number():
    h = ReportHarness()
    result = h.ask("طلبي رقم 1234 وصل فين")
    reply = result["reply"]
    assert "1234" in reply and ("مش قادر" in reply or "معنديش" in reply)
    assert "رقم الطلب" in reply
    assert all(claim not in reply for claim in ("تم الشحن", "تم التوصيل", "وصل الطلب"))
    assert result["requiresReview"] is True and result["orderCandidate"] is None


def test_short_acknowledgment_keeps_conversational_language():
    h = ReportHarness()
    result = h.ask("ok")
    assert result["reply"].startswith("Got it!") and "No products are selected yet" in result["reply"]
    assert result["orderCandidate"] is None


def test_simplify_asks_what_to_explain_instead_of_searching_the_catalog():
    h = ReportHarness()
    result = h.ask("مش فاهمة")
    reply = result["reply"]
    assert "أبسطها" in reply and reply.rstrip().endswith(("?", "؟"))
    assert not any(name in reply for name in ("مكرمية بوهو", "شمعة صويا", "شنطة كروشيه"))
    assert result["orderCandidate"] is None and "get_products" not in tools(h)


def test_guided_choice_recommends_two_items_and_asks_about_use_and_budget():
    h = ReportHarness()
    result = h.ask("مش عارفة اختار")
    reply = result["reply"]
    recommended = [name for name in ("مكرمية بوهو قطن بعقد زخرفية", "معلقة مكرمية حائط قطن",
                                     "شمعة صويا معطرة في برطمان", "إسورة خرز أحجار ستايل بوهو",
                                     "إسورة خرز ملون هاند ميد", "شنطة كروشيه شبك صيفي",
                                     "شنطة كروشيه عباد الشمس") if name in reply]
    assert len(recommended) == 2
    assert "استخدامها" in reply and "ميزانيتك" in reply
    assert result["orderCandidate"] is None


def test_best_seller_question_states_the_missing_sales_data_and_recommends_available_items():
    h = ReportHarness()
    result = h.ask("اللي بيتباع اكتر")
    reply = result["reply"]
    assert "بيانات مبيعات" in reply and "الأكثر مبيعًا" in reply
    assert "مكرمية بوهو قطن بعقد زخرفية" in reply
    assert result["orderCandidate"] is None


def test_incomplete_phone_number_requests_the_full_mobile_number():
    h = ReportHarness()
    result = h.ask("رقمي 123")
    reply = result["reply"]
    assert "ناقص" in reply and "الرقم كامل" in reply
    assert "تقصد أنهي" not in reply
    assert result["orderCandidate"] is None and tools(h) == []


def test_callback_request_without_a_number_requests_the_full_number():
    h = ReportHarness()
    result = h.ask("اتصلوا بيا")
    assert "رقم الموبايل" in result["reply"]
    assert result["requiresReview"] is True and result["orderCandidate"] is None
    assert tools(h) == []


def test_compound_price_question_answers_every_requested_product_and_the_total():
    h = ReportHarness()
    result = h.ask("عايزة شنطة كروشيه صيفي وشمعة صويا بكام الاتنين")
    reply = result["reply"]
    assert "شنطة كروشيه شبك صيفي" in reply and "275" in reply
    assert "شمعة صويا معطرة في برطمان" in reply and "220" in reply and "240" in reply
    assert "الإجمالي" in reply and "495" in reply and "515" in reply
    assert result["orderCandidate"] is None


def test_product_price_and_delivery_question_answers_both_parts():
    h = ReportHarness()
    info = h.backend.business_info[1]
    from app.chat.synthetic import identifier
    info["settings"] = dict(businessId=identifier(1, 1), deliveryEnabled=True, deliveryFee="35.00",
                            deliveryNotes="التوصيل خلال 3 أيام عمل.")
    result = h.ask("بكام المعلقة وفيه توصيل؟")
    reply = result["reply"]
    assert "معلقة مكرمية حائط قطن" in reply and "450" in reply
    assert "التوصيل متاح" in reply and "35.00" in reply
    assert result["requiresReview"] is False and result["orderCandidate"] is None


def test_product_price_and_delivery_question_hands_off_when_delivery_is_unrecorded():
    h = ReportHarness()
    result = h.ask("بكام المعلقة وفيه توصيل؟")
    assert "معلقة مكرمية حائط قطن" in result["reply"]
    assert "معلومات التوصيل مش متسجلة" in result["reply"]
    assert result["requiresReview"] is True and result["orderCandidate"] is None


def test_image_request_is_declined_honestly_and_handed_to_the_owner():
    h = ReportHarness()
    result = h.ask("ممكن صورة المنتج؟")
    reply = result["reply"]
    assert "صور" in reply and "صاحب المحل" in reply
    assert result["requiresReview"] is True and result["orderCandidate"] is None
    assert "get_products" not in tools(h)


def test_named_gift_comparison_uses_two_products_and_asks_who_it_is_for():
    h = ReportHarness()
    result = h.ask("مش عارفة اختار بين الشمعة والاسورة")
    reply = result["reply"]
    assert "شمعة صويا معطرة في برطمان" in reply and "إسورة خرز" in reply
    assert "متاح في المخزون" in reply and "لمين الهدية" in reply
    assert all(name not in reply for name in ("مكرمية بوهو", "معلقة مكرمية", "شنطة كروشيه"))
    assert result["orderCandidate"] is None
