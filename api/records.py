"""Bounded record expansion. Full records remain available in source XML."""

import json
import sqlite3
from dataclasses import dataclass
from typing import Any

from api.errors import ApiError
from api.layout import INTEGER_COLUMNS, REAL_COLUMNS, TABLE_COLUMNS, child_range

DETAIL_MAX_ROWS = 2500
DETAIL_MAX_BYTES = 2 * 1024 * 1024
_FIELD_CHARS = 65_536
_TIERS = ("forms", "phonology", "translations", "audio")


@dataclass
class DetailBudget:
    rows: int = DETAIL_MAX_ROWS
    # S forms and translations also appear in convenience fields. Reserve their
    # duplicated JSON space, plus structural keys and the containing record.
    bytes: int = DETAIL_MAX_BYTES // 4
    truncated: bool = False

    def take(self, row: sqlite3.Row) -> dict[str, Any] | None:
        item = dict(row)
        for key, value in item.items():
            if isinstance(value, str) and len(value) > _FIELD_CHARS:
                item[key] = value[:_FIELD_CHARS] + "…"
                self.truncated = True
        size = len(json.dumps(item, ensure_ascii=False).encode())
        if not self.rows or size > self.bytes:
            self.truncated = True
            return None
        self.rows -= 1
        self.bytes -= size
        return item


def _columns(view: str) -> str:
    """Select a view's published columns, capping text before Python allocates it."""
    return ", ".join(
        f'r."{column}"'
        if column in INTEGER_COLUMNS | REAL_COLUMNS
        else f'substr(r."{column}", 1, {_FIELD_CHARS + 1}) AS "{column}"'
        for column in TABLE_COLUMNS[view]
    )


def _rows(
    connection: sqlite3.Connection, view: str, key: int, budget: DetailBudget, where: str = "1"
) -> list[dict[str, Any]]:
    """Read the rows of one sentence or text, in document order."""
    result = []
    for row in connection.execute(
        f"SELECT {_columns(view)} FROM {view} r WHERE r.key BETWEEN ? AND ? AND {where} "
        "ORDER BY r.key LIMIT ?",
        (*child_range(key), budget.rows + 1),
    ):
        item = budget.take(row)
        if item is None:
            break
        if view == "audio":
            try:
                item["playback_urls"] = json.loads(item["playback_urls"])
            except json.JSONDecodeError:
                if not budget.truncated:
                    raise
                item["playback_urls"] = []
        result.append(item)
    return result


def _record(
    connection: sqlite3.Connection, view: str, key: int, budget: DetailBudget
) -> dict[str, Any]:
    row = connection.execute(
        f"SELECT {_columns(view)} FROM {view} r WHERE r.key = ?", (key,)
    ).fetchone()
    record = budget.take(row)
    if record is None:
        raise ApiError(422, "record_too_large", "Use the published XML for this record")
    return record


def text_detail(connection: sqlite3.Connection, text_id: str) -> dict[str, Any]:
    found = connection.execute(
        "SELECT key, last_key FROM texts WHERE id = ?", (text_id,)
    ).fetchone()
    if found is None:
        raise ApiError(404, "text_not_found", "Text not found")
    key = found["key"]
    budget = DetailBudget()
    record = _record(connection, "texts", key, budget)
    record["tiers"] = {view: _rows(connection, view, key, budget) for view in _TIERS}
    record["sentence_count"] = found["last_key"] - key
    record["detail_truncated"] = budget.truncated
    return record


def _sentence_key(connection: sqlite3.Connection, sentence_id: str) -> int:
    kind, _, digest = sentence_id.partition("_")
    try:
        identity = bytes.fromhex(digest) if kind == "sentence" else b""
    except ValueError:
        identity = b""
    found = connection.execute(
        "SELECT key FROM sentence_data WHERE hash = ?", (identity,)
    ).fetchone()
    if found is None:
        raise ApiError(404, "sentence_not_found", "Sentence not found")
    return int(found["key"])


def sentence_detail(connection: sqlite3.Connection, sentence_id: str) -> dict[str, Any]:
    key = _sentence_key(connection, sentence_id)
    budget = DetailBudget()
    record = _record(connection, "sentences", key, budget)
    text = connection.execute(
        "SELECT t.id AS text_id, t.corpus_id, t.language_id, t.language, t.xml_lang, "
        "t.dialect, t.source_path, t.citation, t.copyright "
        "FROM sentence_data s JOIN texts t ON t.key = s.text_key WHERE s.key = ?",
        (key,),
    ).fetchone()
    # A very large record keeps the sentence's own tiers, then its tokens and words.
    tiers = {
        view: _rows(connection, view, key, budget, "r.owner_type = 'sentence'") for view in _TIERS
    }
    tokens = _rows(connection, "tokens", key, budget)
    words = _rows(connection, "words", key, budget)
    by_id = {word["id"]: word for word in words}
    for word in words:
        word["morphemes"] = []
    for morpheme in _rows(connection, "morphemes", key, budget):
        if morpheme["parent_id"] in by_id:
            by_id[morpheme["parent_id"]]["morphemes"].append(morpheme)
    forms, translations = list(tiers["forms"]), list(tiers["translations"])
    # Each word's tiers come before its morphemes' tiers.
    owners = [owner["id"] for word in words for owner in (word, *word["morphemes"])]
    order = {identifier: position for position, identifier in enumerate(owners)}
    for view, rows in tiers.items():
        nested = _rows(connection, view, key, budget, "r.owner_type <> 'sentence'")
        rows.extend(
            sorted(
                (row for row in nested if row["owner_id"] in order),
                key=lambda row: (order[row["owner_id"]], row["position"]),
            )
        )
    return {
        **record,
        **dict(text),
        **{
            kind: next((form["text"] for form in forms if form["kind"] == kind), "")
            for kind in ("standard", "original")
        },
        "translations": translations,
        "tier_translations": tiers["translations"],
        "forms": tiers["forms"],
        "phonology": tiers["phonology"],
        "audio": tiers["audio"],
        "tokens": tokens,
        "words": words,
        "detail_truncated": budget.truncated,
    }
