"""Layer 1: instant, deterministic recognition of messages that never need a product search or a model call.

Covers social / presence greetings (Arabic, Egyptian colloquial, Franco and English), emoji-only messages, brand checks,
human-handoff requests, obviously out-of-scope requests, "what do you have" catalog questions, open-ended discovery and
price filters. Acknowledgements / closings / deferrals ("تمام", "بعدين") are recognised separately by
:func:`closing_kind` because they only mean "goodbye" when no question or order is pending.

Everything here is language-level (greetings, verbs, filler words). Nothing mentions a product, a category or a store.
"""
from __future__ import annotations

import re
import unicodedata

from .data.price_filter import parse_price_filter
from .nlu import normalize
from .schemas import Intent

PLATFORM_NAMES = frozenset({"brandora", "براندورا"})

_ARABIC = re.compile(r"[\u0600-\u06FF]")
_LATIN_WORDS = re.compile(r"[a-z0-9]+")


# --------------------------------------------------------------------------- normalisation


def fold(text: str) -> str:
    """normalize() plus the colloquial fixes Layer 1 needs: glued "السلامعليكم", "اي"/"ايش" -> "ايه"."""
    n = normalize(text)
    n = re.sub(r"(?<!\w)(?:ال)?سلا? ?م ?عليكم(?!\w)", "السلام عليكم", n)
    n = re.sub(r"(?<!\S)(?:اي|ايش)(?!\S)", "ايه", n)
    return n


def is_symbols_only(text: str) -> bool:
    """True for "👋", "🌹", "❤️" ... (no letters or digits at all)."""
    chars = [c for c in text if not c.isspace() and unicodedata.category(c) not in {"Mn", "Cf", "Me"}]
    return bool(chars) and all(unicodedata.category(c) in {"So", "Sk", "Sm"} for c in chars)


_GREETING_EMOJI = set("👋🙋🌹🌸🌷💐🌺😊☺🙂😄😃😀🤗🤝✋")


# --------------------------------------------------------------------------- phrase tables (folded Arabic)

_GREETINGS = (
    "السلام عليكم", "وعليكم السلام", "سلام عليكم", "سلام", "هلو", "هالو", "هيلو", "هلا", "هاي", "اهلا", "اهلين", "مرحبا",
    "مرحبتين", "صباح الخير", "صباح النور", "مساء الخير", "مساء النور", "نهارك سعيد", "نهارك فل", "يا هلا", "صباحو",
)
_HOW_ARE_YOU = (
    "عامل ايه", "عاملين ايه", "عامله ايه", "ازيك", "ازيكم", "ازي حضرتك", "اخبارك", "اخباركم", "اخبارك ايه",
    "اخباركم ايه", "ايه الاخبار", "ايه اخبارك", "ايه اخباركم", "كيف حالك", "كيفك", "شخبارك",
)
_PRESENCE = (
    "موجودين", "انتو موجودين", "انتوا موجودين", "انتم موجودين", "هل انتم موجودين", "هل انتو موجودين", "حد هنا",
    "فيه حد", "في حد", "هل فيه حد", "هل في حد", "ايه حد", "حد موجود", "حد يرد", "حد معايا", "الو", "الو الو",
)
_ASK_AWAY = ("ممكن اساعدك", "ممكن اسالك", "ممكن اسال", "عندي سؤال", "عايز اسال", "عايزه اسال", "عاوز اسال", "ممكن سؤال")
_FIRST_TIME = re.compile(r"اول مره (?:اكلمكم|اكلمك|اتعامل|اطلب|معاكم)|جديد عندكم|اول تعامل")
_TAIL = frozenset("والله بيك بيكم بيكي وسهلا يا باشا فندم حضرتك حضرتكم دكتور دكتوره استاذ استاذه ايه كلكم جميعا جماعه معلم كل "
                  "قمر ورحمه الله وبركاته الاخوه معاكم انتم انتو ده ديه".split())

_LATIN_GREETINGS = frozenset("hi hello helo hallo halo hey ahlan ahlen ahla marhaba mar7aba salam slm yo sup".split())
_LATIN_TAIL = frozenset("there everyone all team guys sir madam ya".split())
_LATIN_SALAM_TAIL = re.compile(r"^(?:w|wa|rahmat|allah|barakatu|wabarakatuh|[a3]*l[a-z]*k[a-z]*)$")
_LATIN_HOW = re.compile(r"^(?:how are (?:you|u)|how r u|how is it going|kefak|kifak|ezayak\w*|ezayek|ezzayak|e5barak\w*|a5barak\w*|"
                        r"3amel eh|3amel e|3amlin eh)$")
_LATIN_PRESENCE = re.compile(r"^(?:is )?(?:any ?(?:one|body) (?:here|there)|are you (?:there|here)|hello is (?:any ?one|someone) there)$")

