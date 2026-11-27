import pytest

from app.schemas.response import AiResponse
from app.whatsapp_format import fix_line_breaks, to_whatsapp


@pytest.mark.parametrize("raw,expected", [
    ("أهلا\\n\\nعندنا **تيشيرت** بـ 250 جنيه", "أهلا\n\nعندنا *تيشيرت* بـ 250 جنيه"),
    ("Hi\\\\n\\\\nTotal: **500 EGP**", "Hi\n\nTotal: *500 EGP*"),          # double-escaped
    ("# Menu\n- Pizza\n* Burger\n\n\n\nThanks", "*Menu*\n• Pizza\n• Burger\n\nThanks"),
    ("[shop](https://x.com) ~~old~~ __new__", "shop (https://x.com) ~old~ *new*"),
    ("*bold* stays\nplain stays", "*bold* stays\nplain stays"),
])
def test_to_whatsapp(raw, expected):
    assert to_whatsapp(raw) == expected
    assert to_whatsapp(expected) == expected   # idempotent


def test_fix_line_breaks_leaves_markdown_for_the_guard():
    assert fix_line_breaks("a\\nb **x**") == "a\nb **x**"


def test_every_reply_leaves_through_ai_response_clean():
    r = AiResponse(intent="INQUIRY", reply="تمام\\n**السعر** 100", requiresReview=False, orderCandidate=None)
    assert r.reply == "تمام\n*السعر* 100"
