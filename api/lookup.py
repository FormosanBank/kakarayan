"""Scopes, substring matching, and bounded sentence summaries shared by every lookup."""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any, Literal

from api.errors import ApiError
from api.layout import (
    AUDIO,
    BOUNDARY,
    CHILD_BITS,
    CHILD_MASK,
    LEVELS,
    PHONOLOGY,
    TRANSLATION,
    TRIGRAM,
    UNCLEAR,
    WORDS,
    gram_token,
)
from api.search import MatchMode, match_snippet, normalize_surface_query, normalize_text

SearchDirection = Literal["formosan", "translation"]
TierRequirement = Literal["translation", "audio", "phonology", "interlinear", "unclear"]
SUMMARY_FORM_MAX_CHARS = 480
SUMMARY_TRANSLATION_MAX_CHARS = 320
SUMMARY_TRANSLATION_LIMIT = 3
SUMMARY_MATCH_LIMIT = 3
CITATION_MAX_CHARS = 800

_REQUIRED_EVIDENCE: dict[TierRequirement, int] = {
    "translation": TRANSLATION,
    "audio": AUDIO,
    "phonology": PHONOLOGY,
    "interlinear": WORDS,
    "unclear": UNCLEAR,
}


@dataclass(frozen=True)
class SearchScope:
    """The records a search or dataset selects, before fields, limits, and cursors."""

    language_id: str
    corpus_id: str | None = None
    dialect: str | None = None
    q: str | None = None
    direction: SearchDirection = "formosan"
    translation_language: str | None = None
    match: MatchMode = "exact"
    requirements: tuple[TierRequirement, ...] = ()


@dataclass(frozen=True)
class Selection:
    """The key ranges of one language, narrowed to a corpus or dialect when asked.

    A corpus is one range of sentence keys. Texts of one dialect are not always next to each
    other, so a dialect also needs its scope keys.
    """

    language: int
    first: int
    last: int
    first_headword: int
    last_headword: int
    scopes: tuple[int, ...]
    narrowed: bool
    by_dialect: bool

    def in_scopes(self, column: str) -> str:
        return f"{column} IN ({', '.join(map(str, self.scopes))})"


_NOTHING = Selection(0, 1, 0, 1, 0, (), False, False)


class ScopeCatalog:
    """The small scope tables, read once because a release never changes."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._languages = {
            str(row["language_id"]): row for row in connection.execute("SELECT * FROM languages")
        }
        self._scopes: defaultdict[int, list[sqlite3.Row]] = defaultdict(list)
        self.corpus_ids: dict[int, str] = {}
        for row in connection.execute("SELECT * FROM scopes ORDER BY key"):
            self._scopes[row["language"]].append(row)
            self.corpus_ids[row["key"]] = str(row["corpus_id"])
        self.translation_columns = {
            str(row["xml_lang"]): str(row["name"])
            for row in connection.execute("SELECT * FROM search_languages")
        }

    def select(self, language_id: str, corpus_id: str | None, dialect: str | None) -> Selection:
        language = self._languages.get(language_id)
        scopes = [
            row
            for row in (self._scopes[language["key"]] if language else ())
            if (not corpus_id or row["corpus_id"] == corpus_id)
            and (not dialect or row["dialect"] == dialect)
        ]
        if language is None or not scopes:
            return _NOTHING
        return Selection(
            language=language["key"],
            first=min(row["first_key"] for row in scopes),
            last=max(row["last_key"] for row in scopes),
            first_headword=language["first_headword"],
            last_headword=language["last_headword"],
            scopes=tuple(row["key"] for row in scopes),
            narrowed=bool(corpus_id or dialect),
            by_dialect=bool(dialect),
        )


Position = tuple[int, int]  # a result's group, 0 for complete matches or 1, and its key


@dataclass(frozen=True)
class Match:
    """One normalized query, as the substring to find in boundary-marked values."""

    query: str
    mode: MatchMode
    direction: SearchDirection
    needle: str
    translation_language: str | None

    @classmethod
    def parse(
        cls,
        q: str,
        mode: MatchMode,
        direction: SearchDirection,
        translation_language: str | None,
    ) -> Match:
        query = normalize_surface_query(q) if direction == "formosan" else normalize_text(q)
        if not query:
            raise ApiError(422, "invalid_parameter", "The query is empty after normalization")
        if BOUNDARY in query or "\0" in query:
            raise ApiError(422, "invalid_parameter", "The query contains a control character")
        needle = {
            "exact": f"{BOUNDARY}{query}{BOUNDARY}",
            "prefix": f"{BOUNDARY}{query}",
            "contains": query,
        }[mode]
        language = translation_language if direction == "translation" else None
        return cls(query, mode, direction, needle, language or None)

    @property
    def is_word(self) -> bool:
        """Whether this is one Formosan word, which the headword tables cover."""
        return self.direction == "formosan" and not any(map(str.isspace, self.query))

    def exactly(self) -> Match:
        """Return the match for complete values only."""
        needle = f"{BOUNDARY}{self.query}{BOUNDARY}"
        return replace(self, mode="exact", needle=needle)

    def index(self, name: str, catalog: ScopeCatalog) -> tuple[str, str]:
        """Return the full-text table for this needle and the expression to match in it."""
        if len(self.needle) >= TRIGRAM:
            table, phrase = f"{name}_search", self.needle.replace('"', '""')
        else:
            table, phrase = f"{name}_grams", gram_token(self.needle)
        if self.translation_language is None:
            return table, f'"{phrase}"'
        column = catalog.translation_columns.get(self.translation_language)
        # An empty phrase matches nothing. No record has a translation in this language.
        return table, f'{column} : "{phrase}"' if column else '""'


def holds_needle(value: str) -> str:
    """Return a predicate over one normalized value. Its parameter is the needle."""
    return f"instr(char(31) || {value} || char(31), ?) > 0"


def children(alias: str, sentence: str) -> str:
    """Return the key range that holds one sentence's rows in a child table."""
    return (
        f"{alias}.key BETWEEN {sentence} << {CHILD_BITS} "
        f"AND {sentence} << {CHILD_BITS} | {CHILD_MASK}"
    )


