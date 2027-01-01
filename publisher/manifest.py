"""Describe the files of a release: rights, download facets, manifest, and checksums."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from pathlib import Path
from typing import cast

from api.contracts import READ_MODEL_VERSION
from publisher import PUBLIC_DOWNLOAD_PATHS, SCHEMA_VERSION
from publisher.documents import BuildError, ReleaseIdentity, write_json

_MANIFEST = "release-manifest.json"
_CHECKSUMS = "SHA256SUMS"


def _artifact(
    path: Path,
    root: Path,
    *,
    scope: str,
    rights_ids: list[str],
    rights_entries: Mapping[str, Mapping[str, object]],
    content: Mapping[str, object] | None = None,
) -> dict[str, object]:
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256")
    blocked_reasons = []
    for rights_id in rights_ids:
        entry = rights_entries[rights_id]
        if entry["review_status"] != "reviewed":
            blocked_reasons.append(f"{rights_id}: rights review required")
        elif entry["redistribution"] != "allowed":
            blocked_reasons.append(f"{rights_id}: redistribution is {entry['redistribution']}")
    artifact = {
        "path": path.relative_to(root).as_posix(),
        "media_type": {
            ".json": "application/json",
            ".jsonl": "application/x-ndjson",
            ".csv": "text/csv",
            ".sqlite": "application/vnd.sqlite3",
            ".parquet": "application/vnd.apache.parquet",
            ".zip": "application/zip",
            ".txt": "text/plain",
            ".sql": "application/sql",
            ".zst": "application/zstd",
        }.get(path.suffix, "application/octet-stream"),
        "bytes": path.stat().st_size,
        "sha256": digest.hexdigest(),
        "scope": scope,
        "rights_ids": rights_ids,
        "publishable": not blocked_reasons,
        "blocked_reasons": blocked_reasons,
    }
    if content:
        artifact.update(content)
    return artifact


def _artifact_facets(
    relative: str,
    rights_ids: list[str],
    catalog: Mapping[str, object],
) -> dict[str, object]:
    corpus_rows = [
        cast(dict[str, object], corpus) for corpus in cast(list[object], catalog["corpora"])
    ]
    corpora = [corpus for corpus in corpus_rows if corpus["rights_id"] in rights_ids]
    corpus_ids = sorted(str(corpus["id"]) for corpus in corpora)
    language_ids = sorted(
        {
            str(language_id)
            for corpus in corpora
            for language_id in cast(list[object], corpus["languages"])
        }
    )
    name = Path(relative).name
    if relative == "formosanbank.sqlite.zst":
        export_format = "sqlite"
    elif "/canonical/" in relative:
        export_format = "xml"
    elif "cldf" in name:
        export_format = "cldf"
    elif "time-aligned" in name:
        export_format = "aligned"
    elif "parquet" in name:
        export_format = "parquet"
    elif "csv" in name:
        export_format = "csv"
    elif "jsonl" in name or "/jsonl/" in relative:
        export_format = "jsonl"
    elif "text" in name:
        export_format = "text"
    else:
        export_format = "metadata"
    if export_format in {"sqlite", "xml", "csv", "jsonl", "parquet"}:
        tiers = [
            "text",
            "sentence",
            "word",
            "morpheme",
            "form",
            "phonology",
            "translation",
            "audio",
            "token",
        ]
    elif export_format == "cldf":
        tiers = ["language", "sentence", "form", "translation"]
    elif export_format == "aligned":
        tiers = ["sentence", "form", "translation", "audio"]
    elif export_format == "text":
        tiers = ["sentence", "form", "translation", "token"]
    else:
        tiers = ["metadata", "audio"]
    return {
        "format": export_format,
        "language_ids": language_ids,
        "corpus_ids": corpus_ids,
        "tiers": tiers,
    }


def _scope(relative: str) -> str:
    if relative.startswith("prepared/"):
        return "prepared-download"
    if relative.startswith("api/") or relative == "site-metadata.zip":
        return "site-metadata"
    return "release-core"


def _download_url(release_id: str, name: str) -> str:
    return f"https://github.com/FormosanBank/kakarayan/releases/download/data-{release_id}/{name}"


def _name_assets(artifacts: list[dict[str, object]], release_id: str) -> None:
    """Give each file its GitHub Release asset, which has no folders."""
    names: set[str] = set()
    for artifact in artifacts:
        name = Path(str(artifact["path"])).name
        if name in names:
            raise BuildError(f"GitHub Release asset name is not unique: {name}")
        names.add(name)
        artifact["asset_name"] = name
        artifact["download_url"] = _download_url(release_id, name)


def _downloads(artifacts: list[dict[str, object]], release_id: str) -> dict[str, object]:
    return {
        "schema_version": SCHEMA_VERSION,
        "release_id": release_id,
        "artifacts": [
            {
                **{key: value for key, value in artifact.items() if key != "asset_name"},
                "download_url": _download_url(release_id, Path(str(artifact["path"])).name),
            }
            for artifact in artifacts
            if artifact["path"] in PUBLIC_DOWNLOAD_PATHS
        ],
    }


def write_manifest(
    release: ReleaseIdentity,
    output: Path,
    *,
    catalog: Mapping[str, object],
    rights: Mapping[str, object],
    formats: Mapping[str, object],
    artifact_rights: Mapping[str, list[str]],
    artifact_content: Mapping[str, Mapping[str, object]],
    release_only: bool,
) -> None:
    """Describe every file in the release, then write its manifest and checksums."""
    entries = {
        str(entry["id"]): entry for entry in cast(list[dict[str, object]], rights["entries"])
    }

    def describe(path: Path) -> dict[str, object]:
        relative = path.relative_to(output).as_posix()
        rights_ids = artifact_rights.get(relative, list(entries))
        scope = _scope(relative)
        artifact = _artifact(
            path,
            output,
            scope=scope,
            rights_ids=rights_ids,
            rights_entries=entries,
            content=artifact_content.get(relative),
        )
        if scope != "site-metadata":
            artifact.update(_artifact_facets(relative, rights_ids, catalog))
        return artifact

    artifacts = [
        describe(path)
        for path in sorted(output.rglob("*"), key=lambda path: path.relative_to(output).as_posix())
        if path.is_file() and path.name not in {_MANIFEST, _CHECKSUMS}
    ]
    if release_only:
        _name_assets(artifacts, release.release_id)
    downloads = _downloads(artifacts, release.release_id)
    release.validate(downloads, "downloads")
    if not release_only:
        releases = {
            "schema_version": SCHEMA_VERSION,
            "current": release.release_id,
            "releases": [
                {
                    "id": release.release_id,
                    "source_commit": release.source.commit,
                    "generated_at": release.generated_at,
                    "manifest": f"data/{_MANIFEST}",
                }
            ],
        }
        for endpoint, data in (("downloads", downloads), ("releases", releases)):
            artifacts.append(describe(release.write_endpoint(output, endpoint, data)))
    artifacts.sort(key=lambda artifact: str(artifact["path"]))
    manifest = {
        **release.header(),
        "read_model_version": READ_MODEL_VERSION,
        "counts": catalog["counts"],
        "formats": formats,
        "artifacts": artifacts,
    }
    write_json(output / _MANIFEST, manifest)
    release.validate(manifest, "release-manifest")
    manifest_digest = hashlib.sha256((output / _MANIFEST).read_bytes()).hexdigest()
    lines = [f"{artifact['sha256']}  {artifact['path']}" for artifact in artifacts]
    (output / _CHECKSUMS).write_text(
        "\n".join([*lines, f"{manifest_digest}  {_MANIFEST}"]) + "\n", encoding="utf-8"
    )
