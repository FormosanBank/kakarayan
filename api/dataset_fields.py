"""Field and row-level semantics for bounded XML datasets."""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

from api.errors import ApiError
from api.layout import (
    ALTERNATE,
    ANY_FORM,
    AUDIO,
    CHILD_BITS,
    CHILD_MASK,
    ORIGINAL,
    PHONOLOGY,
    STANDARD,
    TRANSLATION,
    UNCLEAR,
    child_range,
)
from api.lookup import (
    Match,
    ScopeCatalog,
    SearchScope,
    children,
    holds_needle,
    sentence_filters,
    sentence_matches,
)

RecordLevel = Literal["sentence", "word", "morpheme"]
RECORD_LEVELS: tuple[RecordLevel, ...] = ("sentence", "word", "morpheme")
DATASET_TRANSLATION_COLUMN_LIMIT = 256


def translation_column_name(xml_lang: str, occurrence: int) -> str:
    return f"translation_{xml_lang}_{occurrence}"


DatasetField = Literal[
    "id",
    "xml_id",
    "parent_id",
    "text_id",
    "sentence_id",
    "word_id",
    "position",
    "form",
    "standard",
    "original",
    "alternate_forms",
    "translations",
    "tokens",
    "token_count",
    "phonology",
    "class",
    "sclass",
    "source",
    "unclear",
    "language_id",
    "corpus_id",
    "dialect",
    "source_path",
    "audio",
]

DATASET_FIELDS_BY_LEVEL: dict[RecordLevel, tuple[DatasetField, ...]] = {
    "sentence": (
        "id",
        "xml_id",
        "text_id",
        "position",
        "form",
        "standard",
        "original",
        "alternate_forms",
        "translations",
        "tokens",
        "token_count",
        "phonology",
        "source",
        "unclear",
        "language_id",
        "corpus_id",
        "dialect",
        "source_path",
        "audio",
    ),
    "word": (
        "id",
        "xml_id",
        "parent_id",
        "sentence_id",
        "text_id",
        "position",
        "form",
        "standard",
        "original",
        "alternate_forms",
        "translations",
        "phonology",
        "class",
        "sclass",
        "unclear",
        "language_id",
        "corpus_id",
        "dialect",
        "source_path",
        "audio",
    ),
    "morpheme": (
        "id",
        "xml_id",
        "parent_id",
        "word_id",
        "sentence_id",
        "text_id",
        "position",
        "form",
        "standard",
        "original",
        "alternate_forms",
        "translations",
        "phonology",
        "class",
        "sclass",
        "unclear",
        "language_id",
        "corpus_id",
        "dialect",
        "source_path",
        "audio",
    ),
}


@dataclass(frozen=True)
class DatasetQuery:
    """Selected records: a FROM and WHERE clause over ``s``, ``t``, and the level's owner."""

    source: str
    order: str
    parameters: tuple[object, ...]
    fields: tuple[DatasetField, ...]
    record_level: RecordLevel


@dataclass(frozen=True)
class _Level:
    """How one XML level is stored: its table alias, tier level, and ordinal in a sentence."""

    alias: str
    table: str
    number: int
    ordinal: str


_LEVELS: dict[RecordLevel, _Level] = {
    "sentence": _Level("s", "sentence_data", 1, "0"),
    "word": _Level("w", "word_data", 2, f"(w.key & {CHILD_MASK})"),
    "morpheme": _Level("m", "morpheme_data", 3, f"(m.key & {CHILD_MASK})"),
}


@dataclass(frozen=True)
class DatasetProjection:
    sql: str
    fields: tuple[str, ...]

    def expand(self, row: sqlite3.Row) -> dict[str, Any]:
        values = dict(row)
        if "__translations" not in values:
            return values
        serialized_translations = values.pop("__translations", "[]")
        result = {field: values.get(field, "") for field in self.fields}
        occurrences: dict[str, int] = defaultdict(int)
        for translation in json.loads(serialized_translations):
            xml_lang = str(translation["xml_lang"])
            occurrences[xml_lang] += 1
            field = translation_column_name(xml_lang, occurrences[xml_lang])
            if field in result:
                result[field] = translation["text"]
        return result


def default_dataset_fields(level: RecordLevel) -> tuple[DatasetField, ...]:
    ancestry: tuple[DatasetField, ...]
    if level == "sentence":
        ancestry = ("id", "xml_id", "text_id")
    elif level == "word":
        ancestry = ("id", "xml_id", "sentence_id", "text_id", "position")
    else:
        ancestry = ("id", "xml_id", "word_id", "sentence_id", "text_id", "position")
    return (*ancestry, "form", "translations", "language_id", "corpus_id", "dialect", "source_path")


