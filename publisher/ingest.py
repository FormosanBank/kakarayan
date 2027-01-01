"""Parse canonical XML in parallel and assemble it into the read model and CSV tables."""

from __future__ import annotations

import csv
import json
import os
import shutil
import sqlite3
from collections import defaultdict
from collections.abc import Iterator
from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any

from api.layout import (
    ALTERNATE,
    AUDIO,
    CHILD_BITS,
    CHILD_MASK,
    ORIGINAL,
    OTHER_FORM,
    PHONOLOGY,
    STANDARD,
    TABLE_COLUMNS,
    TRANSLATION,
    UNCLEAR,
    WORDS,
    bounded_values,
    gram_tokens,
)
from publisher.audio_sources import AudioSources
from publisher.read_model import STORAGE, add_scopes, create_storage
from publisher.tables import delimited_cell
from publisher.xml_records import Projection, SourceError, project_xml, text_language

# The split affects where SQLite places pages, so it must not follow the machine's CPU count:
# two builds of one commit have to produce the same bytes.
_SHARDS = 48

_FORM_TIERS = {"standard": STANDARD, "original": ORIGINAL, "alternate": ALTERNATE}
_ANNOTATION = ("kind", "xml_lang", "version", "notes", "attributes_json", "inline_markup_json")

_SEARCH_TEXT = """
CREATE TABLE {schema}formosan_text (key INTEGER PRIMARY KEY, text TEXT, grams TEXT);
CREATE TABLE {schema}translation_text (
  key INTEGER, xml_lang TEXT, text TEXT, grams TEXT, PRIMARY KEY (key, xml_lang)
) WITHOUT ROWID;
"""


@dataclass(frozen=True)
class Shard:
    database: Path
    tables: Path
    sentence_keys: int
    warnings: tuple[str, ...]


def release_order(paths: list[Path], repo: Path) -> list[Path]:
    """Order sources as results are ordered, so one language or corpus is one key range."""
    return sorted(
        paths, key=lambda path: (text_language(path, repo), path.relative_to(repo).as_posix())
    )


def _shard_paths(paths: list[Path], count: int) -> Iterator[list[Path]]:
    """Split consecutive sources into groups of similar size."""
    sizes = [path.stat().st_size for path in paths]
    limit = sum(sizes) / count
    group: list[Path] = []
    filled = 0
    for path, size in zip(paths, sizes, strict=True):
        group.append(path)
        filled += size
        if filled >= limit:
            yield group
            group, filled = [], 0
    if group:
        yield group


def _hash(identifier: object) -> bytes:
    return bytes.fromhex(str(identifier).rpartition("_")[2])


def _unless(value: object, default: object) -> object:
    return None if value == default else value


def _metadata(row: dict[str, object]) -> object:
    return _unless(
        row["metadata_json"],
        json.dumps({"id": row["xml_id"]}, ensure_ascii=False, separators=(",", ":")),
    )


def _audio_attributes(row: dict[str, object]) -> object:
    derived = {
        "end": row["end_raw"],
        "file": row["file"],
        "source": row["source"],
        "start": row["start_raw"],
        "url": row["url"],
    }
    return _unless(
        row["attributes_json"],
        json.dumps(
            {name: value for name, value in derived.items() if value},
            ensure_ascii=False,
            separators=(",", ":"),
        ),
    )


