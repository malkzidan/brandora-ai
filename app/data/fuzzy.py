"""Domain-agnostic fuzzy product matching over whatever catalog the Backend returned for this business.

No product names, categories or synonyms are hard-coded. Matching works on the catalog's own text (product name,
description, category/attribute values, option names and variant option values) with:

* Arabic letter folding (أ/إ/آ -> ا, ى -> ي, ة -> ه, tashkeel, repeated letters) and the "ال" article,
* edit distance (1-2 typos / missing letters: "مكرمية بوه", "شنطو"),
* prefix matches (partial names),
* a cross-script phonetic skeleton so Franco / English transliterations ("makrameh", "sham3et", "cotton") meet their
  Arabic spelling (consonant skeleton compare; singular/plural pairs such as شمعة / شموع share one skeleton).

Semantic translation ("candle" -> شمعة) is not guessable from letters; that is the job of the optional LLM
:mod:`query_expansion` step, whose output is fed back through the same scoring.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Iterable, Sequence

from ..nlu import norm_token
from ..schemas.backend import Product

_ARABIC = re.compile(r"[\u0600-\u06FF]")
_AR_CODE = {"ب": "B", "ت": "T", "ط": "T", "ث": "S", "ج": "J", "ح": "H", "خ": "X", "د": "D", "ض": "D", "ذ": "D", "ر": "R",
            "ز": "Z", "ظ": "Z", "س": "S", "ص": "S", "ش": "C", "غ": "G", "ع": "A", "ف": "F", "ق": "K", "ك": "K", "ل": "L",
            "م": "M", "ن": "N"}
_LATIN_DIGRAPH = {"sh": {"C"}, "kh": {"X"}, "gh": {"G"}, "th": {"S", "T", "D"}, "ch": {"C", "K"}, "ph": {"F"}}
_LATIN = {"b": {"B"}, "c": {"K", "S"}, "d": {"D"}, "f": {"F"}, "g": {"J", "G", "K"}, "j": {"J"}, "k": {"K"}, "l": {"L"},
          "m": {"M"}, "n": {"N"}, "p": {"B"}, "q": {"K"}, "r": {"R"}, "s": {"S"}, "t": {"T"}, "v": {"F"}, "x": {"K"}, "z": {"Z"},
          "3": {"A"}, "7": {"H"}, "5": {"X"}, "9": {"S", "K"}, "8": {"G"}, "6": {"T"}}
# words that only ask "do you have it?"; a typo of one ("موجد") must never become a product term
_NOISE = ("موجود", "متاح", "متوفر", "عندكم", "عندك", "عندكو", "هل", "فيه", "بتبيعوا", "ممكن", "لو", "سمحت", "3andkom", "3andak",
          "mawgood", "available", "have")
PREFIXES = ("وال", "بال", "كال", "فال", "لل", "ال")


def fold(token: str) -> str:
    return norm_token(token)


def strip_article(token: str) -> str:
    for prefix in PREFIXES:
        if token.startswith(prefix) and len(token) - len(prefix) >= 3:
            return token[len(prefix):]
    return token


def _edit_distance(a: str, b: str, limit: int) -> int:
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


@lru_cache(maxsize=4096)
def arabic_skeleton(token: str) -> tuple[str, ...]:
    return tuple(_AR_CODE[c] for c in token if c in _AR_CODE)


@lru_cache(maxsize=4096)
def latin_pattern(token: str) -> tuple[frozenset, ...]:
    out, i = [], 0
    while i < len(token):
        pair = token[i:i + 2]
        if pair in _LATIN_DIGRAPH:
            out.append(frozenset(_LATIN_DIGRAPH[pair]))
            i += 2
            continue
        codes = _LATIN.get(token[i])
        if codes:
            out.append(frozenset(codes))
        i += 1   # vowels, h, w, y, apostrophes carry no consonant information
    return tuple(out)


def phonetic_score(latin: str, arabic: str) -> float:
    """Cross-script similarity of a Latin/Franco token and an Arabic token (0 when not comparable)."""
    pattern, skeleton = latin_pattern(latin), arabic_skeleton(arabic)
    if not pattern or not skeleton:
        return 0.0
    if len(pattern) == len(skeleton) and all(code in options for options, code in zip(pattern, skeleton)):
        return 0.85 if len(skeleton) >= 2 else 0.6
    if min(len(pattern), len(skeleton)) >= 3 and abs(len(pattern) - len(skeleton)) <= 1:
        longer, shorter = (pattern, skeleton) if len(pattern) >= len(skeleton) else (skeleton, pattern)
        for skip in range(len(longer)):   # one inserted / dropped consonant
            trial = longer[:skip] + longer[skip + 1:]
            if len(trial) == len(shorter) and all(
                    (b in a if isinstance(a, frozenset) else (a in b if isinstance(b, frozenset) else a == b))
                    for a, b in zip(trial, shorter)):
                return 0.7
    return 0.0


def token_score(query: str, doc: str) -> float:
    """Similarity in [0, 1] of two folded tokens."""
    if not query or not doc:
        return 0.0
    q, d = strip_article(query), strip_article(doc)
    if q == d or query == doc:
        return 1.0
    q_ar, d_ar = bool(_ARABIC.search(q)), bool(_ARABIC.search(d))
    if q_ar != d_ar:
        latin, arabic = (d, q) if q_ar else (q, d)
        return phonetic_score(latin, arabic)
    short, long_ = (q, d) if len(q) <= len(d) else (d, q)
    if len(short) >= 3 and long_.startswith(short):
        return 0.92 if len(short) >= 4 else 0.75
    limit = 2 if min(len(q), len(d)) >= 8 else 1 if min(len(q), len(d)) >= 4 else 0
    if limit and _edit_distance(q, d, limit) <= limit:
        return 0.85 if limit == 1 else 0.78
    if q_ar and d_ar and min(len(arabic_skeleton(q)), len(arabic_skeleton(d))) >= 3 and arabic_skeleton(q) == arabic_skeleton(d):
        return 0.8   # شموع / شمعة, كروشيه / كروشية-style plural and spelling variants
    return 0.0


def is_noise(term: str) -> bool:
    folded = fold(term)
    return any(token_score(folded, fold(word)) >= 0.85 for word in _NOISE if len(folded) >= 3)


def _words(text: str) -> list[str]:
    return [fold(w) for w in re.findall(r"[\w#]+", text or "") if len(w) >= 2]


@dataclass(frozen=True)
class IndexedProduct:
    product: Product
    weighted: tuple[tuple[str, float], ...]   # (folded token, weight)


def index_product(product: Product) -> IndexedProduct:
    """Every searchable word of a product with a weight: name 1.0, option values 0.9, category 0.7, description 0.6."""
    weighted: dict[str, float] = {}

    def add(text: str, weight: float) -> None:
        for word in _words(text):
            weighted[word] = max(weighted.get(word, 0.0), weight)

    add(product.name, 1.0)
    for key, values in product.options.items():
        add(key, 0.6)
        for value in values:
            add(value, 0.9)
    for variant in product.variants:
        for key, value in variant.optionValues.items():
            add(key, 0.6)
            add(value, 0.9)
    for key, value in (product.attributes or {}).items():
        if isinstance(value, str):
            add(value, 0.7)
        elif isinstance(value, list):
            for item in value:
                if isinstance(item, str):
                    add(item, 0.7)
    add(product.description or "", 0.6)
    return IndexedProduct(product, tuple(weighted.items()))


def score_terms(terms: Sequence[str], indexed: IndexedProduct) -> float:
    """Mean over the query terms of the best weighted token match in the product (0..1)."""
    if not terms:
        return 0.0
    total = 0.0
    for term in terms:
        folded = fold(term)
        best = max((token_score(folded, token) * weight for token, weight in indexed.weighted), default=0.0)
        total += best
    return total / len(terms)


MIN_SCORE = 0.5
STRONG_SCORE = 0.9


def rank_products(term_sets: Iterable[Sequence[str]], products: Sequence[Product]) -> list[tuple[float, Product]]:
    """Best score per product over several alternative term sets (original terms, LLM translation, ...)."""
    sets = [[t for t in terms if t and not is_noise(t)] for terms in term_sets]
    sets = [s for s in sets if s]
    if not sets:
        return []
    ranked = []
    for product in products:
        indexed = index_product(product)
        score = max(score_terms(s, indexed) for s in sets)
        if score >= MIN_SCORE:
            ranked.append((score, product))
    ranked.sort(key=lambda item: -item[0])
    return ranked


def best_matches(ranked: list[tuple[float, Product]]) -> list[Product]:
    """The top-scoring products (near ties kept so ambiguity is asked about, never guessed)."""
    if not ranked:
        return []
    top = ranked[0][0]
    return [p for score, p in ranked if score >= top - 0.001]
