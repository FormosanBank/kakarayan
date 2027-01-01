"""Load one locally prepared immutable release without deployment-time work."""

from __future__ import annotations

import json
import sqlite3
import urllib.parse
from contextlib import AbstractContextManager, closing
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from api.config import Settings
from api.contracts import READ_MODEL_VERSION

_MANIFEST_LIMIT = 10_000_000
_SUPPORTED_SCHEMA_VERSION = "1.0.0"
REQUIRED_DATABASE_TABLES = frozenset(
    {
        "texts",
        "sentence_data",
        "word_data",
        "morpheme_data",
        "form_data",
        "phonology_data",
        "translation_data",
        "audio_data",
        "token_data",
        "annotations",
        "languages",
        "scopes",
        "headwords",
        "headword_forms",
        "headword_sentences",
        "headword_glosses",
        "headword_definitions",
        "headword_pronunciations",
        "search_languages",
        "headword_search",
        "formosan_search",
        "formosan_grams",
        "translation_search",
        "translation_grams",
        "gloss_search",
        "gloss_grams",
        "summary_cache",
        "translation_language_cache",
        "publication_metadata",
    }
)


class ReleaseError(RuntimeError):
    """Raised when the configured local release is not ready to serve."""


@dataclass(frozen=True)
class ReleaseState:
    database_path: Path
    manifest_path: Path
    manifest: dict[str, Any]
    metadata: dict[str, Any]


def readonly_connection(
    path: Path,
    *,
    cache_mib: int | None = None,
    mmap_mib: int | None = None,
) -> sqlite3.Connection:
    uri_path = urllib.parse.quote(str(path), safe="/")
    connection = sqlite3.connect(
        f"file:{uri_path}?mode=ro&immutable=1",
        uri=True,
        check_same_thread=False,
    )
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only=ON")
    # The read model has the indexes its queries need and no planner statistics. Without
    # this, SQLite may build a temporary index instead of reading a key range.
    connection.execute("PRAGMA automatic_index=OFF")
    if cache_mib is not None:
        connection.execute(f"PRAGMA cache_size=-{cache_mib * 1024}")
    if mmap_mib is not None:
        connection.execute(f"PRAGMA mmap_size={mmap_mib * 1024 * 1024}")
    if cache_mib is not None or mmap_mib is not None:
        connection.execute("PRAGMA temp_store=MEMORY")
    return connection


def open_release(path: Path) -> AbstractContextManager[sqlite3.Connection]:
    return closing(readonly_connection(path))


def _load_manifest(path: Path) -> dict[str, Any]:
    try:
        raw = path.read_bytes()
    except OSError as error:
        raise ReleaseError(f"Cannot read active release manifest: {error}") from error
    if len(raw) > _MANIFEST_LIMIT:
        raise ReleaseError("Active release manifest exceeds the size limit")
    try:
        manifest = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ReleaseError("Active release manifest is not valid UTF-8 JSON") from error
    if not isinstance(manifest, dict):
        raise ReleaseError("Active release manifest must be a JSON object")
    if manifest.get("schema_version") != _SUPPORTED_SCHEMA_VERSION:
        raise ReleaseError("Active release manifest schema is unsupported")
    if manifest.get("read_model_version") != READ_MODEL_VERSION:
        raise ReleaseError("Active release read model is incompatible with this API image")
    if not isinstance(manifest.get("release_id"), str):
        raise ReleaseError("Active release manifest has no release ID")
    return manifest


def _fast_database_check(path: Path) -> dict[str, Any]:
    """Check release identity and schema only. Activation checks every byte."""
    if not path.is_file():
        raise ReleaseError(f"SQLite release does not exist: {path}")
    try:
        with open_release(path) as connection:
            table_names = {
                row[0]
                for row in connection.execute("SELECT name FROM sqlite_schema WHERE type = 'table'")
            }
            if not REQUIRED_DATABASE_TABLES.issubset(table_names):
                raise ReleaseError("SQLite release is missing required tables")
            metadata = {
                row["key"]: json.loads(row["value_json"])
                for row in connection.execute(
                    "SELECT key, value_json FROM publication_metadata ORDER BY key"
                )
            }
    except (OSError, sqlite3.Error, json.JSONDecodeError) as error:
        raise ReleaseError(f"SQLite release validation failed: {error}") from error
    meta = metadata.get("meta")
    if not isinstance(meta, dict) or meta.get("schema_version") != _SUPPORTED_SCHEMA_VERSION:
        raise ReleaseError("SQLite metadata schema is unsupported")
    if meta.get("read_model_version") != READ_MODEL_VERSION:
        raise ReleaseError("SQLite read model is incompatible with this API image")
    return metadata


def load_previous_release(settings: Settings, current: ReleaseState) -> ReleaseState | None:
    """Return the retained release before this one, if this API can still serve it."""
    directory = settings.previous_directory
    if directory is None or not directory.is_dir():
        return None
    try:
        state = load_release(
            replace(
                settings,
                manifest_path=directory / "release-manifest.json",
                database_path=directory / "formosanbank.sqlite",
                expected_sha256=None,
            )
        )
    except ReleaseError:
        # A release from an older read model is only useful for a rollback.
        return None
    return state if state.manifest["release_id"] != current.manifest["release_id"] else None


def load_release(settings: Settings) -> ReleaseState:
    settings.validate()
    # Resolve the shared selector once. A later activation cannot split this pair.
    if settings.manifest_path.parent == settings.database_path.parent:
        directory = settings.manifest_path.parent.resolve()
        manifest_path = directory / settings.manifest_path.name
        database_path = directory / settings.database_path.name
    else:
        manifest_path = settings.manifest_path.resolve()
        database_path = settings.database_path.resolve()
    manifest = _load_manifest(manifest_path)
    metadata = _fast_database_check(database_path)
    meta = metadata["meta"]
    if meta.get("release_id") != manifest.get("release_id"):
        raise ReleaseError("SQLite and active manifest identify different releases")
    if any(meta.get(key) != manifest.get(key) for key in ("source", "kakarayan")):
        raise ReleaseError("SQLite and manifest identify different source or publisher commits")
    configured_checksum = settings.expected_sha256
    artifact: dict[str, Any] = next(
        (
            item
            for item in manifest.get("artifacts", [])
            if item.get("path") in {"formosanbank.sqlite", "formosanbank.sqlite.zst"}
        ),
        {},
    )
    manifest_checksum = (
        artifact.get("content_sha256")
        if artifact.get("compression") == "zstd"
        else artifact.get("sha256")
    )
    if configured_checksum and manifest_checksum != configured_checksum:
        raise ReleaseError("Configured checksum does not match the active release")
    return ReleaseState(database_path, manifest_path, manifest, metadata)
