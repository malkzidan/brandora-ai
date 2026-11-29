from decimal import Decimal

import pytest

from app.data.fuzzy import is_noise, token_score, fold
from app.data.price_filter import parse_price_filter
from app.layer1 import closing_kind, fold as l1_fold, layer1_intent, social_kind
from app.schemas import Intent


@pytest.mark.parametrize("text,intent", [
    ("هلو", Intent.GREETING), ("السلامعليكم", Intent.GREETING), ("Salam 3alekum", Intent.GREETING), ("👋", Intent.GREETING),
    ("عاملين اي", Intent.SMALL_TALK), ("حد هنا ؟", Intent.SMALL_TALK), ("🌹", Intent.GREETING), ("Brandora?", Intent.BRAND_CHECK),
    ("عايزة أكلم حد من العملاء", Intent.HUMAN_HANDOFF), ("مين هيكسب ماتش الاهلي والزمالك", Intent.OUT_OF_SCOPE),
    ("إيه المنتجات اللي سعرها أقل من 300؟", Intent.PRICE_FILTER), ("ايه المنتجات الموجودة عندكم", Intent.CATALOG_LIST),
    ("ممكن ترشحولي حاجة؟", Intent.DISCOVERY)])
def test_layer1_intents(text, intent):
    assert layer1_intent(text) == intent


@pytest.mark.parametrize("text", ["شنطة كروشية طبيعي", "هاتلي 2 من البيج", "اهلا عايز شنطة", "سياسة الاسترجاع ايه؟", "Do you gift wrap?",
                                  "متاح ؟", "مش محتاجة حاجة", "makrame cotton"])
def test_layer1_leaves_product_policy_and_follow_up_messages_alone(text):
    assert layer1_intent(text) is None


def test_closing_kinds():
    assert closing_kind("تمام") == "CLOSING" and closing_kind("بعدين") == "CLOSING_DEFER"
    assert closing_kind("مش محتاجة حاجة") == "DECLINED" and closing_kind("باي") == "CLOSING_BYE"
    assert closing_kind("اكتبلي كود بايثون") is None and closing_kind("شنطة بيج") is None


def test_fold_fixes_glued_salam_and_colloquial_aye():
    assert l1_fold("السلامعليكم") == "السلام عليكم" and "ايه" in l1_fold("عاملين اي").split()
    assert social_kind("ممكن اساعدك") == "SMALL_TALK"


def test_price_filter_modes():
    assert parse_price_filter("إيه أرخص حاجة عندكم؟").mode == "cheapest"
    assert parse_price_filter("إيه أغلى حاجة عندكم؟").mode == "most_expensive"
    under = parse_price_filter("المنتجات اللي سعرها أقل من 300")
    assert under.mode == "under" and under.amount == Decimal(300) and under.terms == ()
    assert parse_price_filter("منتجات فوق 500 جنيه").mode == "above"
    assert parse_price_filter("أرخص شنطة عندكم").terms == ("شنطه",)
    assert parse_price_filter("قصدي الأسود والأبيض أنهي أرخص؟") is None   # option comparison, not a catalog filter


@pytest.mark.parametrize("a,b,minimum", [("مكرمية", "مكرميه", 1.0), ("شنطو", "شنطة", .8), ("شموع", "شمعة", .8),
                                         ("makrameh", "مكرمية", .8), ("sham3et", "شموع", .6), ("cotton", "قطن", .6),
                                         ("بوه", "بوهو", .7)])
def test_fuzzy_token_scores(a, b, minimum):
    assert token_score(fold(a), fold(b)) >= minimum


def test_fuzzy_does_not_confuse_unrelated_words_and_drops_typo_noise():
    assert token_score(fold("شنطة"), fold("شمعة")) == 0 and token_score(fold("makrame"), fold("شنطة")) == 0
    assert is_noise("موجد") and not is_noise("شنطو")


def test_checkout_confirmation_accepts_the_full_e2e_sentence_but_not_mixed_requests():
    from app.schemas.order_draft import is_checkout_confirmation as confirms
    assert confirms("أيوه تمام أكد الطلب") and confirms("confirm the order") and confirms("تمام")
    assert not confirms("تمام بس غير اللون") and not confirms("أكد الطلب بس عايز خصم") and not confirms("ماشي")
