"""Environment-backed service configuration."""

from __future__ import annotations

import math
import os
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any

from api.limits import (
    DEFAULT_ANALYTICAL_QUERY_CONCURRENCY,
    DEFAULT_DATASET_EXPORT_TIMEOUT_SECONDS,
    DEFAULT_DATASET_PREVIEW_TIMEOUT_SECONDS,
    DEFAULT_EXPORT_BURST,
    DEFAULT_EXPORTS_PER_MINUTE,
    DEFAULT_QUERY_CONCURRENCY,
    DEFAULT_QUERY_QUEUE_WAIT_SECONDS,
    DEFAULT_QUERY_TIMEOUT_SECONDS,
    DEFAULT_REQUEST_BURST,
    DEFAULT_REQUESTS_PER_MINUTE,
    DEFAULT_SQLITE_CACHE_MIB,
    DEFAULT_SQLITE_MMAP_MIB,
    DEFAULT_SQLITE_PROGRESS_CALLBACKS,
)


def _origins(value: str) -> tuple[str, ...]:
    return tuple(item.strip().rstrip("/") for item in value.split(",") if item.strip())


def _positive(value: str, name: str, kind: type[int] | type[float]) -> int | float:
    try:
        parsed = kind(value)
    except ValueError:
        parsed = 0
    if not math.isfinite(parsed) or parsed <= 0:
        noun = "integer" if kind is int else "number"
        raise ValueError(f"{name} must be a positive {noun}")
    return parsed


@dataclass(frozen=True)
class Settings:
    manifest_path: Path
    database_path: Path
    expected_sha256: str | None
    cors_origins: tuple[str, ...]
    query_step_limit: int = DEFAULT_SQLITE_PROGRESS_CALLBACKS
    requests_per_minute: int = DEFAULT_REQUESTS_PER_MINUTE
    request_burst: int = DEFAULT_REQUEST_BURST
    exports_per_minute: int = DEFAULT_EXPORTS_PER_MINUTE
    export_burst: int = DEFAULT_EXPORT_BURST
    query_concurrency: int = DEFAULT_QUERY_CONCURRENCY
    analytical_query_concurrency: int = DEFAULT_ANALYTICAL_QUERY_CONCURRENCY
    query_queue_wait_seconds: float = DEFAULT_QUERY_QUEUE_WAIT_SECONDS
    query_timeout_seconds: float = DEFAULT_QUERY_TIMEOUT_SECONDS
    dataset_preview_timeout_seconds: float = DEFAULT_DATASET_PREVIEW_TIMEOUT_SECONDS
    dataset_export_timeout_seconds: float = DEFAULT_DATASET_EXPORT_TIMEOUT_SECONDS
    sqlite_cache_mib: int = DEFAULT_SQLITE_CACHE_MIB
    sqlite_mmap_mib: int = DEFAULT_SQLITE_MMAP_MIB
    # The release before this one stays available while open pages still ask for it.
    previous_directory: Path | None = None

    @classmethod
    def _limits(cls) -> dict[str, int | float]:
        """Return the numeric settings and their defaults."""
        return {
            item.name: item.default for item in fields(cls) if isinstance(item.default, int | float)
        }

    @classmethod
    def from_environment(cls) -> Settings:
        """Read KAKARAYAN_ variables. Each limit uses its field name, such as REQUEST_BURST."""
        environment = os.environ
        limits: dict[str, Any] = {
            name: _positive(environment[variable], variable, type(default))
            for name, default in cls._limits().items()
            if (variable := f"KAKARAYAN_{name.upper()}") in environment
        }
        return cls(
            manifest_path=Path(
                environment.get(
                    "KAKARAYAN_RELEASE_MANIFEST_PATH", "/data/current/release-manifest.json"
                )
            ).absolute(),
            database_path=Path(
                environment.get("KAKARAYAN_DB_PATH", "/data/current/formosanbank.sqlite")
            ).absolute(),
            expected_sha256=environment.get("KAKARAYAN_SQLITE_SHA256"),
            cors_origins=_origins(
                environment.get(
                    "KAKARAYAN_CORS_ORIGINS",
                    "https://formosanbank.github.io,http://localhost:5173,http://127.0.0.1:5173",
                )
            ),
            previous_directory=Path(
                environment.get("KAKARAYAN_PREVIOUS_RELEASE_DIR", "/data/previous")
            ).absolute(),
            **limits,
        )

    def validate(self) -> None:
        for name in self._limits():
            value = getattr(self, name)
            if not math.isfinite(value) or value <= 0:
                raise ValueError("Service resource limits must be positive")
        if self.analytical_query_concurrency > self.query_concurrency:
            raise ValueError(
                "KAKARAYAN_ANALYTICAL_QUERY_CONCURRENCY cannot exceed KAKARAYAN_QUERY_CONCURRENCY"
            )
