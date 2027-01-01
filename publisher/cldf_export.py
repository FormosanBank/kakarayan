"""Conservative CLDF Generic package using standard Example and Language tables."""

from __future__ import annotations

import csv
import json
import os
import shutil
import sqlite3
import sys
import tempfile
from collections.abc import Iterator
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from pycldf import Generic

from api.layout import child_range
from api.release import open_release
from publisher.archive import directory_entries, write_zip

_METADATA = "Generic-metadata.json"
_LANGUAGES = "languages.csv"
_EXAMPLES = "examples.csv"


def _language_rows(connection: sqlite3.Connection) -> list[dict[str, object]]:
    metadata = json.loads(
        connection.execute(
            "SELECT value_json FROM publication_metadata WHERE key = 'languages'"
        ).fetchone()[0]
    )
    present = {row[0] for row in connection.execute("SELECT DISTINCT language_id FROM texts")}
    return [
        {
            "ID": item["id"],
            "Name": item["name"],
            "Glottocode": item.get("glottocode") or None,
            "ISO639P3code": item.get("iso639_3") or None,
        }
        for item in metadata
        if item["id"] in present
    ]


def _examples(
    connection: sqlite3.Connection,
    stats: dict[str, int],
) -> Iterator[dict[str, object]]:
    """Stream examples so a full release does not reside in Python memory."""
    for row in connection.execute(
        """
        SELECT key, sentence_id, language_id, source_path, source_xml_id,
               COALESCE(standard_form, original_form, '') AS primary_text
        FROM sentence_view ORDER BY key
        """
    ):
        keys = child_range(row["key"])
        words = [
            item[0]
            for item in connection.execute(
                "SELECT surface FROM token_data WHERE key BETWEEN ? AND ? ORDER BY key", keys
            )
        ]
        translations = [
            item[0]
            for item in connection.execute(
                "SELECT text FROM translation_data "
                "WHERE key BETWEEN ? AND ? AND level = 1 ORDER BY key",
                keys,
            )
        ]
        primary_text = row["primary_text"] or " ".join(words)
        if not primary_text:
            stats["excluded"] += 1
            continue
        stats["examples"] += 1
        yield {
            "ID": row["sentence_id"],
            "Language_ID": row["language_id"],
            "Primary_Text": primary_text,
            "Analyzed_Word": words or None,
            "Translated_Text": " | ".join(translations) or None,
            "Comment": (
                f"FormosanBank source {row['source_path']}"
                + (f"#{row['source_xml_id']}" if row["source_xml_id"] else "")
            ),
        }


def _validate_part(directory: Path) -> None:
    """Validate source fields larger than Python's conservative CSV default."""
    previous_limit = csv.field_size_limit(sys.maxsize)
    try:
        if not Generic.from_metadata(directory / _METADATA).validate():
            raise ValueError("Generated CLDF package did not validate")
    finally:
        csv.field_size_limit(previous_limit)


def validate_cldf(directory: Path, *, part_bytes: int = 32 * 1024 * 1024) -> None:
    """Validate a package, in parts when one core would hold up the rest of the release.

    Every rule concerns one example and the small language table, except that example IDs are
    unique. That one is checked here, while the examples are divided.
    """
    examples = directory / _EXAMPLES
    if examples.stat().st_size <= part_bytes:
        _validate_part(directory)
        return
    previous_limit = csv.field_size_limit(sys.maxsize)
    try:
        with (
            tempfile.TemporaryDirectory(prefix="kakarayan-cldf-parts-") as temporary_name,
            examples.open(encoding="utf-8", newline="") as source,
        ):
            rows = csv.reader(source)
            header = next(rows)
            identifier = header.index("ID")
            seen: set[str] = set()
            parts: list[Path] = []
            row = next(rows, None)
            while row is not None:
                part = Path(temporary_name) / str(len(parts))
                part.mkdir()
                parts.append(part)
                for name in (_METADATA, _LANGUAGES):
                    shutil.copyfile(directory / name, part / name)
                with (part / _EXAMPLES).open("w", encoding="utf-8", newline="") as output:
                    writer = csv.writer(output)
                    writer.writerow(header)
                    while row is not None and output.tell() < part_bytes:
                        if row[identifier] in seen:
                            raise ValueError(f"Duplicate CLDF example ID {row[identifier]}")
                        seen.add(row[identifier])
                        writer.writerow(row)
                        row = next(rows, None)
            with ProcessPoolExecutor(os.cpu_count()) as pool:
                list(pool.map(_validate_part, parts))
    finally:
        csv.field_size_limit(previous_limit)


def write_cldf_package(
    database: Path,
    path: Path,
    *,
    release_id: str,
    source_commit: str,
    rights: dict[str, object],
) -> dict[str, int]:
    with tempfile.TemporaryDirectory(prefix="kakarayan-cldf-") as temporary_name:
        directory = Path(temporary_name)
        dataset = Generic.in_dir(directory)
        dataset.add_component("LanguageTable")
        dataset.add_component("ExampleTable")
        dataset.properties.update(
            {
                "dc:title": "Kakarayan FormosanBank example corpus projection",
                "dc:description": (
                    "A conservative CLDF Generic projection. Canonical FormosanBank XML "
                    "remains authoritative."
                ),
                "dc:identifier": release_id,
                "prov:wasDerivedFrom": (
                    f"https://github.com/FormosanBank/FormosanBank/commit/{source_commit}"
                ),
            }
        )
        with open_release(database) as connection:
            languages = _language_rows(connection)
            stats = {"examples": 0, "excluded": 0}
            dataset.write(
                LanguageTable=languages,
                ExampleTable=_examples(connection, stats),
            )
        validate_cldf(directory)
        (directory / "README.txt").write_text(
            "Kakarayan CLDF Generic projection\n\n"
            f"Release: {release_id}\n"
            f"FormosanBank source commit: {source_commit}\n"
            "ExampleTable contains sentence examples. It is not presented as a lexical "
            "wordlist or grammar dataset. Source paths are retained in Comment. Use "
            "canonical XML for archival and lossless work.\n"
            f"Sentences excluded because no source text could be represented: "
            f"{stats['excluded']}\n",
            encoding="utf-8",
        )
        (directory / "rights.json").write_text(
            json.dumps(rights, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        write_zip(path, directory_entries(directory))
    return {
        "languages": len(languages),
        "examples": stats["examples"],
        "excluded_without_source_text": stats["excluded"],
    }
