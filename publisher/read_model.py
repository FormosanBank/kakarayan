"""Schema and derived search structures of the SQLite read model.

The stored tables use integer keys in result order (see ``api.layout``). Views with the
published names and columns rebuild the stable text identifiers, so Parquet, JSONL, CLDF,
and people who download the database read the same relational tables as the CSV files.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Iterator, Mapping
from itertools import groupby
from pathlib import Path

from api.layout import (
    CHILD_BITS,
    CHILD_MASK,
    SENSE_LIMIT,
    SENTENCE_SOURCE,
    TABLE_COLUMNS,
    TIER_SOURCE,
    TOKEN_SOURCE,
    bounded_values,
    gram_tokens,
)
from api.lookup import children
from publisher.tables import sqlite_type

_TEXT_COLUMNS = ", ".join(f'"{column}" {sqlite_type(column)}' for column in TABLE_COLUMNS["texts"])

# Columns that hold NULL are derived by the views: a normalized value equal to its text and
# metadata that only repeats the other columns.
STORAGE = f"""
CREATE TABLE texts (key INTEGER PRIMARY KEY, {_TEXT_COLUMNS}, last_key INTEGER, scope INTEGER);
CREATE TABLE sentence_data (
  key INTEGER PRIMARY KEY, hash BLOB, text_key INTEGER, scope INTEGER, tiers INTEGER,
  evidence INTEGER, audio_count INTEGER, token_count INTEGER, xml_id TEXT, source TEXT,
  audio_url TEXT, metadata_json TEXT
);
CREATE TABLE word_data (
  key INTEGER PRIMARY KEY, hash BLOB, tiers INTEGER, xml_id TEXT, class TEXT, sclass TEXT,
  metadata_json TEXT
);
CREATE TABLE morpheme_data (
  key INTEGER PRIMARY KEY, hash BLOB, word INTEGER, position INTEGER, tiers INTEGER,
  xml_id TEXT, class TEXT, sclass TEXT, metadata_json TEXT
);
CREATE TABLE form_data (
  key INTEGER PRIMARY KEY, hash BLOB, level INTEGER, owner INTEGER, position INTEGER,
  unclear INTEGER, annotation INTEGER, text TEXT, normalized TEXT
);
CREATE TABLE phonology_data (
  key INTEGER PRIMARY KEY, hash BLOB, level INTEGER, owner INTEGER, position INTEGER,
  unclear INTEGER, annotation INTEGER, text TEXT
);
CREATE TABLE translation_data (
  key INTEGER PRIMARY KEY, hash BLOB, level INTEGER, owner INTEGER, position INTEGER,
  unclear INTEGER, annotation INTEGER, text TEXT, normalized TEXT
);
CREATE TABLE audio_data (
  key INTEGER PRIMARY KEY, hash BLOB, level INTEGER, owner INTEGER, position INTEGER,
  file TEXT, url TEXT, playback_urls TEXT, start REAL, "end" REAL, start_raw TEXT,
  end_raw TEXT, source TEXT, duration REAL, availability_status TEXT, attributes_json TEXT
);
CREATE TABLE token_data (
  key INTEGER PRIMARY KEY, hash BLOB, has_word INTEGER, surface TEXT, normalized TEXT
);
CREATE TABLE annotations (
  key INTEGER PRIMARY KEY, kind TEXT, xml_lang TEXT, version TEXT, notes TEXT,
  attributes_json TEXT, inline_markup_json TEXT
);
"""

_SENTENCE = f"(r.key >> {CHILD_BITS})"


def _identifier(kind: str, value: str = "r.hash") -> str:
    return f"'{kind}_' || lower(hex({value}))"


def _lookup(kind: str, key: str) -> str:
    return f"(SELECT {_identifier(kind, 'hash')} FROM {kind}_data WHERE key = {key})"


def _child(ordinal: str) -> str:
    return f"(r.key & ~{CHILD_MASK} | {ordinal})"


def _view(name: str, storage: str, expressions: Mapping[str, str], joins: str = "") -> str:
    columns = ", ".join(
        f'{expressions.get(column, f'r."{column}"')} AS "{column}"'
        for column in TABLE_COLUMNS[name]
    )
    return f"CREATE VIEW {name} AS SELECT {columns}, r.key FROM {storage} r{joins};"


def _views() -> str:
    metadata = {"metadata_json": "COALESCE(r.metadata_json, json_object('id', r.xml_id))"}
    owner = {
        "owner_type": "CASE r.level WHEN 1 THEN 'sentence' WHEN 2 THEN 'word' "
        "WHEN 3 THEN 'morpheme' ELSE 'text' END",
        "owner_id": f"CASE r.level WHEN 1 THEN {_lookup('sentence', _SENTENCE)} "
        f"WHEN 2 THEN {_lookup('word', _child('r.owner'))} "
        f"WHEN 3 THEN {_lookup('morpheme', _child('r.owner'))} "
        f"ELSE (SELECT id FROM texts WHERE key = {_SENTENCE}) END",
    }
    annotated = {
        **owner,
        **{
            column: f"a.{column}"
            for column in (
                "kind",
                "xml_lang",
                "version",
                "notes",
                "attributes_json",
                "inline_markup_json",
            )
        },
    }
    normalized = {"normalized": "COALESCE(r.normalized, r.text)"}
    annotation = " JOIN annotations a ON a.key = r.annotation"
    audio_attributes = ", ".join(
        f"'{name}', NULLIF(r.{column}, '')"
        for name, column in (
            ("end", "end_raw"),
            ("file", "file"),
            ("source", "source"),
            ("start", "start_raw"),
            ("url", "url"),
        )
    )
    return "\n".join(
        (
            _SENTENCE_VIEW,
            _view(
                "sentences",
                "sentence_data",
                {
                    "id": _identifier("sentence"),
                    "parent_id": "(SELECT id FROM texts WHERE key = r.text_key)",
                    "position": "(r.key - r.text_key - 1)",
                    **metadata,
                },
            ),
            _view(
                "words",
                "word_data",
                {
                    "id": _identifier("word"),
                    "parent_id": _lookup("sentence", _SENTENCE),
                    "position": f"(r.key & {CHILD_MASK})",
                    **metadata,
                },
            ),
            _view(
                "morphemes",
                "morpheme_data",
                {
                    "id": _identifier("morpheme"),
                    "parent_id": _lookup("word", _child("r.word")),
                    **metadata,
                },
            ),
            _view(
                "forms",
                "form_data",
                {"id": _identifier("form"), **annotated, **normalized},
                annotation,
            ),
            _view(
                "phonology",
                "phonology_data",
                {"id": _identifier("phonology"), **annotated},
                annotation,
            ),
            _view(
                "translations",
                "translation_data",
                {"id": _identifier("translation"), **annotated, **normalized},
                annotation,
            ),
            _view(
                "audio",
                "audio_data",
                {
                    "id": _identifier("audio"),
                    **owner,
                    "attributes_json": "COALESCE(r.attributes_json, "
                    f"json_patch('{{}}', json_object({audio_attributes})))",
                },
            ),
            _view(
                "tokens",
                "token_data",
                {
                    "id": _identifier("token"),
                    "sentence_id": _lookup("sentence", _SENTENCE),
                    "word_id": f"CASE WHEN r.has_word THEN {_lookup('word', 'r.key')} END",
                    "position": f"(r.key & {CHILD_MASK})",
                    "normalized": "COALESCE(r.normalized, r.surface)",
                },
            ),
        )
    )


def _sentence_form(kind: str) -> str:
    return (
        "(SELECT r.text FROM form_data r CROSS JOIN annotations a ON a.key = r.annotation "
        f"WHERE {children('r', 's.key')} AND r.level = 1 AND a.kind = '{kind}' "
        f"ORDER BY r.key LIMIT 1) AS {kind}_form"
    )


_SENTENCE_VIEW = f"""
CREATE VIEW sentence_view AS
SELECT 'sentence_' || lower(hex(s.hash)) AS sentence_id, t.id AS text_id, t.corpus_id,
       t.language_id, t.language, t.xml_lang, t.dialect, t.source_path,
       s.xml_id AS source_xml_id, s.key - s.text_key - 1 AS source_ordinal,
       {_sentence_form("standard")}, {_sentence_form("original")},
       s.audio_url, s.source, s.token_count, s.key