def sentence_matches(
    match: Match, selection: Selection, catalog: ScopeCatalog, *, after: int = 0
) -> tuple[str, tuple[object, ...]]:
    """Return a query for matching sentence keys that SQLite reads in result order."""
    bounds = (max(selection.first, after + 1), selection.last)
    if match.mode == "exact" and match.is_word:
        return (
            "SELECT found.sentence AS key FROM headwords h "
            "CROSS JOIN headword_sentences found ON found.headword = h.key "
            "WHERE h.language = ? AND h.headword = ? AND found.sentence BETWEEN ? AND ?",
            (selection.language, match.query, *bounds),
        )
    table, expression = match.index(match.direction, catalog)
    return (
        f"SELECT rowid AS key FROM {table} WHERE {table} MATCH ? AND rowid BETWEEN ? AND ?",
        (expression, *bounds),
    )


def ranked_sentence_matches(
    match: Match, selection: Selection, catalog: ScopeCatalog, *, after: Position
) -> list[tuple[int, str, tuple[object, ...]]]:
    """Return one query for sentences with the complete word and one for the other matches.

    Only a single Formosan word has the two groups. Other matches keep source order.
    """
    if match.mode == "exact" or not match.is_word:
        return [(0, *sentence_matches(match, selection, catalog, after=after[1]))]
    complete = sentence_matches(match.exactly(), selection, catalog, after=after[1])
    start = after[1] if after[0] else 0
    partial, parameters = sentence_matches(match, selection, catalog, after=start)
    others = (
        f"SELECT c.key FROM ({partial}) c WHERE NOT EXISTS (SELECT 1 FROM headwords h "
        "CROSS JOIN headword_sentences e ON e.headword = h.key AND e.sentence = c.key "
        "WHERE h.language = ? AND h.headword = ?)"
    )
    queries = [(0, *complete), (1, others, (*parameters, selection.language, match.query))]
    return queries[after[0] :]


def sentence_filters(selection: Selection, requirements: Sequence[TierRequirement]) -> list[str]:
    """Return the conditions on sentence_data that a key range cannot express."""
    filters = [selection.in_scopes("s.scope")] if selection.by_dialect else []
    bits = 0
    for requirement in requirements:
        bits |= _REQUIRED_EVIDENCE[requirement]
    if bits:
        filters.append(f"s.evidence & {bits} = {bits}")
    return filters


def _bounded_text(value: str, maximum: int) -> tuple[str, bool]:
    if len(value) <= maximum:
        return value, False
    return f"{value[: maximum - 1]}…", True


