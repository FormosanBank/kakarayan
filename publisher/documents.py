"""Release identity and the schema-checked JSON documents that carry it."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource

from api.contracts import READ_MODEL_VERSION
from publisher import API_VERSION, APPLICATION_VERSION, SCHEMA_VERSION

_API_BASE = "https://formosanbank.github.io/kakarayan/api/v1"


class BuildError(RuntimeError):
    """Raised when a publication invariant fails."""


@dataclass(frozen=True)
class Source:
    repository: str
    commit: str
    committed_at: str


def validate_document(document: Mapping[str, object], schema_path: Path) -> None:
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    registry = Registry()
    for candidate in schema_path.parent.glob("*.schema.json"):
        candidate_schema = json.loads(candidate.read_text(encoding="utf-8"))
        registry = registry.with_resource(
            candidate_schema["$id"], Resource.from_contents(candidate_schema)
        )
    Draft202012Validator(schema, registry=registry, format_checker=FormatChecker()).validate(
        document
    )


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    path.write_bytes(f"{text}\n".encode())


@dataclass(frozen=True)
class ReleaseIdentity:
    """What every document of one release states about where it came from."""

    release_id: str
    generated_at: str
    source: Source
    application_commit: str
    schemas: Path

    def header(self) -> dict[str, object]:
        return {
            "schema_version": SCHEMA_VERSION,
            "release_id": self.release_id,
            "generated_at": self.generated_at,
            "kakarayan": {
                "repository": "FormosanBank/kakarayan",
                "version": APPLICATION_VERSION,
                "commit": self.application_commit,
            },
            "source": {"repository": self.source.repository, "commit": self.source.commit},
        }

    def envelope(self, endpoint: str, data: object) -> dict[str, object]:
        """Wrap one static API response."""
        return {
            **self.header(),
            "read_model_version": READ_MODEL_VERSION,
            "api_version": API_VERSION,
            "endpoint": endpoint,
            "canonical_url": f"{_API_BASE}/{endpoint}.json",
            "data": data,
        }

    def validate(self, document: Mapping[str, object], schema: str) -> None:
        validate_document(document, self.schemas / f"{schema}.schema.json")

    def write_endpoint(self, output: Path, endpoint: str, data: object) -> Path:
        """Write and check one static API response."""
        path = output / "api" / "v1" / f"{endpoint}.json"
        document = self.envelope(endpoint, data)
        write_json(path, document)
        self.validate(document, "static-api")
        return path
