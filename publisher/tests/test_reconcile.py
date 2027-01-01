from __future__ import annotations

import csv
import io
import json
import sqlite3
import zipfile
from contextlib import closing
from typing import cast

import pytest

from api.layout import TABLE_COLUMNS
from publisher import reconcile
from publisher.build import build_release
from publisher.reconcile import (
    ReconciliationError,
    _scan,
    _scan_csv,
    _scan_database,
    _sentence_totals,
    reconcile_release,
)
from publisher.tables import delimited_cell


def test_fixture_reconciles_across_primary_representations(public_repo, tmp_path) -> None:
    release = build_release(public_repo, tmp_path / "release")
    result = reconcile_release(release.output, source_repo=public_repo)
    counts = cast(dict[str, int], result["counts"])

    assert counts["sentences"] == 2
    assert counts["tokens"] == 4
    assert result["representations"] == ["csv", "hierarchical_jsonl", "parquet", "sqlite"]
    assert result["canonical_files_verified"] == 1


@pytest.mark.parametrize("package", ["csv-tables", "parquet-tables"])
def test_reconciliation_rejects_one_changed_value(
    public_repo, tmp_path, monkeypatch, package
) -> None:
    release = build_release(public_repo, tmp_path / "release")
    name = {"csv-tables": "_scan_csv", "parquet-tables": "_scan_parquet"}[package]
    original = getattr(reconcile, name)

    def changed(path, table):
        count, digest = original(path, table)
        return count, digest if table != "tokens" else "0" * 64

    monkeypatch.setattr(reconcile, name, changed)
    with pytest.raises(ReconciliationError, match="rows differs"):
        reconcile_release(release.output)


def test_delimited_reconciliation_accepts_preserved_large_fields(tmp_path) -> None:
    package = tmp_path / "tables.zip"
    columns = TABLE_COLUMNS["texts"]
    with zipfile.ZipFile(package, "w") as archive:
        stream = io.StringIO(newline="")
        writer = csv.DictWriter(stream, fieldnames=columns)
        writer.writeheader()
        row = {column: r"\N" for column in columns}
        writer.writerow({**row, "id": "text_large", "citation": "x" * (128 * 1024)})
        archive.writestr("texts.csv", stream.getvalue())

    assert _scan_csv(package, "texts")[0] == 1
    with pytest.raises(ReconciliationError, match="has no tokens.csv"):
        _scan_csv(package, "tokens")


def test_nested_text_count_excludes_texts_without_sentences(public_repo, tmp_path) -> None:
    release = build_release(public_repo, tmp_path / "release", include_prepared=False)
    database = release.output / "formosanbank.sqlite"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("INSERT INTO texts (key, id) VALUES (100, 'text_without_sentences')")
        connection.commit()
    assert _scan_database(database, "texts")[0] == 2
    assert _sentence_totals(database)[0]["texts"] == 1


def test_semantic_digest_covers_late_changes_and_preserved_null_lookalikes():
    rows = [{column: "" for column in TABLE_COLUMNS["texts"]} for _ in range(100)]
    for index, row in enumerate(rows):
        row.update(
            id=f"text_{index}", citation=[None, "", r"\N", r"\\N", "父親,\n=word"][index % 5]
        )

    def values(items):
        return [list(row.values()) for row in items]

    encoded = [[delimited_cell(value) for value in row] for row in values(rows)]
    original = _scan("texts", values(rows))
    assert _scan("texts", encoded, delimited=True) == original
    copied = json.loads(json.dumps(rows))
    copied[99]["citation"] = "changed after the first sample"
    changed = _scan("texts", values(copied))
    assert changed[0] == original[0]
    assert changed[1] != original[1]


def test_reconciliation_retains_one_verified_database(public_repo, tmp_path, monkeypatch):
    from publisher import verify_release as verification

    release = build_release(
        public_repo, tmp_path / "release", compress_database=True, release_only=True
    )
    original = verification._verify_database
    verified = []

    def inspect(path, manifest):
        verified.append(path)
        return original(path, manifest)

    monkeypatch.setattr(verification, "_verify_database", inspect)
    database = tmp_path / "validated.sqlite"
    result = reconcile_release(release.output, source_repo=public_repo, database_output=database)
    assert verified == [database.resolve()]
    assert database.is_file()
    assert result["counts"]["sentences"] == 2