def _tier_rows(
    connection: sqlite3.Connection, table: str, keys: str, match: Match | None
) -> dict[int, list[sqlite3.Row]]:
    """Read each sentence's own rows, plus the W and M rows that hold the match."""
    hit, parameters = "0", []
    if match:
        hit, parameters = holds_needle("COALESCE(r.normalized, r.text)"), [match.needle]
        if match.translation_language:
            hit += " AND a.xml_lang = ?"
            parameters.append(match.translation_language)
    rows: defaultdict[int, list[sqlite3.Row]] = defaultdict(list)
    for row in connection.execute(
        f"SELECT k.value AS sentence, r.level, r.position, r.text, a.kind, a.xml_lang, "
        f"a.version, {hit} AS hit "
        f"FROM json_each(?) k CROSS JOIN {table} r ON {children('r', 'k.value')} "
        "CROSS JOIN annotations a ON a.key = r.annotation WHERE r.level = 1 OR hit",
        (*parameters, keys),
    ):
        rows[row["sentence"]].append(row)
    return rows


def _match_evidence(rows: Sequence[sqlite3.Row], match: Match) -> tuple[list[dict[str, str]], bool]:
    hits = [row for row in rows if row["hit"]]
    hits.sort(key=lambda row: (row["level"], row["position"]))
    truncated = len(hits) > SUMMARY_MATCH_LIMIT
    evidence = []
    for row in hits[:SUMMARY_MATCH_LIMIT]:
        text, shortened = match_snippet(row["text"], match.query, SUMMARY_TRANSLATION_MAX_CHARS)
        truncated = truncated or shortened
        evidence.append(
            {
                "tier": LEVELS[row["level"]],
                "field": "form" if match.direction == "formosan" else "translation",
                "text": text,
                "xml_lang": row["xml_lang"],
                "kind": row["kind"],
            }
        )
    return evidence, truncated


def sentence_summaries(
    connection: sqlite3.Connection,
    keys: Sequence[int],
    query: str,
    match: Match | None = None,
) -> list[dict[str, Any]]:
    """Summarize sentences in the given order, with the values that matched when asked."""
    encoded = json.dumps(list(keys))
    searched = match.direction if match else None
    forms = _tier_rows(connection, "form_data", encoded, match if searched == "formosan" else None)
    translations = _tier_rows(
        connection, "translation_data", encoded, match if searched == "translation" else None
    )
    result = []
    for row in connection.execute(
        "SELECT s.key, 'sentence_' || lower(hex(s.hash)) AS id, t.id AS text_id, s.xml_id, "
        "s.key - s.text_key - 1 AS position, s.token_count, t.corpus_id, t.language_id, "
        "t.language, t.dialect, t.source_path, t.citation, s.audio_count "
        "FROM json_each(?) k CROSS JOIN sentence_data s ON s.key = k.value "
        "CROSS JOIN texts t ON t.key = s.text_key",
        (encoded,),
    ):
        summary = dict(row)
        key = summary.pop("key")
        summary["citation"], truncated = _bounded_text(summary["citation"], CITATION_MAX_CHARS)
        own_forms = [item for item in forms[key] if item["level"] == 1]
        for kind in ("standard", "original"):
            text = next((item["text"] for item in own_forms if item["kind"] == kind), "")
            summary[kind], shortened = match_snippet(text, query, SUMMARY_FORM_MAX_CHARS)
            truncated = truncated or shortened
        own_translations = [item for item in translations[key] if item["level"] == 1]
        truncated = truncated or len(own_translations) > SUMMARY_TRANSLATION_LIMIT
        shown = []
        for item in own_translations[:SUMMARY_TRANSLATION_LIMIT]:
            text, shortened = match_snippet(item["text"], query, SUMMARY_TRANSLATION_MAX_CHARS)
            truncated = truncated or shortened
            shown.append(
                {"text": text, **{name: item[name] for name in ("xml_lang", "kind", "version")}}
            )
        evidence: list[dict[str, str]] = []
        if match:
            rows = forms[key] if searched == "formosan" else translations[key]
            evidence, shortened = _match_evidence(rows, match)
            truncated = truncated or shortened
        result.append(
            {
                **summary,
                "translations": shown,
                "translation_count": len(own_translations),
                "match_evidence": evidence,
                "summary_truncated": truncated,
            }
        )
    return result
