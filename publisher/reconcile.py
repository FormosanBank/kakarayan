"""Reconcile complete relational values and documented hierarchical projections."""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
import shutil
import tempfile
import zipfile
from collections.abc import Callable, Iterable, Mapping, Sequence
from functools import partial
from itertools import batched
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq

from api.layout import INTEGER_COLUMNS, REAL_COLUMNS, TABLE_COLUMNS
from api.release import open_release
from publisher.profiling import PARALLEL_BYTES, StageProfile
from publisher.verify_release import VerificationError, verify_release

_DELIMITED_FIELD_LIMIT = 64 * 1024 * 1024


class ReconciliationError(RuntimeError):
    """Raised when two generated representations disagree."""


def _require_equal(label: str, actual: object, expected: object) -> None:
    if actual != expected:
        raise ReconciliationError(f"{label} differs: expected {expected!r}, received {actual!r}")


Scan = tuple[int, str]  # row count and digest of every value in order
_BATCH_ROWS = 4096
_encode = json.JSONEncoder(ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode


def _integer(value: Any) -> int:
    return {"True": 1, "False": 0}[value] if value in ("True", "False") else int(value)


def _undelimited(value: str) -> str | None:
    """Undo the null marker and the escape that `delimited_cell` writes."""
    if value == r"\N":
        return None
    return value[1:] if value.startswith("\\\\") else value


def _scan(table: str, rows: Iterable[Sequence[Any]], *, delimited: bool = False) -> Scan:
    """Digest rows whose values are in the table's column order."""
    numbers = [
        (index, _integer if column in INTEGER_COLUMNS else float)
        for index, column in enumerate(TABLE_COLUMNS[table])
        if column in INTEGER_COLUMNS | REAL_COLUMNS
    ]
    digest = hashlib.sha256()
    count = 0
    # Batches have a fixed size, so equal rows give equal digests from every reader.
    for batch in batched(rows, _BATCH_ROWS, strict=False):
        values: list[list[Any]] = [
            [_undelimited(value) if value[:1] == "\\" else value for value in row]
            if delimited
            else list(row)
            for row in batch
        ]
        for row in values:
            for index, number in numbers:
                if row[index] is not None:
                    row[index] = number(row[index])
        count += len(values)
        digest.update(_encode(values).encode())
    return count, digest.hexdigest()


def _scan_database(database: Path, table: str) -> Scan:
    # The caller has just validated these exact bytes, including integrity and embedded
    # identity. Do not repeat the integrity pass here.
    columns = ", ".join(f'"{column}"' for column in TABLE_COLUMNS[table])
    with open_release(database) as connection:
        return _scan(
            table,
            connection.execute(f"SELECT {columns} FROM {table} ORDER BY key"),
        )


def _scan_csv(path: Path, table: str) -> Scan:
    name = f"{table}.csv"
    previous_limit = csv.field_size_limit()
    csv.field_size_limit(max(previous_limit, _DELIMITED_FIELD_LIMIT))
    try:
        with (
            zipfile.ZipFile(path) as archive,
            archive.open(name) as raw,
            io.TextIOWrapper(raw, encoding="utf-8", newline="") as stream,
        ):
            reader = csv.reader(stream)
            _require_equal(
                f"{path.name}:{name} header",
                tuple(next(reader, ())),
                TABLE_COLUMNS[table],
            )
            return _scan(table, reader, delimited=True)
    except KeyError as error:
        raise ReconciliationError(f"{path.name} has no {name}") from error
    except csv.Error as error:
        raise ReconciliationError(
            f"{path.name} has a delimited field above {_DELIMITED_FIELD_LIMIT} characters"
        ) from error
    finally:
        csv.field_size_limit(previous_limit)


def _scan_parquet(path: Path, table: str) -> Scan:
    name = f"{table}.parquet"
    with zipfile.ZipFile(path) as archive, tempfile.TemporaryFile() as member:
        try:
            with archive.open(name) as source:
                shutil.copyfileobj(source, member, length=1024 * 1024)
        except KeyError as error:
            raise ReconciliationError(f"{path.name} has no {name}") from error
        parquet = pq.ParquetFile(member)
        _require_equal(
            f"{path.name}:{name} fields",
            tuple(parquet.schema_arrow.names),
            TABLE_COLUMNS[table],
        )
        return _scan(
            table,
            (
                row
                for batch in parquet.iter_batches(batch_size=_BATCH_ROWS)
                for row in zip(*(column.to_pylist() for column in batch.columns), strict=True)
            ),
        )


def _sentence_totals(database: Path) -> tuple[dict[str, int], float]:
    """Count what nested sentence JSON Lines hold: every record inside a sentence."""
    with open_release(database) as connection:
        counts = {
            table: int(connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            for table in TABLE_COLUMNS
        }
        counts["texts"] = connection.execute(
            "SELECT COUNT(DISTINCT text_key) FROM sentence_data"
        ).fetchone()[0]
        counts["audio"], duration = connection.execute(
            "SELECT COUNT(*), TOTAL(duration) FROM audio_data WHERE level > 0"
        ).fetchone()
    return counts, duration


def _hierarchical_counts(root: Path) -> tuple[dict[str, int], float]:
    counts = {table: 0 for table in TABLE_COLUMNS}
    text_ids: set[str] = set()
    durations: list[float] = []

    def add_tiers(tiers: Mapping[str, list[dict[str, Any]]]) -> None:
        for table in ("forms", "phonology", "translations", "audio"):
            rows = tiers.get(table, [])
            counts[table] += len(rows)
            if table == "audio":
                durations.extend(
                    float(row["duration"]) for row in rows if row.get("duration") is not None
                )

    def add_archive(archive: zipfile.ZipFile) -> None:
        for name in sorted(item for item in archive.namelist() if item.endswith(".jsonl")):
            with archive.open(name) as stream:
                for line in stream:
                    sentence = json.loads(line)
                    counts["sentences"] += 1
                    text_ids.add(str(sentence["text_id"]))
                    counts["tokens"] += len(sentence["tokens"])
                    add_tiers(sentence["tiers"])
                    for word in sentence["words"]:
                        counts["words"] += 1
                        add_tiers(word["tiers"])
                        for morpheme in word["morphemes"]:
                            counts["morphemes"] += 1
                            add_tiers(morpheme["tiers"])

    packages = sorted((root / "prepared" / "jsonl").glob("*.zip"))
    for path in packages:
        with zipfile.ZipFile(path) as archive:
            add_archive(archive)
    if not packages:
        with zipfile.ZipFile(root / "prepared" / "hierarchical-jsonl.zip") as outer:
            for name in sorted(item for item in outer.namelist() if item.endswith(".zip")):
                with (
                    outer.open(name) as stream,
                    tempfile.TemporaryFile() as temporary,
                ):
                    shutil.copyfileobj(stream, temporary, length=1024 * 1024)
                    temporary.seek(0)
                    with zipfile.ZipFile(temporary) as inner:
                        add_archive(inner)
    counts["texts"] = len(text_ids)
    return counts, math.fsum(durations)


def _canonical_xml(root: Path, source_repo: Path) -> int:
    verified = 0
    for path in sorted((root / "prepared" / "canonical").glob("*.zip")):
        with zipfile.ZipFile(path) as archive:
            manifest = json.loads(archive.read("manifest.json"))
            for entry in manifest["files"]:
                relative = str(entry["path"])
                source = source_repo / relative
                if not source.is_file():
                    raise ReconciliationError(f"Canonical source is missing: {relative}")
                with source.open("rb") as original, archive.open(relative) as packaged:
                    source_digest = hashlib.file_digest(original, "sha256").hexdigest()
                    digest = hashlib.sha256()
                    for chunk in iter(lambda: packaged.read(1024 * 1024), b""):
                        digest.update(chunk)
                    archive_digest = digest.hexdigest()
                _require_equal(f"canonical manifest {relative}", source_digest, entry["sha256"])
                _require_equal(f"canonical package {relative}", archive_digest, source_digest)
                verified += 1
    return verified


def reconcile_release(
    root: Path,
    *,
    source_repo: Path | None = None,
    database_output: Path | None = None,
    required_scopes: set[str] | None = None,
    max_artifact_bytes: int | None = None,
    profile: StageProfile | None = None,
) -> dict[str, object]:
    """Validate all primary projections and return a machine-readable report."""
    root = root.resolve()
    profile = profile or StageProfile()
    with tempfile.TemporaryDirectory(prefix="kakarayan-reconcile-") as temporary:
        database = database_output or Path(temporary) / "verified.sqlite"
        try:
            manifest = verify_release(
                root,
                database_output=database,
                required_scopes=required_scopes,
                max_artifact_bytes=max_artifact_bytes,
            )
        except VerificationError as error:
            raise ReconciliationError(str(error)) from error
        profile.mark("checksums_expansion_identity_integrity")
        readers: dict[str, tuple[Callable[[Path, str], Scan], Path]] = {
            "sqlite": (_scan_database, database),
            "csv": (_scan_csv, root / "prepared" / "csv-tables.zip"),
            "parquet": (_scan_parquet, root / "prepared" / "parquet-tables.zip"),
        }
        jobs: dict[str, Callable[[], Any]] = {
            f"{name}:{table}": partial(scan, path, table)
            for table in sorted(TABLE_COLUMNS, key=lambda table: -manifest["counts"][table])
            for name, (scan, path) in readers.items()
        }
        jobs["hierarchical_jsonl"] = partial(_hierarchical_counts, root)
        results = profile.run(jobs, parallel=database.stat().st_size > PARALLEL_BYTES)
        expected_nested = _sentence_totals(database)
    scans = {
        name: {table: results[f"{name}:{table}"] for table in TABLE_COLUMNS} for name in readers
    }
    counts = {table: count for table, (count, _) in scans["sqlite"].items()}
    _require_equal("release manifest counts", manifest["counts"], counts)
    for name, tables in scans.items():
        _require_equal(f"{name} rows", tables, scans["sqlite"])
    nested, duration = results["hierarchical_jsonl"]
    _require_equal("hierarchical_jsonl counts", nested, expected_nested[0])
    if not math.isclose(duration, expected_nested[1], rel_tol=1e-9, abs_tol=1e-6):
        raise ReconciliationError(
            f"hierarchical_jsonl duration differs: expected {expected_nested[1]}, "
            f"received {duration}"
        )
    return {
        "release_id": manifest["release_id"],
        "counts": counts,
        "representations": sorted([*scans, "hierarchical_jsonl"]),
        "hierarchical_exclusions": ["texts with no sentences", "text-owned audio"],
        "semantic_sha256": {table: digest for table, (_, digest) in scans["sqlite"].items()},
        "canonical_files_verified": _canonical_xml(root, source_repo.resolve())
        if source_repo
        else None,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", required=True, type=Path)
    parser.add_argument("--source-repo", type=Path)
    parser.add_argument(
        "--database-output", type=Path, help="Retain the verified database for a same-job benchmark"
    )
    parser.add_argument("--profile", type=Path)
    parser.add_argument("--max-artifact-mib", type=int)
    parser.add_argument("--require-publishable-scope", action="append", default=[])
    args = parser.parse_args(argv)
    profile = StageProfile()
    if args.profile and args.profile.resolve().is_relative_to(args.release.resolve()):
        raise ReconciliationError("The profile must be outside the immutable release")
    result = reconcile_release(
        args.release,
        source_repo=args.source_repo,
        database_output=args.database_output,
        required_scopes=set(args.require_publishable_scope),
        max_artifact_bytes=args.max_artifact_mib * 1024**2 if args.max_artifact_mib else None,
        profile=profile,
    )
    if args.profile:
        profile.write(args.profile, release_id=result["release_id"])
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except ReconciliationError as error:
        raise SystemExit(f"reconciliation failed: {error}") from error