FROM sentence_data s CROSS JOIN texts t ON t.key = s.text_key;
"""


_SCOPES = """
CREATE TABLE languages (
  key INTEGER PRIMARY KEY, language_id TEXT UNIQUE NOT NULL,
  first_key INTEGER NOT NULL, last_key INTEGER NOT NULL,
  first_headword INTEGER NOT NULL DEFAULT 1, last_headword INTEGER NOT NULL DEFAULT 0
);
INSERT INTO languages (language_id, first_key, last_key)
SELECT language_id, MIN(key), MAX(last_key) FROM texts GROUP BY language_id ORDER BY language_id;

CREATE TABLE scopes (
  key INTEGER PRIMARY KEY, language INTEGER NOT NULL, corpus_id TEXT NOT NULL,
  dialect TEXT NOT NULL, first_key INTEGER NOT NULL, last_key INTEGER NOT NULL,
  UNIQUE (language, corpus_id, dialect)
);
INSERT INTO scopes (language, corpus_id, dialect, first_key, last_key)
SELECT l.key, t.corpus_id, t.dialect, MIN(t.key), MAX(t.last_key)
FROM texts t JOIN languages l USING (language_id)
GROUP BY 1, 2, 3 ORDER BY 1, 2, 3;

UPDATE texts SET scope = (
  SELECT s.key FROM scopes s JOIN languages l ON l.key = s.language
  WHERE l.language_id = texts.language_id AND s.corpus_id = texts.corpus_id
    AND s.dialect = texts.dialect
);
CREATE UNIQUE INDEX texts_id ON texts(id);
"""

_HEADWORDS = f"""
-- The most common words come first, so results read in key order are also ranked.
CREATE TEMP TABLE attested AS
SELECT DENSE_RANK() OVER (ORDER BY language, uses DESC, headword) AS headword_key, *
FROM (
  SELECT *, SUM(source <> {SENTENCE_SOURCE}) OVER (PARTITION BY language, headword) AS uses
  FROM (
  SELECT c.language, COALESCE(r.normalized, r.surface) AS headword, s.key AS sentence,
         s.scope, r.surface AS display, {TOKEN_SOURCE} AS source,
         r.has_word * 2 AS level, r.key AS owner
  FROM token_data r JOIN sentence_data s ON s.key = r.key >> {CHILD_BITS}
  JOIN scopes c ON c.key = s.scope
  UNION ALL
  SELECT c.language, COALESCE(r.normalized, r.text), s.key, s.scope, r.text, {TIER_SOURCE},
         r.level, {_child("r.owner")}
  FROM form_data r JOIN sentence_data s ON s.key = r.key >> {CHILD_BITS}
  JOIN scopes c ON c.key = s.scope WHERE r.level > 1
  UNION ALL
  SELECT c.language, COALESCE(r.normalized, r.text), s.key, s.scope, r.text, {SENTENCE_SOURCE},
         NULL, NULL
  FROM form_data r JOIN sentence_data s ON s.key = r.key >> {CHILD_BITS}
  JOIN scopes c ON c.key = s.scope
  WHERE r.level = 1 AND one_word(COALESCE(r.normalized, r.text))
)
WHERE headword <> ''
);

