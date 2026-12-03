"""Standalone product-search terms, separated from conversational intent text.

Reuse legacy token aliases/Arabic article normalization without changing v1 NLU
or loosening its matcher threshold. Comparison/question language is not a name.
"""
import re

from ..nlu import extract_entities, normalize, color_of, SYN, strip_order_filler


_FILLER = frozenset(normalize("""
products product show catalog catalogue قصدي اقصد المقصود قارن مقارنه انا محتار محتاره بين
انهي ايهما واحد ارخص اغلي اوفر افضل احسن بس مش عارف عارفه السعر فرق الفرق
compare comparison cheaper cheapest expensive less more difference versus vs better prefer
torn between about actually please tell goes both الاتنين طب رايي غيرت بدل
quantity كميه pale
ana me7tar ben wel anhi a7san arkhas ar5as far2 se3r
3andkom 3ayez 3ayza bekam bkam etneen meno
""").split())
_LEXICAL = {  # Query aliases help find catalog evidence without establishing product facts.
    "cotton": "قطن",
    "اساور": "اسوره",
    "اسواره": "اسوره",
    "اسورات": "اسوره",
    "bracelet": "اسوره",
    "bracelets": "اسوره",
    "bead": "خرز",
    "beads": "خرز",
    "colorful": "ملون",
    "colourful": "ملون",
    "شموع": "شمعه",
    "candle": "شمعه",
    "candles": "شمعه",
    "معلقات": "معلقه",
    "مكرمه": "مكرميه",
    "كروشي": "كروشيه",
    "كروشى": "كروشيه",
}
_FRANCO = {"eswed":"Black", "aswed":"Black", "abyad":"White", "azra2":"Blue"}
_TRANSLITERATED_TERMS = {"sayfy": "صيفي", "sayfi": "صيفي", "seify": "صيفي",
                         "mo3alaa": "معلقه", "mo3alla": "معلقه", "mo3alaqa": "معلقه"}


def search_terms(text):
    terms = []
    text = re.sub(r"^(?:حلو|تمام|ماشي) (?=(?:عايز\w*|عاوز\w*|هاخد|هاتي|هاتلي)\b)", "", normalize(text))
    text = re.sub(r"\b(?:el|al) (\w+)", lambda match:
                  match[1] if match[1] in _TRANSLITERATED_TERMS else match[0], text)
    for token in extract_entities(strip_order_filler(text)).product_tokens:
        word, key = normalize(token.orig), token.key
        # Also compare the bare form without the leading conjunction/article so lexical aliases can match it.
        original = token.orig
        original_unjoined = original[1:] if original.startswith("و") else original
        unjoined = word[1:] if word.startswith("و") else word
        bare = unjoined[2:] if original_unjoined.startswith("ال") else unjoined
        if word in _FILLER or key in _FILLER or unjoined in _FILLER or bare in _FILLER or re.fullmatch(r"زود(?:ي|لي|يلنا)?", word):
            continue
        if word != bare and not (
            extract_entities(bare).product_tokens
            or _LEXICAL.get(bare) or _LEXICAL.get(unjoined) or _TRANSLITERATED_TERMS.get(bare)
        ):
            continue
        if color_of(normalize(_FRANCO.get(bare, bare))) is not None:
            continue
        key = (_TRANSLITERATED_TERMS.get(bare) or _LEXICAL.get(bare) or _LEXICAL.get(unjoined)
               or _LEXICAL.get(key) or (bare if word != bare else key) or key)
        if key not in terms:
            terms.append(key)
    return tuple(terms)


def canonical_search(text):
    return " ".join(search_terms(text))[:160]


def named_comparison(text: str) -> tuple[str, ...]:
    """Extract two named subjects from an explicit comparison question."""
    question = normalize(text)
    english = re.fullmatch(r"(?:compare|(?:what is |whats )?the difference between) (.+?) (?:and|versus|vs) (.+)", question)
    arabic = re.fullmatch(r"(?:(?:ايه|ما) )?(?:الفرق|فرق|المقارنه) بين (.+)", question)
    if english:
        pairs = [english.groups()]
    elif arabic:
        subjects = arabic[1]
        pairs = [(subjects[:separator.start()], subjects[separator.end():].lstrip())
                 for separator in _comparison_separators(subjects)]
    else:
        # "مش عارفة أختار بين الشمعة والاسورة" / "can't decide between the candle and the bracelet".
        cue = re.search(r"(?:مش عارف\w*|مش قادر\w*|محتار\w*|مش متأكد\w*|اختار|أختار|اختيار|افضل|أفضل|احسن|أحسن|"
                        r"choose|pick|decide|undecided|torn)", question)
        between = re.search(r"\bbetween\s+(.+)|(?:^|\s)بين\s+(.+)", question)
        if not cue or not between:
            return ()
        subjects = (between[1] or between[2]).strip()
        pairs = [(subjects[:separator.start()], subjects[separator.end():].lstrip())
                 for separator in _comparison_separators(subjects)]
    valid = [pair for pair in pairs if all(search_terms(subject) for subject in pair)]
    return valid[0] if len(valid) == 1 else ()


def _comparison_separators(subjects: str):
    # Arabic attaches the conjunction: "الشمعة والاسورة" has no space before "و".
    return list(re.finditer(r"\s+ولا\s+|\s+و\s+|\s+and\s+|\s+vs\.?\s+|\s+or\s+|(?<=\s)و(?=\S)", subjects))


def product_anchors(text):
    return frozenset(search_terms(text)) & frozenset(SYN.values())


def mentioned_colors(text):
    colors = []
    for word in normalize(text).split():
        word = word[1:] if word.startswith("و") else word
        color = color_of(normalize(_FRANCO.get(word,word)))
        if color is not None and color not in colors:
            colors.append(color)
    return tuple(colors)


def is_price_comparison(text):
    words = {w[2:] if w.startswith("ال") else w for w in normalize(text).split()}
    return bool(words & {"ارخص","اغلي","اوفر","cheaper","cheapest","expensive","difference","arkhas","ar5as","far2"}
                or "فرق السعر" in normalize(text))


def selection_text(text):
    """Remove only an explicitly superseded known option, never a product noun.

    Works on either side of a correction: White instead of Black, or instead
    of Black I want a cap. The original message still goes to understanding.
    """
    value=normalize(text)
    cue=r"(?:بدلا من|بدل|instead of|rather than)"
    def old_size(match):
        return " " if extract_entities(match.group()).size else match.group()
    value=re.sub(r"(?<!\w)"+cue+r"\s+(?:مقاس|size)\s+\S+",old_size,value)
    def old_color(match):
        return " " if color_of(normalize(match.group(1))) is not None else match.group()
    return re.sub(r"(?<!\w)"+cue+r"\s+(?:(?:اللون|لون|color|colour)\s+)?(\S+)",old_color,value)
