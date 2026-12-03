"""Regression for the WhatsApp ordering e2e: ordinals, pronouns, AI-led checkout, no false handoff."""
import asyncio

import pytest

from app.chat.understanding import ordinal_index
from tests.checkout_harness import Conversation

FLOW = ["السلام عليكم", "عايزة أشوف المنتجات اللي عندكم", "عايزة أول منتج ظهر ده", "هاخد 2 منها"]


def run(coro):
    return asyncio.run(coro)


async def drive(conv, messages):
    return [await conv.say(text) for text in messages]


@pytest.mark.parametrize("text,expected", [
    ("عايزة أول منتج ظهر ده", 0), ("التاني", 1), ("المنتج رقم 3", 2), ("هاخد التالتة", 2),
    ("the last one", -1), ("اول مرة اطلب", None), ("عايز حاجه تانيه كمان", None), ("رقمي 01015193742", None),
])
def test_ordinal_index(text, expected):
    assert ordinal_index(text) == expected


@pytest.mark.parametrize("with_llm", [False, True])
def test_ordinal_and_pronoun_resolve_to_listed_product(with_llm):
    conv = Conversation(with_llm=with_llm)
    replies = run(drive(conv, FLOW))
    assert "مش لاقي" not in replies[2].reply and "مكرمية بوهو قطن بعقد زخرفية" in replies[2].reply
    assert "تقصد أنهي" not in replies[3].reply
    draft = replies[3].orderDraft
    assert draft and [(i.productName, i.quantity) for i in draft.items] == [("مكرمية بوهو قطن بعقد زخرفية", 2)]
    assert all(r.requiresReview is False for r in replies)


def test_second_item_by_ordinal():
    conv = Conversation(with_llm=False)
    replies = run(drive(conv, ["عايزة أشوف المنتجات اللي عندكم", "التاني ده بكام؟"]))
    assert "معلقة مكرمية" in replies[1].reply


def test_full_checkout_is_ai_led_and_never_hands_off():
    conv = Conversation(with_llm=True)  # the fake model misreads a bare number as HUMAN_HANDOFF
    replies = run(drive(conv, FLOW + ["ملك زيدان", "01015193742", "شبين القناطر القليوبية شارع المحطة",
                                       "لا خلي الكمية واحدة بس"]))
    assert "اسمك" in replies[3].reply
    assert "رقم موبايلك" in replies[4].reply and replies[4].orderDraft.customerName == "ملك زيدان"
    assert "عنوان" in replies[5].reply and replies[5].orderDraft.customerPhone == "201015193742"
    assert replies[6].orderDraft.stage.value == "CONFIRMING"
    assert replies[7].orderDraft.items[0].quantity == 1
    assert all(r.requiresReview is False for r in replies)
    assert all(calls <= 6 for _, _, calls in conv.log)          # request budget stays far below the cap
    assert not conv.backend.rejected                            # Backend accepted every revision


def test_unpatched_backend_asks_for_exact_confirmation_then_orders(monkeypatch):
    monkeypatch.setenv("BACKEND_LOOSE_CONFIRMATION", "false")
    conv = Conversation(with_llm=False)
    run(drive(conv, FLOW + ["ملك زيدان", "01015193742", "شبين القناطر القليوبية شارع المحطة"]))
    loose = run(conv.say("أيوه أكد الأوردر"))
    assert "أكد" in loose.reply and not conv.backend.confirmed
    done = run(conv.say("أكد"))
    assert done.confirmedOrder is not None and len(conv.backend.confirmed) == 1


@pytest.mark.parametrize("phrase", ["أيوه أكد الأوردر", "أكد الطلب", "تمام", "موافق", "أيوه", "أوكي"])
def test_flexible_confirmation_with_patched_backend(phrase):
    conv = Conversation(with_llm=False, loose_confirmation=True)
    run(drive(conv, FLOW + ["ملك زيدان", "01015193742", "شبين القناطر القليوبية شارع المحطة"]))
    done = run(conv.say(phrase))
    assert done.confirmedOrder is not None and len(conv.backend.confirmed) == 1


def test_invalid_phone_and_short_address_keep_the_question_open():
    conv = Conversation(with_llm=False)
    replies = run(drive(conv, FLOW + ["ملك زيدان", "0101519", "01015193742", "شارع", ]))
    assert replies[5].orderDraft is None and "مش واضح" in replies[5].reply
    assert replies[6].orderDraft.customerPhone == "201015193742"
    assert replies[7].orderDraft is None and "العنوان" in replies[7].reply


def test_bare_number_without_checkout_is_never_a_handoff():
    conv = Conversation(with_llm=True)
    reply = run(conv.say("01015193742"))
    assert reply.requiresReview is False


def test_name_with_ana_prefix_in_mixed_message():
    conv = Conversation(with_llm=False)
    run(drive(conv, FLOW))
    reply = run(conv.say("أنا ملك زيدان وعنواني شبين القناطر القليوبية شارع المحطة"))
    assert reply.orderDraft.customerName == "ملك زيدان"
    assert reply.orderDraft.shippingAddress == "شبين القناطر القليوبية شارع المحطة"
    assert "رقم موبايلك" in reply.reply


def test_ana_prefix_does_not_make_a_request_a_name():
    conv = Conversation(with_llm=False)
    run(drive(conv, FLOW))
    reply = run(conv.say("انا عايز اغير الكمية"))
    assert reply.orderDraft is None or reply.orderDraft.customerName is None


def test_rejected_confirmation_wording_keeps_confirming_stage():
    # Backend still on the exact allowlist while the AI accepts flexible wording
    conv = Conversation(with_llm=False, loose_confirmation=False)
    run(drive(conv, FLOW + ["ملك زيدان", "01015193742", "شبين القناطر القليوبية شارع المحطة"]))
    reply = run(conv.say("أيوه أكد الأوردر"))
    assert reply.orderDraft.stage.value == "CONFIRMING" and not reply.orderDraft.missing_fields()
    assert "أكد" in reply.reply
    assert run(conv.say("أكد")).confirmedOrder is not None