CREATE TABLE headwords (
  key INTEGER PRIMARY KEY, language INTEGER NOT NULL, headword TEXT NOT NULL
);
INSERT INTO headwords SELECT headword_key, language, headword FROM attested GROUP BY headword_key;
CREATE UNIQUE INDEX headwords_lookup ON headwords(language, headword);
UPDATE languages SET first_headword = h.first, last_headword = h.last
FROM (SELECT language, MIN(key) AS first, MAX(key) AS last FROM headwords GROUP BY language) h
WHERE h.language = languages.key;

-- Counts of each spelling in each language, corpus, and dialect.
CREATE TABLE headword_forms (
  headword INTEGER, scope INTEGER, display TEXT, occurrences INTEGER, tokens INTEGER,
  PRIMARY KEY (headword, scope, display)
) WITHOUT ROWID;
INSERT INTO headword_forms
SELECT headword_key, scope, display, COUNT(*), SUM(source = {TOKEN_SOURCE})
FROM attested WHERE source <> {SENTENCE_SOURCE} GROUP BY 1, 2, 3;

-- Every sentence that contains a headword as a complete value, in result order.
CREATE TABLE headword_sentences (
  headword INTEGER, sentence INTEGER, scope INTEGER, source INTEGER,
  PRIMARY KEY (headword, sentence)
) WITHOUT ROWID;
INSERT INTO headword_sentences
SELECT headword_key, sentence, scope, SUM(DISTINCT source) FROM attested GROUP BY 1, 2;

