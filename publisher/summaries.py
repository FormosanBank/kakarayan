"""Counts and precomputed summaries for every scope in a release."""

from __future__ import annotations

import json
import sqlite3
from collections import Counter, defaultdict
from collections.abc import Iterable

from api.layout import CHILD_BITS, TABLE_COLUMNS

_TOP = 100
Scope = tuple[str, str, str]


def _containing(scope: Scope) -> Iterable[Scope]:
    """Return a language, corpus, and dialect scope and the wider scopes around it."""
    language, corpus, dialect = scope
    return dict.fromkeys(
        ((language, "", ""), (language, corpus, ""), (language, "", dialect), scope)
    )


def _ranked(counts: Counter[str], limit: int | None = None) -> list[dict[str, object]]:
    ordered = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    return [{"value": value, "count": count} for value, count in ordered[:limit]]


def add_summary_cache(connection: sqlite3.Connection) -> None:
    """Precompute only language, corpus, and dialect scopes present in this release."""
    scopes: dict[int, Scope] = {
        row[0]: (row[1], row[2], row[3])
        for row in connection.execute(
            "SELECT s.key, l.language_id, s.corpus_id, s.dialect "
            "FROM scopes s JOIN languages l ON l.key = s.language"
        )
    }

    def counted(value: str, table: str, where: str = "1") -> dict[Scope, Counter[str]]:
        """Count one value of a child table once, then add it to each containing scope."""
        counts: defaultdict[Scope, Counter[str]] = defaultdict(Counter)
        for key, item, count in connection.execute(
            f"SELECT s.scope, {value} AS value, COUNT(*) FROM {table} r "
            f"CROSS JOIN sentence_data s ON s.key = r.key >> {CHILD_BITS} "
            f"WHERE {where} GROUP BY 1, 2"
        ):
            for scope in _containing(scopes[key]):
                counts[scope][item] += count
        return counts

    surfaces = counted("r.surface", "token_data")
    normalized = counted("COALESCE(r.normalized, r.surface)", "token_data")
    translations = counted("COALESCE(r.normalized, r.text)", "translation_data", "value <> ''")
    distributions: defaultdict[Scope, Counter[str]] = defaultdict(Counter)
    for key, count in connection.execute(
        "SELECT scope, COUNT(*) FROM sentence_data GROUP BY scope"
    ):
        _, corpus, dialect = scopes[key]
        for scope in _containing(scopes[key]):
            distributions[scope][f"{corpus} · {dialect or 'unknown'}"] += count

    connection.execute(
        "CREATE TABLE summary_cache ("
        "language_id TEXT NOT NULL, corpus_id TEXT NOT NULL, dialect TEXT NOT NULL, "
        "value_json TEXT NOT NULL, PRIMARY KEY (language_id, corpus_id, dialect)) WITHOUT ROWID"
    )
    for scope in sorted({wider for item in scopes.values() for wider in _containing(item)}):
        value = {
            "sentences": distributions[scope].total(),
            "tokens": surfaces[scope].total(),
            "source_types": len(surfaces[scope]),
            "normalized_types": len(normalized[scope]),
            "source_frequencies": _ranked(surfaces[scope], _TOP),
            "normalized_frequencies": _ranked(normalized[scope], _TOP),
            "translation_frequencies": _ranked(translations[scope], _TOP),
            "distributions": _ranked(distributions[scope]),
        }
        connection.execute(
            "INSERT INTO summary_cache VALUES (?, ?, ?, ?)",
            (*scope, json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))),
        )
    connection.executescript(
        f"""
        CREATE TABLE translation_language_cache (
          language_id TEXT NOT NULL,
          corpus_id TEXT NOT NULL,
          xml_lang TEXT NOT NULL,
          records INTEGER NOT NULL,
          PRIMARY KEY (language_id, corpus_id, xml_lang)
        ) WITHOUT ROWID;

        INSERT INTO translation_language_cache
        WITH scoped AS (
          SELECT l.language_id, c.corpus_id, a.xml_lang, COUNT(DISTINCT s.key) AS records
          FROM translation_data r
          CROSS JOIN annotations a ON a.key = r.annotation
          CROSS JOIN sentence_data s ON s.key = r.key >> {CHILD_BITS}
          CROSS JOIN scopes c ON c.key = s.scope
          CROSS JOIN languages l ON l.key = c.language
          WHERE a.xml_lang <> ''
          GROUP BY 1, 2, 3
        )
        SELECT language_id, corpus_id, xml_lang, records FROM scoped
        UNION ALL
        SELECT language_id, '', xml_lang, SUM(records) FROM scoped GROUP BY 1, 3;
        """
    )


def corpus_licenses(connection: sqlite3.Connection) -> dict[str, list[str]]:
    licenses: dict[str, list[str]] = {}
    for corpus, value in connection.execute(
        "SELECT DISTINCT substr(source_path, 9, instr(substr(source_path, 9), '/') - 1), "
        "copyright FROM texts WHERE copyright <> '' ORDER BY 1, 2"
    ):
        licenses.setdefault(corpus, []).append(value)
    return licenses


def scope_counts(connection: sqlite3.Connection) -> dict[tuple[str, str], Counter[str]]:
    """Count every table's rows by corpus and language, including text-owned tiers."""
    texts = connection.execute(
        "SELECT last_key, corpus_id, language_id FROM texts ORDER BY key"
    ).fetchall()
    counts: defaultdict[tuple[str, str], Counter[str]] = defaultdict(Counter)
    for table in TABLE_COLUMNS:
        # A text's own tiers use the sentence key just before its first sentence.
        slot = "key" if table in {"texts", "sentences"} else f"key >> {CHILD_BITS}"
        following = iter(texts)
        last, corpus_id, language_id = next(following)
        for key, count in connection.execute(
            f"SELECT {slot} AS slot, COUNT(*) FROM {table} GROUP BY slot ORDER BY slot"
        ):
            while key > last:
                last, corpus_id, language_id = next(following)
            counts[corpus_id, language_id][table] += count
    return counts
