"""Canonical text normalization and matching for published corpus queries."""

from __future__ import annotations

import unicodedata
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


def normalize_surface(value: str | None) -> str:
    """Normalize one orthographic form without discarding phonemic marks."""
    if not value:
        return ""
    return unicodedata.normalize("NFC", value).strip(_EDGE_PUNCTUATION).casefold()


def spelling(value: str) -> str:
    """Return a word as written, without the sentence punctuation next to it."""
    return value.strip(_SENTENCE_PUNCTUATION) or value


def normalize_text(value: str | None) -> str:
    """Normalize a translation or multi-word query without outer punctuation."""
    if not value:
        return ""
    collapsed = " ".join(unicodedata.normalize("NFC", value).split())
    return collapsed.strip(_EDGE_PUNCTUATION).casefold()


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


def matches(value: str, query: str, mode: MatchMode, *, surface: bool = False) -> bool:
    """Apply the public exact, prefix, or contains contract to one value."""
    normalize = normalize_surface if surface else normalize_text
    candidate = normalize(value)
    needle = normalize(query)
    if not needle:
        return False
    if mode == "exact":
        return candidate == needle
    if mode == "prefix":
        return candidate.startswith(needle)
    return needle in candidate
