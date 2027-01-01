"""Bounded read queries over one validated immutable release."""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterator, Sequence
from contextlib import AbstractContextManager, suppress
from dataclasses import dataclass
from typing import Any, Literal

from api.config import Settings
from api.contracts import Summary
from api.cursors import CursorValue, decode_cursor, encode_cursor, query_fingerprint
from api.dataset_fields import (
    DatasetField,
    DatasetQuery,
    RecordLevel,
    build_dataset_projection,
    dataset_query,
    discover_translation_columns,
)
from api.dictionary import DictionaryReader
from api.errors import ApiError
from api.lookup import (
    Match,
    Position,
    ScopeCatalog,
    SearchDirection,
    SearchScope,
    TierRequirement,
    ranked_sentence_matches,
    sentence_filters,
    sentence_summaries,
)
from api.pool import ConnectionPool, QueryBudget, QuerySlots, active_query_budget
from api.records import sentence_detail, text_detail
from api.release import ReleaseState, open_release
from api.search import MatchMode, normalize_surface_query

FrequencySort = Literal["count", "form"]

# About 1 GB of the 2.3 GB database. Full-text tables keep their postings in "_data".
_WARMED_TABLES = (
    "texts",
    "sentence_data",
    "annotations",
    "headwords",
    "headword_forms",
    "headword_definitions",
    "headword_glosses",
    "headword_pronunciations",
    "headword_sentences",
    "headword_search_data",
    "gloss_search_data",
    "gloss_grams_data",
    "translation_search_data",
    "translation_grams_data",
    "formosan_grams_data",
    "formosan_search_data",
)


@dataclass(frozen=True)
class DatasetStream:
    release_id: str
    record_level: RecordLevel
    complete_fields: bool
    estimated_rows: int
    returned_rows: int
    truncated: bool
    fields: tuple[str, ...]
    rows: Iterator[dict[str, Any]]


def _cursor_position(
    cursor: str | None, fingerprint: str, kinds: Sequence[type]
) -> list[CursorValue] | None:
    position = decode_cursor(cursor, fingerprint)
    if position is not None and [type(value) for value in position] != list(kinds):
        raise ApiError(400, "invalid_cursor", "The cursor is invalid for this query")
    return position


def _ranked_after(cursor: str | None, fingerprint: str) -> Position:
    position = _cursor_position(cursor, fingerprint, [int, int])
    if position is None:
        return 0, 0
    if position[0] not in (0, 1):
        raise ApiError(400, "invalid_cursor", "The cursor is invalid for this query")
    return int(position[0]), int(position[1])