def dataset_query(
    scope: SearchScope,
    catalog: ScopeCatalog,
    fields: Sequence[DatasetField],
    record_level: RecordLevel,
    complete_fields: bool,
) -> DatasetQuery:
    """Validate the fields and select one level's records in result order."""
    supported = DATASET_FIELDS_BY_LEVEL[record_level]
    if not fields or any(field not in supported for field in fields):
        raise ApiError(422, "invalid_parameter", f"Choose supported {record_level} dataset fields")
    if len(fields) != len(set(fields)):
        raise ApiError(422, "invalid_parameter", "Choose each dataset field once")
    level = _LEVELS[record_level]
    selection = catalog.select(scope.language_id, scope.corpus_id, scope.dialect)
    conditions = sentence_filters(selection, scope.requirements)
    parameters: tuple[object, ...]
    if scope.q is not None:
        match = Match.parse(scope.q, scope.match, scope.direction, scope.translation_language)
        found, parameters = sentence_matches(match, selection, catalog)
        source = f"({found}) found CROSS JOIN sentence_data s ON s.key = found.key"
        order = "found.key"
        if record_level != "sentence":
            source += f" CROSS JOIN {level.table} {level.alias} ON {children(level.alias, 's.key')}"
            order += f", {level.alias}.key"
            table = "form_data" if scope.direction == "formosan" else "translation_data"
            condition = holds_needle("COALESCE(tier.normalized, tier.text)")
            parameters += (match.needle,)
            if match.translation_language:
                condition += " AND a.xml_lang = ?"
                parameters += (match.translation_language,)
            conditions.append(f"EXISTS (SELECT 1 {_owned(table, level)} AND {condition})")
    else:
        first, last = selection.first, selection.last
        if record_level == "sentence":
            source = "sentence_data s"
        else:
            source = (
                f"{level.table} {level.alias} CROSS JOIN sentence_data s "
                f"ON s.key = {level.alias}.key >> {CHILD_BITS}"
            )
            first, last = child_range(first)[0], child_range(last)[1]
        order = f"{level.alias}.key"
        conditions.insert(0, f"{level.alias}.key BETWEEN ? AND ?")
        parameters = (first, last)
    if complete_fields:
        conditions.extend(_completeness(level, fields))
    return DatasetQuery(
        source=f"{source} CROSS JOIN texts t ON t.key = s.text_key"
        + (f" WHERE {' AND '.join(conditions)}" if conditions else ""),
        order=order,
        parameters=parameters,
        fields=tuple(fields),
        record_level=record_level,
    )


def _owned(table: str, level: _Level, *, kind: str | None = None) -> str:
    """Return FROM and WHERE for the tier rows that one selected record owns."""
    kind_clause = f" AND a.kind = '{kind}'" if kind else ""
    return (
        f"FROM {table} tier CROSS JOIN annotations a ON a.key = tier.annotation "
        f"WHERE {children('tier', 's.key')} AND tier.level = {level.number} "
        f"AND tier.owner = {level.ordinal}{kind_clause}"
    )


def _joined(rows: str, separator: str) -> str:
    return f"COALESCE((SELECT group_concat(value, '{separator}') FROM ({rows})), '')"


_SENTENCE_ID = "'sentence_' || lower(hex(s.hash))"
_WORD_ID = "'word_' || lower(hex(w.hash))"
# A morpheme row does not join its word, so it looks the word up by key.
_MORPHEME_WORD_ID = (
    "(SELECT 'word_' || lower(hex(w.hash)) FROM word_data w "
    f"WHERE w.key = m.key & ~{CHILD_MASK} | m.word)"
)


def dataset_expression(record_level: RecordLevel, field: DatasetField) -> str:
    """Return one level-aware SQLite projection expression."""
    level = _LEVELS[record_level]
    alias = level.alias
    identifiers = {
        "sentence": (_SENTENCE_ID, "t.id", "", "s.key - s.text_key - 1"),
        "word": (_WORD_ID, _SENTENCE_ID, _WORD_ID, f"w.key & {CHILD_MASK}"),
        "morpheme": (
            "'morpheme_' || lower(hex(m.hash))",
            _MORPHEME_WORD_ID,
            _MORPHEME_WORD_ID,
            "m.position",
        ),
    }[record_level]
    own, parent, word, position = identifiers
    simple = {
        "id": own,
        "xml_id": f"{alias}.xml_id",
        "parent_id": parent,
        "text_id": "t.id",
        "sentence_id": _SENTENCE_ID,
        "word_id": word,
        "position": position,
        "class": f"{alias}.class",
        "sclass": f"{alias}.sclass",
        "source": "s.source",
        "token_count": "s.token_count",
        "language_id": "t.language_id",
        "corpus_id": "t.corpus_id",
        "dialect": "t.dialect",
        "source_path": "t.source_path",
        "unclear": f"({alias}.tiers & {UNCLEAR}) <> 0",
    }
    if field in simple:
        return f"{simple[field]} AS {field}"
    if field == "form":
        value = f"""COALESCE((SELECT tier.text {_owned("form_data", level)}
            ORDER BY CASE a.kind WHEN 'standard' THEN 0 WHEN 'original' THEN 1
                     WHEN 'alternate' THEN 2 ELSE 3 END, tier.key LIMIT 1), '')"""
    elif field in {"standard", "original"}:
        value = (
            f"COALESCE((SELECT tier.text {_owned('form_data', level, kind=field)} "
            "ORDER BY tier.key LIMIT 1), '')"
        )
    elif field == "alternate_forms":
        owned = _owned("form_data", level, kind="alternate")
        value = _joined(f"SELECT tier.text AS value {owned} ORDER BY tier.key", " | ")
    elif field == "phonology":
        owned = _owned("phonology_data", level)
        value = _joined(f"SELECT tier.text AS value {owned} ORDER BY tier.key", " | ")
    elif field == "tokens":
        value = _joined(
            "SELECT token.surface AS value FROM token_data token "
            f"WHERE {children('token', 's.key')} ORDER BY token.key",
            " ",
        )
    elif field == "audio":
        value = f"""COALESCE((SELECT '[' || group_concat(value, ',') || ']' FROM (
            SELECT json_object(
              'file', a.file, 'url', a.url, 'playback_urls', json(a.playback_urls),
              'start', a.start, 'end', a.end,
              'source', a.source, 'availability_status', a.availability_status
            ) AS value
            FROM audio_data a
            WHERE {children("a", "s.key")} AND a.level = {level.number}
              AND a.owner = {level.ordinal}
            ORDER BY a.key
        )), '[]')"""
    else:
        raise KeyError(field)
    return f"{value} AS {field}"