-- Translations and pronunciations belong to a headword when their W or M has that form or
-- token, or when their sentence is that one word, as in source dictionaries.
CREATE TEMP TABLE owners AS
SELECT level, owner, headword_key AS headword, scope, display, sentence
FROM attested WHERE level > 1
UNION ALL
SELECT 1, a.sentence << {CHILD_BITS}, a.headword_key, a.scope, a.display, a.sentence
FROM attested a CROSS JOIN sentence_data s ON s.key = a.sentence
WHERE a.source = {TOKEN_SOURCE} AND s.token_count = 1;
CREATE INDEX owners_lookup ON owners(level, owner);
DROP TABLE attested;
"""

# Everything a dictionary entry shows is stored next to its headword, so a page of entries
# does not read the corpus.
_ENTRIES = f"""
CREATE TEMP TABLE translated AS
SELECT o.headword, a.xml_lang, COALESCE(tr.normalized, tr.text) AS value, o.scope, o.display,
       o.sentence, tr.key, tr.level, tr.text
FROM translation_data tr
CROSS JOIN annotations a ON a.key = tr.annotation
CROSS JOIN owners o
  ON o.level = tr.level AND o.owner = (tr.key & ~{CHILD_MASK} | tr.owner);

CREATE TABLE headword_glosses (
  headword INTEGER, xml_lang TEXT, value TEXT, scope INTEGER, display TEXT,
  occurrences INTEGER, glosses INTEGER, sentence INTEGER, next_sentence INTEGER, text TEXT,
  PRIMARY KEY (headword, xml_lang, value, scope, display)
) WITHOUT ROWID;
INSERT INTO headword_glosses
SELECT headword, xml_lang, value, scope, display, COUNT(*), SUM(level > 1), MIN(sentence),
       MIN(CASE WHEN place = 2 THEN sentence END),
       MIN(CASE WHEN key = first_key THEN text END)
FROM (
  SELECT *, DENSE_RANK() OVER matching AS place, FIRST_VALUE(key) OVER (
    PARTITION BY headword, xml_lang, value, scope, display ORDER BY key
  ) AS first_key
  FROM translated WHERE value <> ''
  WINDOW matching AS (
    PARTITION BY headword, xml_lang, value, scope, display ORDER BY sentence
  )
)
GROUP BY 1, 2, 3, 4, 5;

-- Senses are numbered within each corpus and language, so the first sense of every
-- dictionary can come before any second sense.
CREATE TABLE headword_definitions (
  headword INTEGER, sense INTEGER, scope INTEGER, xml_lang TEXT, text TEXT,
  PRIMARY KEY (headword, sense, scope, xml_lang)
) WITHOUT ROWID;
INSERT INTO headword_definitions
SELECT headword, sense, scope, xml_lang, text
FROM (
  SELECT d.*, ROW_NUMBER() OVER (
    PARTITION BY d.headword, c.corpus_id, d.xml_lang ORDER BY d.first_key
  ) AS sense
  FROM (
    SELECT headword, scope, xml_lang, text, MIN(key) AS first_key
    FROM translated WHERE level = 1 AND text <> '' GROUP BY 1, 2, 3, 4
  ) d JOIN scopes c ON c.key = d.scope
)
WHERE sense <= {SENSE_LIMIT};
DROP TABLE translated;

CREATE TABLE headword_pronunciations (
  headword INTEGER, scope INTEGER, text TEXT, occurrences INTEGER,
  PRIMARY KEY (headword, scope, text)
) WITHOUT ROWID;
INSERT INTO headword_pronunciations
SELECT o.headword, o.scope, r.text, COUNT(DISTINCT r.key)
FROM phonology_data r
CROSS JOIN owners o
  ON o.level = r.level AND o.owner = (r.key & ~{CHILD_MASK} | r.owner)