_HANDOFF = (
    re.compile(r"حد (?:من|في) (?:ال)?(?:عملاء|خدمه|فريق|موظفين|اداره|مسوولين)"),
    re.compile(r"خدمه (?:ال)?عملاء"),
    re.compile(r"(?:اكلم|اتكلم|اتواصل|كلم|تواصل|اتصل|اطلب)\S* (?:مع |ب)?(?:حد|انسان|شخص|بني ادم|موظف|مسوول|مسيول|"
               r"المدير|صاحب|مدير|ممثل|مندوب)"),
    re.compile(r"(?:حد|موظف|مسوول|مسيول|مندوب) (?:يكلمني|يتواصل|يرد|يتصل|يكلمنا|يساعدني)"),
    re.compile(r"(?<!\S)(?:ال)?موظف\S{0,2}(?!\S)"),
    re.compile(r"customer (?:service|support|care)|human|real person|live agent|(?<!\S)agent(?!\S)|representative|"
               r"talk to (?:a |an |some ?one |a real )?(?:person|human|someone|agent)|speak (?:to|with)"),
)
_FOOTBALL = re.compile(r"(?:ماتش|مباراه|كوره|دوري|الاهلي|الزمالك|ريال مدريد|برشلونه|مين (?:هيكسب|هيفوز)|football|soccer)")
_CODE_VERB = re.compile(r"(?:اكتب|اعمل|ابرمج|برمج|اكتبلي|اعملي|write|create|make|generate|code)")
_CODE_NOUN = re.compile(r"(?:كود|بايثون|python|javascript|برنامج|سكريبت|script|function|دال[هة]|برمجه|html|sql)")
_OFF_TOPIC = re.compile(r"(?:طقس|درجه الحراره|الجو عامل ايه|weather|انتخابات|(?:مين|من هو) (?:ال)?(?:رئيس|رييس)|who is the president|"
                        r"نكته|joke|ترجم|translate|عاصمه|capital of|"
                        r"حل(?:ي|لي)? (?:لي )?(?:واجب|مساله)|(?:نصيحه|ساعدني) (?:في )?(?:المذاكره|مذاكرتي)|"
                        r"(?:بتحب|بتحبي|بتفضل|بتفضلي|do you (?:like|love|prefer)))")
_META_QUESTION = re.compile(r"(?:ya3ni|يعني|معني|معنى)\s+(?:eh|eih|ايه|إيه)|what does .{1,40} mean")


def _latin_gibberish(text: str) -> bool:
    """A five-consonant run (\"asdfgh\") is noise, not a product or an English word."""
    return any(re.search(r"[bcdfghjklmnpqrstvwxz]{5,}", word) for word in re.findall(r"[a-z]{4,}", text))

_CATALOG_LIST = (
    re.compile(r"^(?:3and(?:kom|ak)|3nd(?:kom|ak)) (?:eh|eih|e)$"),
    re.compile(r"^(?:عندكم|عدكم|عندكو|عندك) (?:منتجات ايه|ايه من المنتجات)$"),
    re.compile(r"^ايه (?:ال)?(?:متاح|موجود|متوفر)(?: عندكم)?$"),
    re.compile(r"^(?:وريني اللي عندكم|(?:عايز\w*|عاوز\w*) اتفرج)$"),
    re.compile(r"(?:ايه|شو)\s+(?:هي\s+)?(?:ال)?(?:منتجات|حاجات|اصناف|اشيا)"),
    re.compile(r"(?:فيه|في|عندكم|عندك|عندكو)\s+(?:ايه|اي حاجه|حاجات|حاجه|منتجات)(?:\s+(?:متاح\S*|موجود\S*|جديد\S*|دلوقتي))?$"),
    re.compile(r"(?:ال)?(?:متاح|موجود|متوفر)\S*\s+(?:ايه|دلوقتي|عندكم|حاليا)$"),
    re.compile(r"(?:اللي|الي)\s+(?:موجود|متاح|متوفر)\S*"),
    re.compile(r"(?:بتبيعوا|بتبيعو|بتبيع|بتقدموا|بتقدمو)\s+ايه"),
    re.compile(r"^(?:ال)?(?:منيو|كتالوج|menu|catalog|catalogue)$"),
    re.compile(r"^(?:ال)?(?:منتجات|حاجات|اصناف|اشيا|products|items)(?: كلها| بتاعتكم| عندكم)?$"),
    re.compile(r"(?:كل (?:ال)?منتجات|المنتجات كلها|اعرض (?:ال)?منتجات|وريني (?:ال)?منتجات|عايز\S* اشوف (?:ال)?منتجات)"),
    re.compile(r"what (?:is|s|do you have|are you selling)(?: currently| right now)? (?:available|in stock|on offer)"),
    re.compile(r"what (?:do|can) you (?:have|sell|offer)|what products|(?:show|list)(?: me)?(?: all)?(?: your)? "
               r"(?:products|items|catalog|catalogue)|available (?:products|items)|what is available"),
)
_DISCOVERY = (
    re.compile(r"(?:عايز\w*|عاوز\w*) واحده (?:حلوه|مميزه)"),
    re.compile(r"(?:ترشح\S*|رشحلي|ارشح\S*|اقترح\S*|اقتراح\S*|توصي\S*|انصحني|نصيحه)"),
    re.compile(r"(?:عايز\S*|محتاج\S*|نفسي|عاوز\S*)\s*(?:في\s*)?حاجه\s*(?:ل\S+|هديه|تنفع|حلوه|مميزه|مختلفه|البسها|اهدي\S*|$)"),
    re.compile(r"(?:هديه ل\S+|(?:عايز|محتار|عاوز|نفسي)\S* (?:في )?هديه|gift (?:idea|for|suggest)\w*|recommend\w*|suggest\w*)"),
    re.compile(r"something (?:for|nice|special)"),
    re.compile(r"(?:اي|ايه) حاجه (?:حلوه|مميزه)"),
)