class _ShardWriter:
    """Assign integer keys to one shard's records, relative to its first sentence key."""

    def __init__(self, directory: Path) -> None:
        self.connection = sqlite3.connect(directory / "shard.sqlite")
        self.connection.execute("PRAGMA journal_mode=OFF")
        self.connection.execute("PRAGMA synchronous=OFF")
        self.connection.executescript(STORAGE + _SEARCH_TEXT.format(schema=""))
        self.annotations: dict[tuple[object, ...], int] = {}
        self.next_key = 0

    def add(self, projection: Projection) -> None:
        rows = projection.rows
        text = rows["texts"][0]
        text_key = self.next_key
        self.next_key += 1 + len(rows["sentences"])
        # Each owner maps to its level, its sentence key, and its ordinal in that sentence.
        owners: dict[object, tuple[int, int, int]] = {text["id"]: (0, text_key, 0)}
        for offset, row in enumerate(rows["sentences"], 1):
            owners[row["id"]] = (1, text_key + offset, 0)
        for row in rows["words"]:
            owners[row["id"]] = (2, owners[row["parent_id"]][1], int(str(row["position"])))
        morphemes: defaultdict[int, int] = defaultdict(int)
        for row in rows["morphemes"]:
            sentence = owners[row["parent_id"]][1]
            owners[row["id"]] = (3, sentence, morphemes[sentence])
            morphemes[sentence] += 1
        if len(owners) != 1 + sum(len(rows[t]) for t in ("sentences", "words", "morphemes")):
            raise SourceError(f"Records share an identifier in {projection.source_path}")

        tiers: defaultdict[object, int] = defaultdict(int)
        evidence: defaultdict[int, int] = defaultdict(int)
        audio: defaultdict[int, int] = defaultdict(int)
        formosan: defaultdict[int, dict[str, None]] = defaultdict(dict)
        translated: defaultdict[tuple[int, str], dict[str, None]] = defaultdict(dict)
        stored: dict[str, list[tuple[object, ...]]] = {}
        for table in ("forms", "phonology", "translations", "audio"):
            ordinals: defaultdict[int, int] = defaultdict(int)
            stored[table] = []
            for row in rows[table]:
                level, sentence, owner = owners[row["owner_id"]]
                key = self._child(sentence, ordinals[sentence], projection)
                ordinals[sentence] += 1
                head = (key, _hash(row["id"]), level, owner, row["position"])
                if table == "audio":
                    bits = AUDIO
                    audio[sentence] += 1
                    stored[table].append(
                        (
                            *head,
                            *(row[column] for column in TABLE_COLUMNS["audio"][4:-1]),
                            _audio_attributes(row),
                        )
                    )
                else:
                    unclear = int(bool(row["unclear"]))
                    bits = UNCLEAR * unclear
                    values = (*head, unclear, self._annotation(row), row["text"])
                    if table == "phonology":
                        bits |= PHONOLOGY
                        stored[table].append(values)
                    else:
                        normalized = str(row["normalized"])
                        stored[table].append((*values, _unless(normalized, row["text"])))
                        if table == "forms":
                            bits |= _FORM_TIERS.get(str(row["kind"]), OTHER_FORM)
                            if normalized:
                                formosan[sentence][normalized] = None
                        else:
                            bits |= TRANSLATION
                            if normalized:
                                translated[sentence, str(row["xml_lang"])][normalized] = None
                tiers[row["owner_id"]] |= bits
                evidence[sentence] |= bits

        tokens = []
        for row in rows["tokens"]:
            sentence = owners[row["sentence_id"]][1]
            normalized = str(row["normalized"])
            if normalized:
                formosan[sentence][normalized] = None
            tokens.append(
                (
                    self._child(sentence, int(str(row["position"])), projection),
                    _hash(row["id"]),
                    int(row["word_id"] is not None),
                    row["surface"],
                    _unless(normalized, row["surface"]),
                )
            )
        words = []
        for row in rows["words"]:
            _, sentence, ordinal = owners[row["id"]]
            evidence[sentence] |= WORDS
            words.append(
                (
                    self._child(sentence, ordinal, projection),
                    _hash(row["id"]),
                    tiers[row["id"]],
                    row["xml_id"],
                    row["class"],
                    row["sclass"],
                    _metadata(row),
                )
            )

        self._insert(
            "texts",
            [
                (
                    text_key,
                    *(text[column] for column in TABLE_COLUMNS["texts"]),
                    self.next_key - 1,
                    None,
                )
            ],
        )
        self._insert(
            "sentence_data",
            [
                (
                    text_key + offset,
                    _hash(row["id"]),
                    text_key,
                    None,
                    tiers[row["id"]],
                    evidence[text_key + offset],
                    audio[text_key + offset],
                    row["token_count"],
                    row["xml_id"],
                    row["source"],
                    row["audio_url"],
                    _metadata(row),
                )
                for offset, row in enumerate(rows["sentences"], 1)
            ],
        )
        self._insert("word_data", words)
        self._insert(
            "morpheme_data",
            [
                (
                    self._child(owners[row["id"]][1], owners[row["id"]][2], projection),
                    _hash(row["id"]),
                    owners[row["parent_id"]][2],
                    row["position"],
                    tiers[row["id"]],
                    row["xml_id"],
                    row["class"],
                    row["sclass"],
                    _metadata(row),
                )
                for row in rows["morphemes"]
            ],
        )
        self._insert("token_data", tokens)
        self._insert("form_data", stored["forms"])
        self._insert("phonology_data", stored["phonology"])
        self._insert("translation_data", stored["translations"])
        self._insert("audio_data", stored["audio"])
        self._insert(
            "formosan_text",
            [
                (sentence, value, gram_tokens(value))
                for sentence, values in formosan.items()
                for value in [bounded_values(values)]
            ],
        )
        self._insert(
            "translation_text",
            [
                (sentence, xml_lang, value, gram_tokens(value))
                for (sentence, xml_lang), values in translated.items()
                for value in [bounded_values(values)]
            ],
        )

    def finish(self) -> None:
        self._insert("annotations", [(key, *values) for values, key in self.annotations.items()])
        self.connection.commit()
        self.connection.close()

    def _annotation(self, row: dict[str, object]) -> int:
        values = tuple(row.get(column, "") for column in _ANNOTATION)
        return self.annotations.setdefault(values, len(self.annotations) + 1)

    @staticmethod
    def _child(sentence: int, ordinal: int, projection: Projection) -> int:
        if ordinal > CHILD_MASK:
            raise SourceError(f"A sentence has too many records in {projection.source_path}")
        return sentence << CHILD_BITS | ordinal

    def _insert(self, table: str, rows: list[tuple[Any, ...]]) -> None:
        if rows:
            marks = ",".join("?" * len(rows[0]))
            self.connection.executemany(f"INSERT INTO {table} VALUES ({marks})", rows)