WHERE r.text <> '' GROUP BY 1, 2, 3;
DROP TABLE owners;
"""


def create_storage(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(path)
    connection.execute("PRAGMA journal_mode=OFF")
    connection.execute("PRAGMA synchronous=OFF")
    connection.execute("PRAGMA cache_size=-262144")
    # A new database has no statistics, so SQLite would prefer a temporary index over a
    # sentence's key range. Joins below also use CROSS JOIN to keep their written order.
    connection.execute("PRAGMA automatic_index=OFF")
    connection.executescript(STORAGE)
    return connection


def add_scopes(connection: sqlite3.Connection) -> None:
    connection.executescript(_SCOPES)


def add_search(connection: sqlite3.Connection, database: str) -> None:
    """Build lookup tables and substring indexes from ingested rows and search text."""
    connection.executescript("CREATE UNIQUE INDEX sentence_id ON sentence_data(hash);" + _views())
    connection.create_function("one_word", 1, _one_word, deterministic=True)
    connection.executescript(_HEADWORDS)
    connection.executescript(_ENTRIES)
    languages = [
        str(row[0])
        for row in connection.execute(
            f"SELECT xml_lang FROM {database}.translation_text "
            "UNION SELECT xml_lang FROM headword_glosses"
        )
    ]
    # Column names cannot be arbitrary xml:lang values, so the read model maps them.
    connection.execute(
        "CREATE TABLE search_languages (xml_lang TEXT PRIMARY KEY, name TEXT) WITHOUT ROWID"
    )
    names = {xml_lang: f"l{index}" for index, xml_lang in enumerate(languages)}
    connection.executemany("INSERT INTO search_languages VALUES (?, ?)", names.items())

    _search_index(
        connection,
        "formosan",
        ["text"],
        connection.execute(f"SELECT key, text, grams FROM {database}.formosan_text ORDER BY key"),
    )
    _search_index(
        connection,
        "translation",
        list(names.values()),
        _by_language(
            connection.execute(
                f"SELECT key, xml_lang, text, grams FROM {database}.translation_text ORDER BY key"
            ),
            languages,
        ),
    )
    _search_index(
        connection,
        "gloss",
        list(names.values()),
        _by_language(
            (
                (key, xml_lang, text, gram_tokens(text))
                for (key, xml_lang), rows in groupby(
                    connection.execute(
                        "SELECT DISTINCT headword, xml_lang, value FROM headword_glosses "
                        "ORDER BY headword, xml_lang, value"
                    ),
                    key=lambda row: (row[0], row[1]),
                )
                for text in [bounded_values(row[2] for row in rows)]
            ),
            languages,
        ),
    )
    connection.execute(_fts("headword_search", ["text"], trigrams=True))
    connection.execute(
        "INSERT INTO headword_search(rowid, text) "
        "SELECT key, char(31) || headword || char(31) FROM headwords"
    )
    _optimize(connection, "headword_search")


def _one_word(value: str) -> bool:
    return not any(character.isspace() for character in value)


def _by_language(
    rows: Iterable[tuple[int, str, str, str]], languages: list[str]
) -> Iterator[tuple[object, ...]]:
    """Pivot one row per key and language into (key, text per language, grams per language)."""
    for key, group in groupby(rows, key=lambda row: row[0]):
        values = {xml_lang: (text, grams) for _, xml_lang, text, grams in group}
        yield (
            key,
            *(values.get(language, (None, None))[0] for language in languages),
            *(values.get(language, (None, None))[1] for language in languages),
        )


def _fts(name: str, columns: list[str], *, trigrams: bool) -> str:
    # Contentless indexes store only postings. Grams need no positions, so they are small.
    options = (
        "detail=full, tokenize='trigram case_sensitive 1'"
        if trigrams
        else "detail=column, tokenize='ascii'"
    )
    return (
        f"CREATE VIRTUAL TABLE {name} USING fts5("
        f"{', '.join(columns)}, content='', columnsize=0, {options})"
    )


def _search_index(
    connection: sqlite3.Connection,
    name: str,
    columns: list[str],
    rows: Iterable[tuple[object, ...]],
) -> None:
    for kind in ("search", "grams"):
        connection.execute(_fts(f"{name}_{kind}", columns, trigrams=kind == "search"))
    width = len(columns)
    marks = ", ".join("?" * (width + 1))
    fields = ", ".join(columns)
    pending: list[tuple[object, ...]] = []

    def write() -> None:
        connection.executemany(
            f"INSERT INTO {name}_search(rowid, {fields}) VALUES ({marks})",
            [row[: width + 1] for row in pending],
        )
        connection.executemany(
            f"INSERT INTO {name}_grams(rowid, {fields}) VALUES ({marks})",
            [(row[0], *row[width + 1 :]) for row in pending],
        )
        pending.clear()

    for row in rows:
        pending.append(row)
        if len(pending) == 10_000:
            write()
    write()
    _optimize(connection, f"{name}_search")
    _optimize(connection, f"{name}_grams")


def _optimize(connection: sqlite3.Connection, table: str) -> None:
    """Merge the index into one segment so each query reads one posting list per term."""
    connection.execute(f"INSERT INTO {table}({table}) VALUES ('optimize')")


def add_publication_metadata(
    connection: sqlite3.Connection,
    documents: Mapping[str, object],
) -> None:
    """Embed non-circular release metadata used by the live API."""
    connection.execute(
        "CREATE TABLE publication_metadata "
        "(key TEXT PRIMARY KEY NOT NULL, value_json TEXT NOT NULL)"
    )
    connection.executemany(
        "INSERT INTO publication_metadata (key, value_json) VALUES (?, ?)",
        [
            (
                key,
                json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
            )
            for key, value in sorted(documents.items())
        ],
    )
