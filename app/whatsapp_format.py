"""Make any outgoing reply WhatsApp-safe.

WhatsApp is not Markdown. It renders *bold*, _italic_, ~strike~ and ```mono``` and nothing else, and it needs real
line breaks. This module is the single place that fixes the two things that were reaching customers:

* literal backslash sequences (``\\n``, ``\\n\\n``, even double-escaped ``\\\\n``) printed as text, and
* web Markdown (``**bold**``, ``__bold__``, ``# Title``, ``- item``, ``[x](url)``).

It is idempotent: running it on an already clean reply returns the same text.
"""
from __future__ import annotations

import re

_LITERAL_CRLF = re.compile(r"(?:\\+r)?\\+n")          # \n  \\n  \r\n  (any number of backslashes)
_LITERAL_TAB = re.compile(r"\\+t")
_FENCE = re.compile(r"```[a-zA-Z]*\n?(.*?)```", re.S)
_BOLD_STARS = re.compile(r"\*{2,3}(?=\S)(.+?)(?<=\S)\*{2,3}")
_BOLD_UNDERSCORES = re.compile(r"(?<![\w_])__(?=\S)(.+?)(?<=\S)__(?![\w_])")
_STRIKE = re.compile(r"~~(?=\S)(.+?)(?<=\S)~~")
_HEADER = re.compile(r"^[ \t]*#{1,6}[ \t]+(.+?)[ \t]*#*[ \t]*$", re.M)
_BULLET = re.compile(r"^[ \t]*[*+\-•·][ \t]+", re.M)
_LINK = re.compile(r"\[([^\]\n]+)\]\((https?://[^)\s]+)\)")
_INLINE_CODE = re.compile(r"(?<!`)`([^`\n]+)`(?!`)")
_TRAILING_SPACE = re.compile(r"[ \t]+$", re.M)
_MANY_BLANKS = re.compile(r"\n{3,}")


def fix_line_breaks(text: str) -> str:
    """Only turn literal ``\\n`` / ``\\r\\n`` / ``\\t`` into real whitespace. Markdown is left for the grounding guard."""
    if not isinstance(text, str) or not text:
        return text
    out = _LITERAL_CRLF.sub("\n", text)
    out = _LITERAL_TAB.sub(" ", out)
    return out.replace("\r\n", "\n").replace("\r", "\n")


def to_whatsapp(text: str) -> str:
    if not isinstance(text, str) or not text:
        return text
    # 1) real line breaks
    out = fix_line_breaks(text)
    # 2) Markdown -> WhatsApp
    out = _FENCE.sub(lambda m: m.group(1).strip("\n"), out)
    out = _LINK.sub(lambda m: f"{m.group(1)} ({m.group(2)})", out)
    out = _BOLD_STARS.sub(r"*\1*", out)
    out = _BOLD_UNDERSCORES.sub(r"*\1*", out)
    out = _STRIKE.sub(r"~\1~", out)
    out = _HEADER.sub(r"*\1*", out)
    out = _BULLET.sub("• ", out)      # after bold, so "*text*" at line start is never mistaken for a bullet
    out = _INLINE_CODE.sub(r"\1", out)
    # 3) tidy
    out = _TRAILING_SPACE.sub("", out)
    out = _MANY_BLANKS.sub("\n\n", out)
    return out.strip()
