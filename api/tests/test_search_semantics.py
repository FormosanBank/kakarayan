from __future__ import annotations

import json
from pathlib import Path
from typing import cast

from fastapi.testclient import TestClient

from api.layout import bounded_values
from api.lookup import Match
from api.search import MatchMode, match_snippet, normalize_surface, normalize_text


def _fixture() -> dict:
    return json.loads(
        (Path(__file__).parents[2] / "tests" / "fixtures" / "search-semantics.json").read_text(
            encoding="utf-8"
        )
    )


def _finds(value: str, query: str, mode: MatchMode, *, surface: bool = False) -> bool:
    """Match one value the way the substring index does."""
    normalize = normalize_surface if surface else normalize_text
    match = Match.parse(query, mode, "formosan" if surface else "translation", None)
    return match.needle in bounded_values([normalize(value)])


def test_search_semantics_fixture() -> None:
    fixture = _fixture()
    for case in fixture["surface"]:
        assert normalize_surface(case["input"]) == case["normalized"]
    for case in fixture["text"]:
        assert normalize_text(case["input"]) == case["normalized"]
    for case in fixture["highlights"]:
        assert _finds(case["value"], case["query"], "contains") == bool(case["selected"])
    for case in fixture["matches"]:
        found = _finds(case["value"], case["query"], case["mode"], surface=case["surface"])
        assert found is case["matches"]


def test_matches_never_cross_from_one_value_into_the_next() -> None:
    values = bounded_values(["lima", "waco"])
    for query, mode, found in (
        ("lima", "exact", True),
        ("lim", "exact", False),
        ("wa", "prefix", True),
        ("aco", "prefix", False),
        ("aw", "contains", False),
        ("lima waco", "contains", False),
    ):
        match = Match.parse(query, cast(MatchMode, mode), "formosan", None)
        assert (match.needle in values) is found


def test_snippets_keep_late_matches_and_original_spelling() -> None:
    for source, query in (
        ("a\u00a0deer   there", "a deer there"),
        ("cafe\u0301", "CAFÉ"),
        ("Straße", "STRASSE"),
        ("父親", "父親。"),
    ):
        text = "An introduction. " * 100 + source + " is here. " * 100
        snippet, truncated = match_snippet(text, query, 320)
        assert truncated and len(snippet) <= 320
        assert source in snippet
        assert snippet.strip("…") in text
    query = "distinct beginning " + "long phrase " * 60
    text = "Introduction. " * 60 + query + " ending."
    snippet, truncated = match_snippet(text, query, 320)
    assert truncated and len(snippet) <= 320
    assert "distinct beginning" in snippet


def test_api_matches_golden_semantics(client: TestClient) -> None:
    release_id = client.get("/readyz").json()["release_id"]
    for case in _fixture()["api"]:
        response = client.get(
            f"/v1/releases/{release_id}/{case['route']}", params=case["parameters"]
        )
        assert response.status_code == 200, case["name"]
        values = [item[case["field"]] for item in response.json()["items"]]
        assert values == case["expected"], case["name"]