def translation_values_expression(record_level: RecordLevel) -> str:
    """Return ordered owner-level TRANSL values for streaming wide-column expansion."""
    return f"""COALESCE((
        SELECT json_group_array(json_object('xml_lang', ordered.xml_lang, 'text', ordered.text))
        FROM (
            SELECT COALESCE(NULLIF(a.xml_lang, ''), 'und') AS xml_lang, tier.text
            {_owned("translation_data", _LEVELS[record_level])}
            ORDER BY tier.key
        ) ordered
    ), '[]') AS __translations"""


def discover_translation_columns(
    connection: sqlite3.Connection,
    query: DatasetQuery,
    max_rows: int,
) -> tuple[str, ...]:
    """Discover TRANSL columns in the exact ordered row window being returned."""
    level = _LEVELS[query.record_level]
    rows = connection.execute(
        f"""
        WITH selected AS MATERIALIZED (
          SELECT s.key AS sentence, {level.ordinal} AS owner
          FROM {query.source} ORDER BY {query.order} LIMIT ?
        ), counted AS (
          SELECT COALESCE(NULLIF(a.xml_lang, ''), 'und') AS xml_lang, COUNT(*) AS occurrences
          FROM selected
          CROSS JOIN translation_data tier ON {children("tier", "selected.sentence")}
          CROSS JOIN annotations a ON a.key = tier.annotation
          WHERE tier.level = {level.number} AND tier.owner = selected.owner
          GROUP BY selected.sentence, selected.owner, 1
        )
        SELECT xml_lang, MAX(occurrences) AS occurrences
        FROM counted GROUP BY xml_lang ORDER BY xml_lang
        """,
        (*query.parameters, max_rows),
    ).fetchall()
    columns: list[str] = []
    for row in rows:
        xml_lang = str(row["xml_lang"])
        occurrences = int(row["occurrences"])
        if len(columns) + occurrences > DATASET_TRANSLATION_COLUMN_LIMIT:
            raise ApiError(
                422,
                "dataset_too_wide",
                "The selected rows contain more than "
                f"{DATASET_TRANSLATION_COLUMN_LIMIT} TRANSL columns",
            )
        columns.extend(
            translation_column_name(xml_lang, occurrence)
            for occurrence in range(1, occurrences + 1)
        )
    if not columns:
        columns.append("translation_und_1")
    return tuple(columns)


def build_dataset_projection(
    query: DatasetQuery,
    translation_columns: tuple[str, ...],
) -> DatasetProjection:
    """Build SQL and public field order for one dataset response."""
    expressions: list[str] = []
    fields: list[str] = []
    for field in query.fields:
        if field == "translations":
            expressions.append(translation_values_expression(query.record_level))
            fields.extend(translation_columns)
        else:
            expressions.append(dataset_expression(query.record_level, field))
            fields.append(field)
    return DatasetProjection(
        sql=",\n".join(expressions),
        fields=tuple(fields),
    )


_COMPLETE_TIERS: dict[str, int] = {
    "standard": STANDARD,
    "original": ORIGINAL,
    "alternate_forms": ALTERNATE,
    "translations": TRANSLATION,
    "phonology": PHONOLOGY,
    "audio": AUDIO,
}


def _completeness(level: _Level, fields: Sequence[DatasetField]) -> list[str]:
    """Require the record itself to own every optional tier or attribute selected."""
    required = 0
    clauses: list[str] = []
    for field in fields:
        required |= _COMPLETE_TIERS.get(field, 0)
        if field == "form":
            clauses.append(f"{level.alias}.tiers & {ANY_FORM}")
        elif field in {"class", "sclass"}:
            clauses.append(f"{level.alias}.{field} <> ''")
        elif field == "source":
            clauses.append("s.source <> ''")
        elif field == "tokens":
            clauses.append(
                f"EXISTS (SELECT 1 FROM token_data token WHERE {children('token', 's.key')})"
            )
    if required:
        clauses.append(f"{level.alias}.tiers & {required} = {required}")
    return clauses
