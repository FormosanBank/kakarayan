"""Physical read-model layout shared by the publisher that writes it and the API that reads it.

Sentence keys are integers in result order: language, source path, then XML position. Every
W, M, tier, and token row of a sentence has a key in that sentence's own range, so one
sentence is read from neighbouring pages and a language or corpus is one key range.
"""

from __future__ import annotations

from collections.abc import Iterable
from functools import cache

CHILD_BITS = 20
CHILD_MASK = (1 << CHILD_BITS) - 1

LEVELS = ("text", "sentence", "word", "morpheme")

# Tiers an S, W, or M owns. Sentences also record what occurs anywhere inside them.
STANDARD, ORIGINAL, ALTERNATE, OTHER_FORM = 1, 2, 4, 8
ANY_FORM = STANDARD | ORIGINAL | ALTERNATE | OTHER_FORM
TRANSLATION, PHONOLOGY, AUDIO, UNCLEAR, WORDS = 16, 32, 64, 128, 256

# headword_sentences.source: how a headword is attested in a sentence.
TOKEN_SOURCE, TIER_SOURCE, SENTENCE_SOURCE = 1, 2, 4

# Definitions stored per headword, corpus, and language. An entry shows at most twelve.
SENSE_LIMIT = 40

# XML 1.0 cannot contain U+001F, so it marks where each searchable value starts and ends.
# "␟fang" is then a prefix search and "␟fang␟" an exact one over a single substring index.
BOUNDARY = "\x1f"
TRIGRAM = 3


def child_range(key: int) -> tuple[int, int]:
    """Return the first and last child keys of one sentence key."""
    first = key << CHILD_BITS
    return first, first | CHILD_MASK


def bounded_values(values: Iterable[str]) -> str:
    """Join searchable values so a match can never cross from one into the next."""
    return BOUNDARY + BOUNDARY.join(values) + BOUNDARY


@cache
def gram_token(gram: str) -> str:
    """Encode a one- or two-character gram as one ASCII index token."""
    return gram.encode().hex()


def gram_tokens(text: str) -> str:
    """Index the grams too short for the trigram index, mainly Chinese words."""
    grams = {*text, *map("".join, zip(text, text[1:], strict=False))}
    return " ".join(sorted(map(gram_token, grams)))


# Published columns of each relational table: CSV, Parquet, and the read-model views.
TABLE_COLUMNS: dict[str, tuple[str, ...]] = {
    "texts": (
        "id",
        "corpus_id",
        "language_id",
        "language",
        "xml_lang",
        "dialect",
        "xml_id",
        "source_path",
        "source_sha256",
        "citation",
        "bibtex_citation",
        "copyright",
        "source",
        "audio_mode",
        "glottocode",
        "metadata_json",
    ),
    "sentences": (
        "id",
        "parent_id",
        "xml_id",
        "position",
        "audio_url",
        "source",
        "token_count",
        "metadata_json",
    ),
    "words": ("id", "parent_id", "xml_id", "position", "class", "sclass", "metadata_json"),
    "morphemes": ("id", "parent_id", "xml_id", "position", "class", "sclass", "metadata_json"),
    "forms": (
        "id",
        "owner_type",
        "owner_id",
        "position",
        "text",
        "unclear",
        "kind",
        "notes",
        "normalized",
        "attributes_json",
        "inline_markup_json",
    ),
    "phonology": (
        "id",
        "owner_type",
        "owner_id",
        "position",
        "text",
        "unclear",
        "kind",
        "attributes_json",
        "inline_markup_json",
    ),
    "translations": (
        "id",
        "owner_type",
        "owner_id",
        "position",
        "text",
        "unclear",
        "xml_lang",
        "kind",
        "version",
        "notes",
        "normalized",
        "attributes_json",
        "inline_markup_json",
    ),
    "audio": (
        "id",
        "owner_type",
        "owner_id",
        "position",
        "file",
        "url",
        "playback_urls",
        "start",
        "end",
        "start_raw",
        "end_raw",
        "source",
        "duration",
        "availability_status",
        "attributes_json",
    ),
    "tokens": (
        "id",
        "sentence_id",
        "word_id",
        "position",
        "surface",
        "normalized",
    ),
}

INTEGER_COLUMNS = {"position", "token_count", "unclear"}
REAL_COLUMNS = {"start", "end", "duration"}