def _build_shard(
    job: tuple[int, list[Path]], repo: Path, audio_sources: AudioSources, root: Path
) -> Shard:
    number, paths = job
    directory = root / f"shard-{number:03d}"
    directory.mkdir()
    writer = _ShardWriter(directory)
    warnings: list[str] = []
    streams = {
        table: (directory / f"{table}.csv").open("w", encoding="utf-8", newline="")
        for table in TABLE_COLUMNS
    }
    try:
        writers = {table: csv.writer(stream) for table, stream in streams.items()}
        for path in paths:
            projection = project_xml(path, repo, audio_sources)
            writer.add(projection)
            for table, rows in projection.rows.items():
                columns = TABLE_COLUMNS[table]
                writers[table].writerows(
                    [delimited_cell(row.get(column)) for column in columns] for row in rows
                )
            warnings.extend(f"{projection.source_path}: {item}" for item in projection.warnings)
        writer.finish()
    finally:
        for stream in streams.values():
            stream.close()
    return Shard(directory / "shard.sqlite", directory, writer.next_key, tuple(warnings))


def _write_tables(shards: list[Shard], tables: Path) -> None:
    for table, columns in TABLE_COLUMNS.items():
        with (tables / f"{table}.csv").open("wb") as output:
            output.write((",".join(columns) + "\r\n").encode())
            for shard in shards:
                part = shard.tables / f"{table}.csv"
                with part.open("rb") as source:
                    shutil.copyfileobj(source, output, 1024 * 1024)
                part.unlink()


# Rarely read tables come last, and each table is written whole, so a lookup that misses the
# page cache reads neighbouring pages.
_MERGED_TABLES = (
    "sentence_data",
    "form_data",
    "translation_data",
    "token_data",
    "word_data",
    "morpheme_data",
    "phonology_data",
    "audio_data",
)


@contextmanager
def _attached(connection: sqlite3.Connection, shard: Shard) -> Iterator[None]:
    connection.execute("ATTACH ? AS shard", (str(shard.database),))
    try:
        yield
        connection.commit()
    finally:
        connection.execute("DETACH shard")


