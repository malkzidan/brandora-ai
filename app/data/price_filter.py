"""Parse "cheapest", "most expensive", "under 300", "above 500" out of a customer message.

Pure text analysis: no catalog, no store-specific words. The planner applies the result to the *effective variant prices*
the Backend returned, so the numbers in a reply always come from the catalog and never from this module.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from ..nlu import CURRENCY_WORDS, PRICE_FILLER, PRICE_NUMBER_WORDS, normalize
from .search import search_terms

Mode = Literal["cheapest", "most_expensive", "under", "above", "range"]

_CHEAPEST = re.compile(r"(?<!\S)(?:ال)?(?:ارخص\S{0,3}|اوفر|اقل سعر|اقل تمن|cheapest|lowest price|least expensive|cheapest one)(?!\S)")
_PRICIEST = re.compile(r"(?<!\S)(?:ال)?(?:اغلي\S{0,3}|اغلاها|اعلي سعر|اعلي تمن|اكتر سعر|most expensive|priciest|highest price|"
                       r"expensive one)(?!\S)")
# numeric markers; the first group is a ceiling ("under"), the second a floor ("above")
_UNDER_MARKERS = (("تحت",), ("اقل", "من"), ("ارخص", "من"), ("في", "حدود"), ("ميزانيتي",), ("under",), ("below",),
                  ("less", "than"), ("cheaper", "than"), ("max",), ("maximum",), ("up", "to"), ("لحد",), ("budget",),
                  ("within",), ("مايزيدش", "عن"), ("ميزيدش", "عن"))
_ABOVE_MARKERS = (("اكتر", "من"), ("اعلي", "من"), ("اغلي", "من"), ("فوق",), ("above",), ("over",), ("more", "than"),
                  ("higher", "than"), ("starting", "from"), ("اكتر", "من"), ("زياده", "عن"))
# words that only say "across the whole catalog"; they are scope, never a product name
_SCOPE = frozenset("""حاجه حاجات منتج منتجات المنتجات الحاجات اصناف الاصناف عندكم عندك عندكو موجود موجوده متاح متاحه
هديه هدايا بسيطه بسيط ترشحيلي ترشحلي رشحلي بين
اللي الي سعرها سعره سعر اسعار بكام ايه اي ايش هي هو كله كل product products item items anything everything thing things
you your have has do does what which is are the a an any your ones one""".split())
# comparison phrasing about options of one product ("انهي ارخص") is not a catalog-wide price filter
_COMPARISON = frozenset("انهي ايهما which between both الاتنين compare قارن".split())


@dataclass(frozen=True)
class PriceFilter:
    mode: Mode
    amount: Decimal | None = None
    terms: tuple[str, ...] = ()      # product words that narrow the filter ("شنطة"), empty = whole catalog
    max_amount: Decimal | None = None  # upper bound for mode="range"


def _number(token: str) -> int | None:
    if token.isdigit() and len(token) <= 7:
        return int(token)
    return PRICE_NUMBER_WORDS.get(token)


def _find_amount(tokens: list[str], markers) -> tuple[int, set[int]] | None:
    for i in range(len(tokens)):
        for words in markers:
            if tuple(tokens[i:i + len(words)]) != words:
                continue
            j = i + len(words)
            while j < len(tokens) and tokens[j] in PRICE_FILLER:
                j += 1
            value = _number(tokens[j]) if j < len(tokens) else None
            if value is None:
                continue
            used = set(range(i, j + 1))
            if j + 1 < len(tokens) and tokens[j + 1] in CURRENCY_WORDS:
                used.add(j + 1)
            return value, used
    return None


_RANGE_START = {"من", "بين", "between", "from"}
_RANGE_JOIN = {"لحد", "ل", "الي", "إلى", "and", "to", "until", "حتي", "-", "–"}


def _find_range(tokens: list[str]) -> tuple[int, int, set[int]] | None:
    """Return (lower, upper, used_token_indexes) for "من 200 لحد 500" / "between 200 and 500"."""
    for i, token in enumerate(tokens):
        if token not in _RANGE_START:
            continue
        j = i + 1
        while j < len(tokens) and (tokens[j] in PRICE_FILLER or tokens[j] in CURRENCY_WORDS):
            j += 1
        low = _number(tokens[j]) if j < len(tokens) else None
        if low is None:
            continue
        used = set(range(i, j + 1))
        if j + 1 < len(tokens) and tokens[j + 1] in CURRENCY_WORDS:
            used.add(j + 1)
            j += 1
        k = j + 1
        while k < len(tokens) and (tokens[k] in PRICE_FILLER or tokens[k] in CURRENCY_WORDS):
            k += 1
        if k >= len(tokens) or tokens[k] not in _RANGE_JOIN:
            continue
        used.add(k)
        m = k + 1
        while m < len(tokens) and (tokens[m] in PRICE_FILLER or tokens[m] in CURRENCY_WORDS):
            m += 1
        high = _number(tokens[m]) if m < len(tokens) else None
        if high is None:
            continue
        used.update(range(k, m + 1))
        if m + 1 < len(tokens) and tokens[m + 1] in CURRENCY_WORDS:
            used.add(m + 1)
        return min(low, high), max(low, high), used
    return None


def parse_price_filter(text: str) -> PriceFilter | None:
    """Return the filter the customer asked for, or None when the message is not a price-filter request."""
    norm = normalize(text)
    tokens = norm.split()
    if not tokens:
        return None
    used: set[int] = set()
    mode: Mode | None = None
    amount: Decimal | None = None
    max_amount: Decimal | None = None
    found_range = _find_range(tokens)
    if found_range:
        low, high, used = found_range
        mode, amount, max_amount = "range", Decimal(low), Decimal(high)
    else:
        found = _find_amount(tokens, _UNDER_MARKERS)
        if found:
            mode, amount, used = "under", Decimal(found[0]), found[1]
        else:
            found = _find_amount(tokens, _ABOVE_MARKERS)
            if found:
                mode, amount, used = "above", Decimal(found[0]), found[1]
    if mode is None:
        if _COMPARISON & set(tokens):
            return None
        if _CHEAPEST.search(norm):
            mode = "cheapest"
        elif _PRICIEST.search(norm):
            mode = "most_expensive"
        else:
            return None
    leftover = " ".join(tok for i, tok in enumerate(tokens)
                        if i not in used and tok not in _SCOPE and not tok.isdigit()
                        and tok not in _RANGE_START and tok not in _RANGE_JOIN)
    terms = tuple(w for w in search_terms(leftover)
                  if not _CHEAPEST.search(w) and not _PRICIEST.search(w) and w not in _SCOPE and not w.isdigit())
    generic_scope = any(tok in _SCOPE for tok in tokens)
    if mode in {"cheapest", "most_expensive"} and not (generic_scope or terms):
        return None   # "أنهي أرخص؟" about one product's options is a comparison, not a catalog filter
    return PriceFilter(mode, amount, terms, max_amount)