_ACK_WORDS = frozenset("تمام ماشي حاضر اوكي اوك اه ايوه ايوا اكيد خلاص كده كدا طيب حلو جميل عظيم ممتاز فاهم فهمت يلا اوي جدا "
                       "يا باشا فندم شكرا ok okay yes yeah yep sure fine alright".split())
_DEFER = re.compile(r"(?:هفكر|هرجعلكم|هرجع|ارجعلكم|هتواصل|هكلمكم|هشوف|بعدين|مش دلوقتي|مش متاكد\w*|وقت تاني|لما اقرر|later|not now|"
                    r"i will think|ill think)")
_DECLINE = re.compile(r"(?:مش (?:محتاج|عايز|عاوز)\S* (?:حاجه|اي حاجه|شي|حاجه تانيه)|مفيش حاجه|لا شكرا|ولا حاجه|مش لازم|"
                      r"no thanks|nothing else|no thank you|nope|(?<!\S)no(?!\S))")
_BYE = re.compile(r"(?:مع السلامه|(?<!\S)باي(?!\S)|في امان الله|الي اللقاء|(?<!\S)bye(?!\S)|goodbye|see you)")
_CONFIRM_ORDER = re.compile(r"(?:اكد\S*|تاكيد|confirm\S*)")
MAX_CLOSING_TOKENS = 6


# --------------------------------------------------------------------------- helpers


def _starts_with(tokens: list[str], phrases: tuple[str, ...]) -> int:
    """Length (in tokens) of the longest phrase the token list starts with, else 0."""
    best = 0
    for phrase in phrases:
        words = phrase.split()
        if tokens[:len(words)] == words:
            best = max(best, len(words))
    return best


def _pure(tokens: list[str], phrases: tuple[str, ...], tail=_TAIL) -> bool:
    """The whole message is one of the phrases plus optional courtesy words (never extra content)."""
    n = _starts_with(tokens, phrases)
    return bool(n) and all(tok in tail for tok in tokens[n:]) and len(tokens) <= 6


def _latin_tokens(text: str) -> list[str]:
    return _LATIN_WORDS.findall(text.lower())


def _latin_greeting(word: str) -> bool:
    return re.sub(r"([ioy])\1+", r"\1", word) in _LATIN_GREETINGS


def split_greeting(text: str) -> tuple[str, str]:
    """Return an optional leading greeting and the remaining normalized question."""
    words = fold(text).split()
    length = _starts_with(words, _GREETINGS)
    if not length and words and _latin_greeting(words[0]):
        length = 1
    if length and length < len(words):
        return " ".join(words[:length]), " ".join(words[length:])
    return "", " ".join(words)


def social_kind(text: str) -> str | None:
    """"GREETING" | "GREETING_SALAM" | "HOW_ARE_YOU" | "PRESENCE" | "FIRST_TIME" | "SMALL_TALK" | None."""
    if is_symbols_only(text):
        return "GREETING" if any(c in _GREETING_EMOJI for c in text) else "SMALL_TALK"
    n = fold(text)
    tokens = n.split()
    if _ARABIC.search(text):
        if not tokens:
            return None
        if _FIRST_TIME.search(n) and len(tokens) <= 6:
            return "FIRST_TIME"
        if _pure(tokens, _PRESENCE):
            return "PRESENCE"
        if _pure(tokens, _HOW_ARE_YOU):
            return "HOW_ARE_YOU"
        if _pure(tokens, _ASK_AWAY):
            return "SMALL_TALK"
        greeting_length = _starts_with(tokens, _GREETINGS)
        if greeting_length and _pure(tokens[greeting_length:], _HOW_ARE_YOU):
            return "GREETING_SALAM_HOW" if tokens[:2] == ["السلام", "عليكم"] else "HOW_ARE_YOU"
        if _pure(tokens, _GREETINGS):
            return "GREETING_SALAM" if "السلام" in tokens or "سلام" in tokens else "GREETING"
        return None
    words = _latin_tokens(text)
    if not words or len(words) > 6:
        return None
    joined = " ".join(words)
    if _LATIN_HOW.match(joined):
        return "HOW_ARE_YOU"
    if _LATIN_PRESENCE.match(joined):
        return "PRESENCE"
    if joined in {"good morning", "good evening", "good afternoon", "good day"}:
        return "GREETING"
    first = words[0]
    salam = first.startswith(("assalam", "asalam", "salam", "salaam", "selam", "slm"))
    if salam and all(_LATIN_SALAM_TAIL.match(w) for w in words[1:]):
        return "GREETING_SALAM"
    if _latin_greeting(first) and all(w in _LATIN_TAIL for w in words[1:]):
        return "GREETING"
    return None