class CorpusStore:
    def __init__(
        self, state: ReleaseState, settings: Settings, slots: QuerySlots | None = None
    ) -> None:
        self.state = state
        self._manifest_version: tuple[int, int, int] | None = None
        self._closing = threading.Event()
        self._pool = ConnectionPool(state.database_path, settings, slots or QuerySlots(settings))
        with self._pool.connect() as connection:
            self._catalog = ScopeCatalog(connection)

    def close(self) -> None:
        self._closing.set()
        self._pool.close()

    def warm(self) -> None:
        """Read the search tables once, so the first lookups do not wait for a cold disk."""
        with open_release(self.state.database_path) as connection:
            connection.set_progress_handler(self._closing.is_set, 1000)
            with suppress(sqlite3.OperationalError):
                for table in _WARMED_TABLES:
                    connection.execute(f"SELECT COUNT(*) FROM {table} NOT INDEXED").fetchone()

    def __enter__(self) -> CorpusStore:
        return self

    def __exit__(self, *_error: object) -> None:
        self.close()

    def connect(
        self, budget: QueryBudget | None = None
    ) -> AbstractContextManager[sqlite3.Connection]:
        self.check_ready()
        return self._pool.connect(budget)

    @property
    def release_id(self) -> str:
        return str(self.state.manifest["release_id"])

    def check_ready(self) -> None:
        """Confirm the active manifest without using a database slot.

        Startup validates SQLite. The small manifest is read again only when it changes.
        """
        active_release = None
        version = None
        try:
            status = self.state.manifest_path.stat()
            version = (status.st_ino, status.st_mtime_ns, status.st_size)
            if version == self._manifest_version:
                return
            active = json.loads(self.state.manifest_path.read_bytes())
            active_release = active.get("release_id") if isinstance(active, dict) else None
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            pass
        if active_release != self.release_id:
            raise ApiError(
                503,
                "release_mismatch",
                "The active query database changed. Restart with its matching manifest.",
            )
        self._manifest_version = version

    def metadata(self, key: str) -> Any:
        return self.state.metadata[key]

    def downloads(self) -> dict[str, Any]:
        return {
            "schema_version": self.state.manifest["schema_version"],
            "release_id": self.release_id,
            "artifacts": self.state.manifest["artifacts"],
        }

    def _catalogue_entry(self, kind: str, label: str, identifier: str) -> dict[str, Any]:
        for item in self.metadata(kind):
            if item["id"] == identifier:
                return item
        raise ApiError(404, f"{label}_not_found", f"{label.capitalize()} not found")

    def language(self, language_id: str) -> dict[str, Any]:
        return self._catalogue_entry("languages", "language", language_id)

    def corpus(self, corpus_id: str) -> dict[str, Any]:
        return self._catalogue_entry("corpora", "corpus", corpus_id)

    def text(self, text_id: str) -> dict[str, Any]:
        with self.connect() as connection:
            return text_detail(connection, text_id)

    def sentence(self, sentence_id: str) -> dict[str, Any]:
        """Expand one record within a shared child and byte budget."""
        with self.connect() as connection:
            return sentence_detail(connection, sentence_id)

    def translation_languages(
        self, *, language_id: str, corpus_id: str | None
    ) -> list[dict[str, Any]]:
        with self.connect() as connection:
            return [
                dict(row)
                for row in connection.execute(
                    "SELECT xml_lang, records FROM translation_language_cache "
                    "WHERE language_id = ? AND corpus_id = ? ORDER BY xml_lang",
                    (language_id, corpus_id or ""),
                )
            ]

    def dictionary(
        self,
        *,
        q: str,
        language_id: str,
        corpus_id: str | None,
        dialect: str | None,
        direction: SearchDirection,
        translation_language: str | None,
        match: MatchMode,
        limit: int,
        cursor: str | None,
    ) -> dict[str, Any]:
        wanted = Match.parse(q, match, direction, translation_language)
        fingerprint = query_fingerprint(
            [
                "dictionary",
                self.release_id,
                wanted.query,
                language_id,
                corpus_id,
                dialect,
                direction,
                translation_language,
                match,
            ]
        )
        after = _ranked_after(cursor, fingerprint)
        selection = self._catalog.select(language_id, corpus_id, dialect)
        with self.connect() as connection:
            reader = DictionaryReader(
                connection, wanted, selection, self._catalog, translation_language
            )
            rows = reader.headwords(limit=limit + 1, after=after)
            items = reader.items(rows[:limit], language_id)
        return {
            "release_id": self.release_id,
            "items": items,
            "next_cursor": encode_cursor([*rows[limit - 1][0]], fingerprint)
            if len(rows) > limit
            else None,
        }

    def concordance(
        self,
        *,
        q: str,
        language_id: str,
        corpus_id: str | None,
        dialect: str | None,
        direction: SearchDirection,
        translation_language: str | None,
        match: MatchMode,
        requirements: Sequence[TierRequirement],
        limit: int,
        cursor: str | None,
    ) -> dict[str, Any]:
        wanted = Match.parse(q, match, direction, translation_language)
        fingerprint = query_fingerprint(
            [
                "concordance",
                self.release_id,
                wanted.query,
                language_id,
                corpus_id,
                dialect,
                direction,
                translation_language,
                match,
                sorted(requirements),
            ]
        )
        after = _ranked_after(cursor, fingerprint)
        selection = self._catalog.select(language_id, corpus_id, dialect)
        filters = sentence_filters(selection, requirements)
        rows: list[Position] = []
        with self.connect() as connection:
            for group, found, parameters in ranked_sentence_matches(
                wanted, selection, self._catalog, after=after
            ):
                if filters:
                    found = (
                        f"SELECT c.key AS key FROM ({found}) c "
                        "CROSS JOIN sentence_data s ON s.key = c.key "
                        f"WHERE {' AND '.join(filters)}"
                    )
                rows += [
                    (group, row["key"])
                    for row in connection.execute(
                        f"{found} ORDER BY key LIMIT ?", (*parameters, limit + 1 - len(rows))
                    )
                ]
                if len(rows) > limit:
                    break
            keys = [key for _, key in rows[:limit]]
            items = sentence_summaries(connection, keys, wanted.query, wanted)
        return {
            "release_id": self.release_id,
            "items": items,
            "next_cursor": encode_cursor([*rows[limit - 1]], fingerprint)
            if len(rows) > limit
            else None,
        }

    def frequencies(
        self,
        *,
        language_id: str,
        corpus_id: str | None,
        dialect: str | None,
        prefix: str | None,
        minimum: int,
        sort: FrequencySort,
        limit: int,
        cursor: str | None,
    ) -> dict[str, Any]:
        start = normalize_surface_query(prefix or "")
        fingerprint = query_fingerprint(
            [
                "frequencies",
                self.release_id,
                language_id,
                corpus_id,
                dialect,
                start,
                minimum,
                sort,
            ]
        )
        by_count = sort == "count"
        position = _cursor_position(cursor, fingerprint, [int, str] if by_count else [str])
        selection = self._catalog.select(language_id, corpus_id, dialect)
        parameters: list[object] = [selection.language, start, f"{start}\U0010ffff"]
        scoped = f" AND {selection.in_scopes('f.scope')}" if selection.narrowed else ""
        having = "SUM(f.tokens) >= ?"
        parameters.append(minimum)
        if position and by_count:
            having += " AND (SUM(f.tokens) < ? OR (SUM(f.tokens) = ? AND h.headword > ?))"
            parameters.extend((position[0], *position))
        elif position:
            having += " AND h.headword > ?"
            parameters.extend(position)
        with self.connect() as connection:
            rows = [
                dict(row)
                for row in connection.execute(
                    "SELECT h.headword AS form, MIN(f.display) AS display_form, "
                    "SUM(f.tokens) AS occurrences FROM headwords h "
                    "CROSS JOIN headword_forms f ON f.headword = h.key "
                    "WHERE h.language = ? AND h.headword >= ? AND h.headword < ? "
                    f"AND f.tokens > 0{scoped} GROUP BY h.headword HAVING {having} "
                    f"ORDER BY {'occurrences DESC, form' if by_count else 'form'} LIMIT ?",
                    (*parameters, limit + 1),
                )
            ]
        items = rows[:limit]
        next_cursor = None
        if len(rows) > limit:
            last = items[-1]
            next_cursor = encode_cursor(
                [last["occurrences"], last["form"]] if by_count else [last["form"]], fingerprint
            )
        return {"release_id": self.release_id, "items": items, "next_cursor": next_cursor}

    def summaries(
        self, *, language_id: str, corpus_id: str | None, dialect: str | None, limit: int
    ) -> dict[str, Any]:
        with self.connect() as connection:
            cached = connection.execute(
                "SELECT value_json FROM summary_cache "
                "WHERE language_id = ? AND corpus_id = ? AND dialect = ?",
                (language_id, corpus_id or "", dialect or ""),
            ).fetchone()
        result = Summary.model_validate_json(str(cached[0])) if cached else Summary()
        result.source_frequencies = result.source_frequencies[:limit]
        result.normalized_frequencies = result.normalized_frequencies[:limit]
        result.translation_frequencies = result.translation_frequencies[:limit]
        return {"release_id": self.release_id, **result.model_dump()}

    def dataset_query(
        self,
        scope: SearchScope,
        fields: Sequence[DatasetField],
        record_level: RecordLevel = "sentence",
        complete_fields: bool = False,
    ) -> DatasetQuery:
        self.language(scope.language_id)
        if scope.corpus_id:
            self.corpus(scope.corpus_id)
        return dataset_query(scope, self._catalog, fields, record_level, complete_fields)

    def stream_dataset(
        self,
        scope: SearchScope,
        fields: Sequence[DatasetField],
        *,
        record_level: RecordLevel = "sentence",
        complete_fields: bool = False,
        max_rows: int,
        schema_rows: int | None = None,
    ) -> DatasetStream:
        budget = active_query_budget()
        query = self.dataset_query(scope, fields, record_level, complete_fields)
        with self.connect(budget) as connection:
            estimated_rows = int(
                connection.execute(
                    f"SELECT COUNT(*) FROM {query.source}", query.parameters
                ).fetchone()[0]
            )
            translation_columns = (
                discover_translation_columns(connection, query, schema_rows or max_rows)
                if "translations" in query.fields
                else ()
            )
        projection = build_dataset_projection(query, translation_columns)
        returned_rows = min(estimated_rows, max_rows)

        def rows() -> Iterator[dict[str, Any]]:
            # Exports are read on other threads, so they carry this request's budget.
            with self.connect(budget) as connection:
                for row in connection.execute(
                    f"SELECT {projection.sql} FROM {query.source} ORDER BY {query.order} LIMIT ?",
                    (*query.parameters, max_rows),
                ):
                    yield projection.expand(row)

        return DatasetStream(
            release_id=self.release_id,
            record_level=record_level,
            complete_fields=complete_fields,
            estimated_rows=estimated_rows,
            returned_rows=returned_rows,
            truncated=estimated_rows > returned_rows,
            fields=projection.fields,
            rows=rows(),
        )

    def dataset(
        self,
        scope: SearchScope,
        fields: Sequence[DatasetField],
        *,
        record_level: RecordLevel = "sentence",
        complete_fields: bool = False,
        max_rows: int,
        selection_rows: int | None = None,
    ) -> dict[str, Any]:
        stream = self.stream_dataset(
            scope,
            fields,
            record_level=record_level,
            complete_fields=complete_fields,
            max_rows=min(max_rows, selection_rows or max_rows),
            schema_rows=selection_rows,
        )
        return {
            "release_id": stream.release_id,
            "record_level": stream.record_level,
            "complete_fields": stream.complete_fields,
            "estimated_rows": stream.estimated_rows,
            "selected_rows": min(stream.estimated_rows, selection_rows or max_rows),
            "returned_rows": stream.returned_rows,
            "truncated": stream.truncated,
            "fields": list(stream.fields),
            "items": list(stream.rows),
        }

    def assert_export_allowed(self, language_id: str, corpus_id: str | None) -> None:
        rights = {item["id"]: item for item in self.metadata("rights").get("entries", [])}
        selected = [
            corpus
            for corpus in self.metadata("corpora")
            if (not corpus_id or corpus["id"] == corpus_id)
            and language_id in corpus.get("languages", [])
        ]
        blocked = [
            corpus["id"]
            for corpus in selected
            if rights.get(corpus.get("rights_id"), {}).get("redistribution") != "allowed"
        ]
        if blocked:
            raise ApiError(
                403,
                "export_not_permitted",
                "The selected scope includes data without reviewed redistribution permission",
            )