def _merge(connection: sqlite3.Connection, shards: list[Shard]) -> None:
    """Append shards in order, shifting their relative keys to release keys."""
    offsets = []
    first = 1
    for shard in shards:
        offsets.append(first)
        first += shard.sentence_keys
    ordered = list(zip(range(len(shards)), shards, offsets, strict=True))
    text_columns = ", ".join(f'"{column}"' for column in TABLE_COLUMNS["texts"])
    annotation_columns = ", ".join(_ANNOTATION)
    connection.execute(f"CREATE TEMP TABLE seen (shard, old, {annotation_columns})")
    connection.executescript(_SEARCH_TEXT.format(schema="search_source."))
    for number, shard, offset in ordered:
        with _attached(connection, shard):
            connection.execute(
                f"INSERT INTO main.texts SELECT key + ?1, {text_columns}, last_key + ?1, NULL "
                "FROM shard.texts",
                (offset,),
            )
            connection.execute(
                f"INSERT INTO seen SELECT ?, key, {annotation_columns} FROM shard.annotations",
                (number,),
            )
            connection.execute(
                "INSERT INTO search_source.formosan_text "
                "SELECT key + ?, text, grams FROM shard.formosan_text ORDER BY key",
                (offset,),
            )
            connection.execute(
                "INSERT INTO search_source.translation_text SELECT key + ?, xml_lang, text, "
                "grams FROM shard.translation_text ORDER BY key, xml_lang",
                (offset,),
            )
    add_scopes(connection)
    connection.executescript(
        f"""
        CREATE TEMP TABLE annotation_keys (
          shard INTEGER, old INTEGER, new INTEGER, PRIMARY KEY (shard, old)
        ) WITHOUT ROWID;
        INSERT INTO annotation_keys
        SELECT shard, old, DENSE_RANK() OVER (ORDER BY {annotation_columns}) FROM seen;
        INSERT INTO annotations
        SELECT k.new, {annotation_columns} FROM seen JOIN annotation_keys k USING (shard, old)
        GROUP BY k.new;
        DROP TABLE seen;
        """
    )
    for table in _MERGED_TABLES:
        offset_key = ":offset" if table == "sentence_data" else f"(:offset << {CHILD_BITS})"
        shifted = {
            "key": f"r.key + {offset_key}",
            "text_key": "r.text_key + :offset",
            "scope": "(SELECT scope FROM main.texts WHERE key = r.text_key + :offset)",
            "annotation": "(SELECT new FROM annotation_keys "
            "WHERE shard = :shard AND old = r.annotation)",
        }
        columns = [str(row[1]) for row in connection.execute(f"PRAGMA table_info({table})")]
        values = ", ".join(shifted.get(column, f'r."{column}"') for column in columns)
        for number, shard, offset in ordered:
            with _attached(connection, shard):
                connection.execute(
                    f"INSERT INTO main.{table} SELECT {values} FROM shard.{table} r ORDER BY r.key",
                    {"offset": offset, "shard": number},
                )
    connection.execute("DROP TABLE annotation_keys")


def ingest(
    paths: list[Path],
    repo: Path,
    audio_sources: AudioSources,
    *,
    database: Path,
    tables: Path,
    workspace: Path,
) -> tuple[sqlite3.Connection, tuple[str, ...]]:
    """Return the populated read model, with its search text attached as ``search_source``."""
    workers = os.cpu_count() or 1
    jobs = list(enumerate(_shard_paths(release_order(paths, repo), _SHARDS)))
    build = partial(_build_shard, repo=repo, audio_sources=audio_sources, root=workspace)
    if len(jobs) == 1:
        shards = [build(jobs[0])]
    else:
        with ProcessPoolExecutor(workers) as pool:
            shards = list(pool.map(build, jobs))
    _write_tables(shards, tables)
    connection = create_storage(database)
    connection.execute("ATTACH ? AS search_source", (str(workspace / "search.sqlite"),))
    _merge(connection, shards)
    return connection, tuple(warning for shard in shards for warning in shard.warnings)
