"""Prepared relational, hierarchical, spreadsheet, and text exports."""

from __future__ import annotations

import csv
import json
import sqlite3
import tempfile
from collections.abc import Iterator
from itertools import chain
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from api.layout import CHILD_BITS, INTEGER_COLUMNS, REAL_COLUMNS, TABLE_COLUMNS, child_range
from api.lookup import children
from publisher import SCHEMA_VERSION
from publisher.archive import directory_entries, write_zip
from publisher.release_db import open_release

_BATCH_SIZE = 50_000
_HIERARCHY_BATCH_SIZE = 500


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _arrow_schema(table: str, release_id: str) -> pa.Schema:
    fields = []
    for column in TABLE_COLUMNS[table]:
        kind: pa.DataType
        if column in INTEGER_COLUMNS:
            kind = pa.int64()
        elif column in REAL_COLUMNS:
            kind = pa.float64()
        else:
            kind = pa.string()
        fields.append(pa.field(column, kind, nullable=True))
    return pa.schema(
        fields,
        metadata={
            b"kakarayan_schema_version": SCHEMA_VERSION.encode(),
            b"kakarayan_release_id": release_id.encode(),
            b"source_representation": b"FormosanBank canonical XML",
        },
    )


def write_parquet(database: Path, output: Path, release_id: str) -> dict[str, object]:
    output.mkdir(parents=True, exist_ok=True)
    schemas: dict[str, object] = {}
    with open_release(database) as connection:
        for table, columns in TABLE_COLUMNS.items():
            schema = _arrow_schema(table, release_id)
            path = output / f"{table}.parquet"
            with pq.ParquetWriter(
                path,
                schema,
                compression="zstd",
                use_dictionary=True,
                version="2.6",
                write_statistics=True,
            ) as writer:
                cursor = connection.execute(
                    f'SELECT {", ".join(columns)} FROM "{table}" ORDER BY key'
                )
                while rows := cursor.fetchmany(_BATCH_SIZE):
                    arrays = [
                        pa.array([row[index] for row in rows], type=field.type)
                        for index, field in enumerate(schema)
                    ]
                    writer.write_batch(
                        pa.RecordBatch.from_arrays(arrays, schema=schema),
                        row_group_size=_BATCH_SIZE,
                    )
            schemas[table] = {
                "path": f"{table}.parquet",
                "fields": [
                    {
                        "name": field.name,
                        "type": str(field.type),
                        "nullable": field.nullable,
                    }
                    for field in schema
                ],
                "compression": "zstd",
                "row_group_size": _BATCH_SIZE,
            }
    return schemas


_TIER_TABLES = ("forms", "phonology", "translations", "audio")


def _batch_rows(
    connection: sqlite3.Connection, table: str, keys: tuple[int, int]
) -> Iterator[dict[str, Any]]:
    """Read one table's rows for consecutive sentences, in document order."""
    columns = ", ".join(f'"{column}"' for column in TABLE_COLUMNS[table])
    for row in connection.execute(
        f"SELECT {columns} FROM {table} WHERE key BETWEEN ? AND ? ORDER BY key", keys
    ):
        yield dict(row)


def _sentence_records(connection: sqlite3.Connection) -> Iterator[dict[str, Any]]:
    """Yield nested sentences by language, corpus, source path, and XML position."""
    cursor = connection.execute("SELECT * FROM sentence_view ORDER BY key")
    while sentence_rows := cursor.fetchmany(_HIERARCHY_BATCH_SIZE):
        sentences = [dict(row) for row in sentence_rows]
        keys = (
            child_range(sentences[0]["key"])[0],
            child_range(sentences[-1]["key"])[1],
        )
        records: dict[str, dict[str, Any]] = {}
        for sentence in sentences:
            del sentence["key"]
            sentence.update(tokens=[], words=[], tiers={table: [] for table in _TIER_TABLES})
            records[sentence["sentence_id"]] = sentence
        for token in _batch_rows(connection, "tokens", keys):
            records[token["sentence_id"]]["tokens"].append(token)
        for table in ("words", "morphemes"):
            for item in _batch_rows(connection, table, keys):
                records[item["parent_id"]][table].append(item)
                item["tiers"] = {tier: [] for tier in _TIER_TABLES}
                if table == "words":
                    item["morphemes"] = []
                records[item["id"]] = item
        for table in _TIER_TABLES:
            for item in _batch_rows(connection, table, keys):
                # Text-owned audio between two texts is not part of any sentence.
                if item["owner_id"] in records:
                    records[item["owner_id"]]["tiers"][table].append(item)
        yield from sentences


