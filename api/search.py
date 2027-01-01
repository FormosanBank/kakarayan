"""Canonical text normalization and matching for published corpus queries."""

from __future__ import annotations

import json
import unicodedata
from pathlib import Path
from typing import Literal

MatchMode = Literal["exact", "prefix", "contains"]

_EDGE_PUNCTUATION = "".join(
    [
        " \t\n\r",
        '!"#$%&()*+,-./:;<=>?@[\\]^_`{|}~',
        "…—–“”‘’„‚«»「」『』，。！？、；：（）〈〉《》【】",
    ]
)
# Marks around a word in running text. Affix, clitic, and reconstruction marks such as
# "-an", "=ku", "<um>", and "*" are part of how a linguist writes the form.
_SENTENCE_PUNCTUATION = ' \t\n\r.,;:!?^"()[]…“”„«»「」『』，。！？、；：（）〈〉《》【】'
_WINDOW_CHARS = 2048
# Other ways to write the same character: the curly apostrophes that phones type, and Chinese
# forms such as 臺 and 台. The site reads the same file to highlight matches.
_VARIANTS = [
    (variant, character)
    for character, variants in json.loads(
        Path(__file__).with_name("character_variants.json").read_bytes()
    ).items()
    for variant in variants
]


def _unify(value: str) -> str:
    """Write every variant one way. On long texts this is far faster than str.translate."""
    if not value.isascii():
        for variant, character in _VARIANTS:
            value = value.replace(variant, character)
    return value


def normalize_surface(value: str | None) -> str:
    """Normalize one orthographic form without discarding phonemic marks."""
    if not value:
        return ""
    return _unify(unicodedata.normalize("NFC", value).strip(_EDGE_PUNCTUATION)).casefold()


def normalize_surface_query(value: str) -> str:
    """Normalize a typed form, where a curly mark at either end is a letter and not a quote."""
    return normalize_surface(_unify(value))


def spelling(value: str) -> str:
    """Return a word as written, without the sentence punctuation next to it."""
    return value.strip(_SENTENCE_PUNCTUATION) or value


def normalize_text(value: str | None) -> str:
    """Normalize a translation or multi-word query without outer punctuation."""
    if not value:
        return ""
    collapsed = " ".join(unicodedata.normalize("NFC", value).split())
    return _unify(collapsed.strip(_EDGE_PUNCTUATION)).casefold()


def _match_offset(text: str, needle: str) -> int:
    """Return the source offset of a normalized match, or -1.

    Some records are whole articles, so overlapping windows are normalized one at a time.
    """
    overlap = 2 * len(needle) + 64
    for start in range(0, len(text), _WINDOW_CHARS):
        window = text[start : start + _WINDOW_CHARS + overlap]
        match_at = normalize_text(window).find(needle)
        if match_at < 0:
            continue
        # Prefix lengths locate source offsets even when casefold/NFC expands or
        # contracts characters. Context covers a partially composed boundary.
        low, high = 0, len(window)
        while low < high:
            middle = (low + high) // 2
            if len(normalize_text(window[:middle])) < match_at:
                low = middle + 1
            else:
                high = middle
        return start + low
    return -1


def match_snippet(text: str, query: str, maximum: int) -> tuple[str, bool]:
    """Keep a bounded source-spelling window around a normalized match."""
    if len(text) <= maximum:
        return text, False
    needle = normalize_text(query)
    found = _match_offset(text, needle) if needle else -1
    if found < 0:
        return text[: maximum - 1] + "…", True
    context = max(2, min(40, (maximum - len(needle)) // 2))
    start = max(0, found - context)
    end = min(len(text), start + maximum - 2)
    return ("…" if start else "") + text[start:end] + ("…" if end < len(text) else ""), True


def tokenize(value: str | None) -> list[str]:
    """Return whitespace chunks containing at least one letter or number."""
    if not value:
        return []
    return [chunk for chunk in value.split() if any(character.isalnum() for character in chunk)]
