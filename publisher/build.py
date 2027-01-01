"""Deterministic static API and core artifact builder."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any, cast

from backports import zstd

from api.layout import TABLE_COLUMNS
from publisher.archive import directory_entries, write_zip
from publisher.audio_sources import load_audio_sources
from publisher.documents import BuildError, ReleaseIdentity, Source, write_json
from publisher.ingest import ingest
from publisher.languages import language_rows
from publisher.manifest import write_manifest
from publisher.model_catalog import configured_model_catalog
from publisher.orthography import build_orthography_catalog
from publisher.prepared import build_prepared_formats
from publisher.profiling import StageProfile
from publisher.read_model import add_publication_metadata, add_search
from publisher.rights import build_rights_catalog
from publisher.summaries import add_summary_cache, corpus_licenses, scope_counts
from publisher.xml_records import discover_xml

_COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
_METADATA_FILES = ("catalog", "models", "orthography", "rights")


@dataclass(frozen=True)
class BuildResult:
    release_id: str
    output: Path
    source: Source
    counts: dict[str, int]
    warnings: tuple[str, ...]


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode:
        raise BuildError(result.stderr.strip() or f"git {' '.join(args)} failed")
    return result.stdout.strip()


def inspect_source(repo: Path, expected_commit: str | None = None) -> Source:
    """Verify that a local checkout is the intended clean public source."""
    repo = repo.resolve()
    commit = _git(repo, "rev-parse", "HEAD")
    if not _COMMIT_RE.fullmatch(commit):
        raise BuildError(f"Invalid source commit: {commit!r}")
    if expected_commit and commit != expected_commit:
        raise BuildError(f"Source is at {commit}, expected {expected_commit}")
    tracked_changes = _git(repo, "status", "--porcelain", "--untracked-files=no")
    if tracked_changes:
        raise BuildError("Source checkout has tracked changes; publication requires a clean tree")
    remote = _git(repo, "remote", "get-url", "origin")
    normalized_remote = remote.removesuffix(".git")
    if not normalized_remote.endswith("FormosanBank/FormosanBank"):
        raise BuildError(f"Unexpected source remote: {remote}")
    committed_at = _git(repo, "show", "-s", "--format=%cI", commit)
    return Source(
        repository="FormosanBank/FormosanBank",
        commit=commit,
        committed_at=committed_at,
    )


def inspect_application_commit(expected_commit: str | None = None) -> str:
    """Resolve the exact Kakarayan revision that produced publication bytes."""
    repository = Path(__file__).resolve().parents[1]
    head = _git(repository, "rev-parse", "HEAD").lower()
    commit = (
        expected_commit
        or os.environ.get("KAKARAYAN_COMMIT")
        or os.environ.get("GITHUB_SHA")
        or head
    ).lower()
    if not _COMMIT_RE.fullmatch(commit):
        raise BuildError(f"Invalid Kakarayan commit: {commit!r}")
    if commit != head:
        raise BuildError(f"Kakarayan HEAD {head} does not match expected commit {commit}")
    return commit


def _timestamp(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed.astimezone(UTC)


def _release_id(source: Source, application_commit: str) -> str:
    date = _timestamp(source.committed_at).strftime("%Y%m%d")
    return f"fb-{date}-{source.commit[:6]}{application_commit[:6]}"


def _prepare_output(output: Path) -> None:
    if output.exists() and any(output.iterdir()):
        raise BuildError(f"Output directory must be absent or empty: {output}")
    output.mkdir(parents=True, exist_ok=True)


def _validate_sqlite(connection: sqlite3.Connection) -> None:
    result = connection.execute("PRAGMA integrity_check").fetchone()
    if result != ("ok",):
        raise BuildError(f"SQLite integrity check failed: {result}")


def _build_catalog(
    connection: sqlite3.Connection,
    release: ReleaseIdentity,
    *,
    rights: dict[str, object],
    language_catalog: list[dict[str, object]],
) -> dict[str, object]:
    counts = scope_counts(connection)
    translated: defaultdict[tuple[str, str], dict[str, int]] = defaultdict(dict)
    for language_id, corpus_id, xml_lang, records in connection.execute(
        "SELECT * FROM translation_language_cache ORDER BY language_id, corpus_id, xml_lang"
    ):
        translated[language_id, corpus_id][xml_lang] = records

    def total(corpus_id: str | None = None, language_id: str | None = None) -> dict[str, int]:
        selected = (
            count
            for (corpus, language), count in counts.items()
            if corpus_id in (None, corpus) and language_id in (None, language)
        )
        return dict(sum(selected, Counter()))

    rights_entries = cast(list[dict[str, object]], rights["entries"])
    rights_by_corpus = {str(entry["corpus"]): str(entry["id"]) for entry in rights_entries}
    corpora = []
    for corpus_id, name in connection.execute(
        "SELECT DISTINCT corpus_id, substr(source_path, 9, instr(substr(source_path, 9), '/') - 1) "
        "FROM texts ORDER BY corpus_id"
    ):
        languages = [
            row[0]
            for row in connection.execute(
                "SELECT DISTINCT language_id FROM texts WHERE corpus_id = ? ORDER BY language_id",
                (corpus_id,),
            )
        ]
        metadata = {}
        variants = {}
        for field in ("citation", "bibtex_citation", "source", "copyright"):
            value, count = connection.execute(
                f"SELECT MAX(NULLIF(\"{field}\", '')), COUNT(DISTINCT NULLIF(\"{field}\", '')) "
                "FROM texts WHERE corpus_id = ?",
                (corpus_id,),
            ).fetchone()
            metadata[field] = value if count == 1 else ""
            variants[field] = count
        corpora.append(
            {
                "id": corpus_id,
                "name": name,
                "source_path": f"Corpora/{name}",
                "languages": languages,
                "rights_id": rights_by_corpus[name],
                "counts": total(corpus_id),
                "language_counts": {language: total(corpus_id, language) for language in languages},
                "translation_languages": {
                    language: translated[language, corpus_id] for language in languages
                },
                **metadata,
                "metadata_variants": variants,
            }
        )
    languages = language_catalog
    for language in languages:
        language["translation_languages"] = translated[str(language["id"]), ""]
        language["counts"] = language_counts = total(language_id=str(language["id"]))
        language["dialects"] = [
            str(row[0])
            for row in connection.execute(
                """
                SELECT DISTINCT dialect
                FROM texts
                WHERE language_id = ? AND dialect != ''
                ORDER BY dialect
                """,
                (language["id"],),
            )
        ]
        if language_counts.get("audio", 0):
            cast(list[str], language["capabilities"]).append("audio")
    return {
        **release.header(),
        "languages": languages,
        "corpora": corpora,
        "counts": {table: total().get(table, 0) for table in TABLE_COLUMNS},
    }


def package_database(path: Path) -> dict[str, object]:
    """Write the database as zstd next to it and describe the uncompressed bytes."""
    destination = path.with_suffix(f"{path.suffix}.zst")
    content = hashlib.sha256()
    parameters = zstd.CompressionParameter
    compressor = zstd.ZstdCompressor(
        options={
            parameters.compression_level: 10,
            parameters.window_log: 27,
            parameters.enable_long_distance_matching: 1,
            parameters.checksum_flag: 1,
            # The output is the same for any number of workers above zero.
            parameters.nb_workers: max(1, os.cpu_count() or 1),
        }
    )
    with path.open("rb") as source, destination.open("wb") as output:
        while chunk := source.read(4 * 1024 * 1024):
            content.update(chunk)
            output.write(compressor.compress(chunk))
        output.write(compressor.flush())
    return {
        "compression": "zstd",
        "content_media_type": "application/vnd.sqlite3",
        "content_bytes": path.stat().st_size,
        "content_sha256": content.hexdigest(),
    }


def _build_database(
    connection: sqlite3.Connection,
    release: ReleaseIdentity,
    *,
    corpora: list[str],
    languages: list[dict[str, object]],
    rights_overrides: Path | None,
    documents: dict[str, dict[str, object]],
    profile: StageProfile,
) -> tuple[dict[str, object], dict[str, object]]:
    """Add summaries and metadata to the ingested database. Return its catalog and rights."""
    add_summary_cache(connection)
    connection.commit()
    profile.mark("summary_materialization")
    rights = build_rights_catalog(
        corpora, licenses=corpus_licenses(connection), overrides_path=rights_overrides
    )
    catalog = _build_catalog(connection, release, rights=rights, language_catalog=languages)
    add_publication_metadata(
        connection,
        {
            "meta": release.envelope("meta", {"current_release": release.release_id}),
            "languages": catalog["languages"],
            "corpora": catalog["corpora"],
            "rights": rights,
            **documents,
        },
    )
    connection.commit()
    profile.mark("catalogues")
    _validate_sqlite(connection)
    return catalog, rights


def _write_metadata(
    release: ReleaseIdentity,
    output: Path,
    catalog: dict[str, object],
    rights: dict[str, object],
    documents: dict[str, dict[str, object]],
) -> None:
    """Write the static API and the metadata files next to the database."""
    endpoints = {
        "meta": {"current_release": release.release_id},
        "languages": catalog["languages"],
        "corpora": catalog["corpora"],
        "rights": rights,
        **documents,
    }
    for endpoint, data in endpoints.items():
        release.write_endpoint(output, endpoint, data)
    release.validate(catalog, "catalog")
    release.validate(rights, "rights")
    files = {"catalog": catalog, "rights": rights, **documents}
    for name in _METADATA_FILES:
        write_json(output / f"{name}.json", files[name])


def _keep_release_files(output: Path, tables: Path) -> None:
    """Pack the site metadata and remove what the prepared downloads already contain."""
    write_zip(output / "site-metadata.zip", directory_entries(output / "api"))
    shutil.rmtree(tables, ignore_errors=True)
    shutil.rmtree(output / "api")
    for name in _METADATA_FILES:
        (output / f"{name}.json").unlink()


def build_release(
    repo: Path,
    output: Path,
    *,
    expected_commit: str | None = None,
    schemas: Path | None = None,
    rights_overrides: Path | None = None,
    model_catalog: dict[str, object] | None = None,
    include_prepared: bool = True,
    compress_database: bool = False,
    release_only: bool = False,
    application_commit: str | None = None,
    profile: StageProfile | None = None,
) -> BuildResult:
    """Build deterministic core tables, SQLite, catalogue, and static API."""
    if release_only and (not include_prepared or not compress_database):
        raise BuildError("A release-only build requires prepared formats and a compressed database")
    profile = profile or StageProfile()
    repo = repo.resolve()
    source = inspect_source(repo, expected_commit)
    kakarayan_commit = inspect_application_commit(application_commit)
    output = output.resolve()
    _prepare_output(output)
    project = Path(__file__).resolve().parents[1]
    release = ReleaseIdentity(
        release_id=_release_id(source, kakarayan_commit),
        generated_at=_timestamp(source.committed_at).isoformat().replace("+00:00", "Z"),
        source=source,
        application_commit=kakarayan_commit,
        schemas=schemas or project / "schemas",
    )
    xml_paths = list(discover_xml(repo))
    audio_sources = load_audio_sources(repo)
    models = model_catalog or configured_model_catalog(release.generated_at)
    documents: dict[str, dict[str, object]] = {
        "models": {**models, "generated_at": release.generated_at},
        "orthography": build_orthography_catalog(repo, source.commit),
        "content": json.loads((project / "content" / "manifest.json").read_text(encoding="utf-8")),
    }
    for name, document in documents.items():
        release.validate(document, "model-catalog" if name == "models" else name)
    profile.mark(
        "inputs",
        xml_files=len(xml_paths),
        largest_xml_bytes=max((path.stat().st_size for path in xml_paths), default=0),
    )

    tables = output / "tables"
    tables.mkdir()
    database = output / "formosanbank.sqlite"
    with tempfile.TemporaryDirectory(prefix=".ingest-", dir=output) as workspace:
        connection, warnings = ingest(
            xml_paths,
            repo,
            audio_sources,
            database=database,
            tables=tables,
            workspace=Path(workspace),
        )
        try:
            profile.mark("ingest")
            add_search(connection, "search_source")
            connection.commit()
            connection.execute("DETACH search_source")
            profile.mark("search")
        except BaseException:
            connection.close()
            raise
    with closing(connection):
        catalog, rights = _build_database(
            connection,
            release,
            corpora=sorted({path.relative_to(repo).parts[1] for path in xml_paths}),
            languages=language_rows(repo),
            rights_overrides=rights_overrides,
            documents=documents,
            profile=profile,
        )
    profile.mark("integrity", database_bytes=database.stat().st_size)
    _write_metadata(release, output, catalog, rights, documents)

    package = {"database": partial(package_database, database)} if compress_database else {}
    artifact_rights: dict[str, list[str]] = {}
    formats: dict[str, object] = {"cldf": {}, "aligned": {}, "canonical_packages": 0}
    if include_prepared:
        artifact_rights, formats, packaged = build_prepared_formats(
            repo=repo,
            output=output,
            database=database,
            release_id=release.release_id,
            source_commit=source.commit,
            rights=rights,
            compact_release=release_only,
            profile=profile,
            extra_jobs=package,
        )
    else:
        packaged = profile.run(package, parallel=False)
    artifact_content: dict[str, dict[str, object]] = {}
    if compress_database:
        artifact_content[f"{database.name}.zst"] = packaged["database"]
        database.unlink()
    if release_only:
        _keep_release_files(output, tables)
    write_manifest(
        release,
        output,
        catalog=catalog,
        rights=rights,
        formats=formats,
        artifact_rights=artifact_rights,
        artifact_content=artifact_content,
        release_only=release_only,
    )
    profile.mark(
        "manifest_and_checksums",
        output_bytes=sum(path.stat().st_size for path in output.rglob("*") if path.is_file()),
    )
    return BuildResult(
        release_id=release.release_id,
        output=output,
        source=source,
        counts={
            str(key): int(value) for key, value in cast(dict[str, Any], catalog["counts"]).items()
        },
        warnings=warnings,
    )