def write_hierarchical_jsonl(
    database: Path,
    output: Path,
    release_id: str,
    *,
    rows_per_part: int = 20_000,
    package_metadata: list[tuple[str, Path]] | None = None,
) -> dict[str, object]:
    output.mkdir(parents=True, exist_ok=True)
    partitions: list[dict[str, object]] = []
    with tempfile.TemporaryDirectory(prefix="kakarayan-jsonl-") as temporary_name:
        temporary = Path(temporary_name)
        scope: tuple[str, str] | None = None
        stream: Any = None
        part = 0
        part_rows = 0
        scope_rows = 0

        def close_stream() -> None:
            nonlocal stream
            if stream is not None:
                stream.close()
                stream = None

        def package_scope() -> None:
            nonlocal part, part_rows, scope_rows
            close_stream()
            if scope is None:
                return
            language_id, corpus_id = scope
            zip_path = output / f"{language_id}--{corpus_id}.zip"
            write_zip(
                zip_path,
                chain(directory_entries(temporary), package_metadata or []),
            )
            partitions.append(
                {
                    "path": f"jsonl/{zip_path.name}",
                    "language_id": language_id,
                    "corpus_id": corpus_id,
                    "records": scope_rows,
                    "parts": part + int(part_rows > 0),
                    "bytes": zip_path.stat().st_size,
                }
            )
            for candidate in temporary.iterdir():
                candidate.unlink()
            part = 0
            part_rows = 0
            scope_rows = 0

        with open_release(database) as connection:
            for sentence in _sentence_records(connection):
                next_scope = (sentence["language_id"], sentence["corpus_id"])
                if next_scope != scope:
                    package_scope()
                    scope = next_scope
                if stream is None or part_rows >= rows_per_part:
                    close_stream()
                    if part_rows:
                        part += 1
                    part_rows = 0
                    stream = (temporary / f"part-{part:04d}.jsonl").open(
                        "w",
                        encoding="utf-8",
                        newline="\n",
                    )
                stream.write(_json(sentence) + "\n")
                part_rows += 1
                scope_rows += 1
            package_scope()
    return {
        "release_id": release_id,
        "record_unit": "hierarchical sentence",
        "rows_per_part": rows_per_part,
        "partitions": partitions,
    }


def write_plain_text(database: Path, output: Path) -> None:
    output.mkdir(parents=True, exist_ok=True)
    sentence_query = f"""
        SELECT sentence_id, language_id, corpus_id, source_path, source_ordinal,
               COALESCE(standard_form, original_form, '') AS source_form,
               COALESCE((
                 SELECT group_concat(text, ' | ')
                 FROM (
                   SELECT r.text FROM translation_data r
                   WHERE {children("r", "sv.key")} AND r.level = 1 ORDER BY r.key
                 )
               ), '') AS translation,
               COALESCE((
                 SELECT group_concat(surface, ' ')
                 FROM (
                   SELECT r.surface FROM token_data r
                   WHERE {children("r", "sv.key")} ORDER BY r.key
                 )
               ), '') AS tokens
        FROM sentence_view sv ORDER BY sv.key
    """
    with (
        open_release(database) as connection,
        (output / "sentences.txt").open("w", encoding="utf-8", newline="\n") as source,
        (output / "parallel.tsv").open("w", encoding="utf-8", newline="") as parallel,
        (output / "interlinear.txt").open("w", encoding="utf-8", newline="\n") as interlinear,
    ):
        writer = csv.writer(parallel, delimiter="\t", lineterminator="\n")
        writer.writerow(
            [
                "sentence_id",
                "language_id",
                "corpus_id",
                "source_path",
                "source_ordinal",
                "source_form",
                "translation",
            ]
        )
        rows = connection.execute(sentence_query)
        for row in rows:
            source.write(f"{row['source_form']}\n")
            writer.writerow(row[:-1])
            interlinear.write(
                f"\\id {row['sentence_id']}\n"
                f"\\tx {row['source_form']}\n"
                f"\\mb {row['tokens']}\n"
                f"\\ft {row['translation']}\n\n"
            )


def write_audio_manifest(database: Path, output: Path) -> None:
    columns = ", ".join(f'a."{column}"' for column in TABLE_COLUMNS["audio"])
    query = f"""
        SELECT {columns}, t.id AS text_id,
               'sentence_' || lower(hex(s.hash)) AS sentence_id,
               t.corpus_id, t.language_id, t.dialect, t.source_path
        FROM audio a
        LEFT JOIN sentence_data s ON s.key = a.key >> {CHILD_BITS}
        JOIN texts t ON t.key = COALESCE(s.text_key, a.key >> {CHILD_BITS})
        ORDER BY a.key
    """
    with (
        open_release(database) as connection,
        output.open(
            "w",
            encoding="utf-8",
            newline="",
        ) as stream,
    ):
        cursor = connection.execute(query)
        writer = csv.writer(stream, delimiter="\t", lineterminator="\n")
        writer.writerow(item[0] for item in cursor.description)
        for row in cursor:
            writer.writerow([r"\N" if value is None else value for value in row])


def data_dictionary() -> dict[str, object]:
    return {
        "schema_version": SCHEMA_VERSION,
        "null_representation": {
            "csv_tsv": r"\N",
            "json": None,
            "sqlite": "NULL",
        },
        "csv_tsv_escaping": (
            "A source string beginning with backslash gains one leading backslash; "
            "remove it when decoding. Only a single backslash followed by N represents null."
        ),
        "tables": {
            table: [
                {
                    "name": column,
                    "logical_type": (
                        "integer"
                        if column in INTEGER_COLUMNS
                        else "number"
                        if column in REAL_COLUMNS
                        else "string"
                    ),
                }
                for column in columns
            ]
            for table, columns in TABLE_COLUMNS.items()
        },
        "tier_ownership": {
            "sentence": "A translation with owner_type=sentence applies only to owner_id sentence.",
            "word": "A translation with owner_type=word applies only to owner_id word.",
            "morpheme": (
                "A translation with owner_type=morpheme applies only to owner_id morpheme."
            ),
            "joins": (
                "Join translations on both owner_type and owner_id. "
                "Never infer ownership from row order."
            ),
        },
    }