def closing_kind(text: str) -> str | None:
    """"CLOSING" | "CLOSING_DEFER" | "DECLINED" | "CLOSING_BYE" for an acknowledgement/deferral/decline, else None.

    Only a goodbye when nothing is pending; the caller decides (see understanding.py)."""
    if is_symbols_only(text):
        return None if any(c in _GREETING_EMOJI for c in text) else "CLOSING"
    n = fold(text)
    tokens = n.split()
    if not tokens or len(tokens) > MAX_CLOSING_TOKENS:
        return None
    if _BYE.search(n):
        return "CLOSING_BYE"
    if _DEFER.search(n):
        return "CLOSING_DEFER"
    if _DECLINE.search(n):
        return "DECLINED"
    if all(tok in _ACK_WORDS or tok in _TAIL for tok in tokens) and any(tok in _ACK_WORDS for tok in tokens):
        return "CLOSING"
    return None


def is_confirm_request(text: str) -> bool:
    """"أيوه تمام أكد الطلب" / "confirm the order": a yes plus an explicit confirm verb."""
    return bool(_CONFIRM_ORDER.search(fold(text)))


def is_handoff(text: str) -> bool:
    n = fold(text)
    return any(rx.search(n) for rx in _HANDOFF)


def is_out_of_scope(text: str) -> bool:
    n = fold(text)
    return bool(_FOOTBALL.search(n) or _OFF_TOPIC.search(n) or (_CODE_VERB.search(n) and _CODE_NOUN.search(n)))


def is_catalog_list(text: str) -> bool:
    n = fold(text)
    return any(rx.search(n) for rx in _CATALOG_LIST)


def is_discovery(text: str) -> bool:
    n = fold(text)
    if re.search(r"(?<!\S)(?:مش|ما|مفيش|no|not|dont)(?!\S)", n):
        return False   # "مش محتاجة حاجة" is a decline, not a request for suggestions
    return any(rx.search(n) for rx in _DISCOVERY)


def is_brand_check(text: str) -> bool:
    tokens = [t for t in _latin_tokens(text) + normalize(text).split() if t]
    return bool(tokens) and len(tokens) <= 3 and any(t in PLATFORM_NAMES for t in tokens)


def layer1_intent(text: str) -> Intent | None:
    """The intent of a message Layer 1 fully understands without any context, else None.

    Order matters: a handoff request or an out-of-scope question wins over everything that could look like a purchase."""
    if not (text or "").strip():
        return None
    if is_handoff(text):
        return Intent.HUMAN_HANDOFF
    if is_out_of_scope(text):
        return Intent.OUT_OF_SCOPE
    normalized = fold(text)
    if not normalized and not is_symbols_only(text):
        return Intent.UNKNOWN
    if _latin_gibberish(normalized) or _META_QUESTION.search(normalized):
        return Intent.UNKNOWN   # unintelligible / "what does X mean": ask, never guess a product
    if re.search(r"(?:^|\s)(?:انت|انتو|انتم) (?:مين|روبوت|بوت|آلي|مساعد)|who are you|are you (?:a )?(?:bot|robot)", normalized):
        return Intent.HELP
    if re.fullmatch(r"(?:عندكم(?: من غير ايه)?|عندكو|عندك|فيه|في|ممكن)", normalized):
        return Intent.UNKNOWN
    if parse_price_filter(text) is not None:
        return Intent.PRICE_FILTER
    if is_catalog_list(text):
        return Intent.CATALOG_LIST
    if is_discovery(text):
        return Intent.DISCOVERY
    if is_brand_check(text):
        return Intent.BRAND_CHECK
    kind = social_kind(text)
    if kind in {"GREETING", "GREETING_SALAM", "GREETING_SALAM_HOW"}:
        return Intent.GREETING
    if kind is not None:
        return Intent.SMALL_TALK
    return None
