import json
import sqlite3
import subprocess
from contextlib import closing, contextmanager
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from api.config import Settings
from api.records import DETAIL_MAX_BYTES, DETAIL_MAX_ROWS, sentence_detail
from publisher.build import build_release


def test_record_expansion_has_constant_query_count_and_explicit_bounds(settings):
    with closing(sqlite3.connect(settings.database_path)) as connection, connection:
        connection.row_factory = sqlite3.Row
        identifier = connection.execute("SELECT parent_id FROM words LIMIT 1").fetchone()[0]
        statements = []
        connection.set_trace_callback(statements.append)
        small = sentence_detail(connection, identifier)
        small_count = len(statements)
        assert not small["detail_truncated"]
        connection.executemany(
            "INSERT INTO word_data SELECT key + ?, hash, tiers, xml_id, class, sclass, "
            "metadata_json FROM word_data ORDER BY key LIMIT 1",
            [(index + 100,) for index in range(3000)],
        )
        statements.clear()
        record = sentence_detail(connection, identifier)
        assert len(statements) == small_count
        assert record["detail_truncated"]
        assert len(record["words"]) < DETAIL_MAX_ROWS
        assert record["source_path"] and record["xml_id"]
        assert len(json.dumps(record).encode()) < DETAIL_MAX_BYTES
        connection.execute("UPDATE form_data SET text=? WHERE level=1", ("測試" * 500_000,))
        record = sentence_detail(connection, identifier)
        assert record["detail_truncated"]
        assert len(json.dumps(record).encode()) < DETAIL_MAX_BYTES


@pytest.mark.parametrize("identifier", ["sentence_zz", "sentence_", "word_00", "x", "sentence_00"])
def test_unknown_sentence_identifiers_are_not_found(client, identifier):
    release_id = client.get("/readyz").json()["release_id"]
    response = client.get(f"/v1/releases/{release_id}/sentences/{identifier}")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "sentence_not_found"


def _sense(text, language="eng", alternate=False):
    version = ' ver="alt"' if alternate else ""
    return f'<TRANSL xml:lang="{language}"{version}>{text}</TRANSL>'


@contextmanager
def _corpora(settings, public_repo, tmp_path, corpora):
    """Serve extra corpora, given as (form, translations) rows, next to the fixture corpus."""
    first = public_repo / "Corpora" / "TestCorpus"
    source = (first / "XML" / "fixture.xml").read_text()
    header = source[: source.index("<AUDIO")]
    for corpus, rows in corpora.items():
        folder = public_repo / "Corpora" / corpus / "XML"
        folder.mkdir(parents=True)
        (folder.parent / "README.md").write_bytes((first / "README.md").read_bytes())
        body = "".join(
            f'<S id="{corpus}-{index}"><FORM kindOf="original">{form}</FORM>{senses}</S>'
            for index, (form, senses) in enumerate(rows)
        )
        (folder / f"{corpus}.xml").write_text(
            header.replace('id="fixture"', f'id="{corpus}"') + body + "</TEXT>"
        )
    subprocess.run(["git", "-C", str(public_repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(public_repo), "commit", "-qm", "more corpora"], check=True)
    release = build_release(public_repo, tmp_path / "larger-release")
    configured = replace(
        settings,
        manifest_path=release.output / "release-manifest.json",
        database_path=release.output / "formosanbank.sqlite",
        expected_sha256=None,
    )
    with TestClient(create_app(configured)) as client:
        yield client, f"/v1/releases/{release.release_id}/dictionary"


def test_headword_definitions_survive_frequent_earlier_sentences(settings, public_repo, tmp_path):
    gloss = (
        '<W id="gloss"><FORM kindOf="original">lima</FORM>'
        '<TRANSL xml:lang="eng" kindOf="gloss">NUM</TRANSL></W>'
    )
    stories = [("lima waco", _sense(f"Story {n}.")) for n in range(30)]
    stories[0] = ("lima waco", _sense("Story 0.") + gloss)
    long_entry = _sense("five") + "".join(_sense(f"sense {n}", alternate=True) for n in range(20))
    corpora = {
        "AStories": stories,
        "YDictionary": [("lima", long_entry), ("waco", "")],
        "ZDictionary": [("lima", _sense("hand") + _sense("五", "zho"))],
    }
    with _corpora(settings, public_repo, tmp_path, corpora) as (client, url):
        query = {"q": "lima", "language_id": "lang_amis", "match": "exact"}
        item = client.get(url, params=query).json()["items"][0]
        texts = [meaning["text"] for meaning in item["meanings"]]
        assert texts[:4] == ["five", "hand", "五", "sense 0"]
        assert len(texts) == 12
        assert "NUM" in texts[8:]
        assert not any(text.startswith("Story") for text in texts)
        assert {"corpus_ydictionary", "corpus_zdictionary"} <= set(item["corpus_ids"])
        assert all(example["token_count"] == 2 for example in item["examples"])

        scoped = client.get(url, params={**query, "corpus_id": "corpus_zdictionary"}).json()
        assert [meaning["text"] for meaning in scoped["items"][0]["meanings"]] == ["hand", "五"]
        chinese = client.get(url, params={**query, "translation_language": "zho"}).json()
        assert chinese["items"][0]["meanings"][0] == {"text": "五", "xml_lang": "zho"}
        # Nothing is in French, so the entry shows what it has and says in which language.
        french = client.get(url, params={**query, "translation_language": "fra"}).json()
        assert french["items"][0]["meanings"] == item["meanings"]


def test_exact_matches_lead_and_common_words_come_first(settings, public_repo, tmp_path):
    rows = [("'a'am", _sense("watery rice"))] * 9 + [("ranom", _sense("water"))] * 2
    rows += [("nanom", _sense("water"))] * 5 + [("nanomen", _sense("to water a field"))] * 3
    with _corpora(settings, public_repo, tmp_path, {"Words": rows}) as (client, url):

        def words(q, match, direction, **scope):
            found, cursor = [], None
            while True:  # One result per page, so every page boundary is crossed.
                query = {"q": q, "match": match, "direction": direction, "limit": 1, **scope}
                query |= {"language_id": "lang_amis", "translation_language": "eng"}
                page = client.get(url, params=query | ({"cursor": cursor} if cursor else {}))
                found += [item["headword"] for item in page.json()["items"]]
                cursor = page.json()["next_cursor"]
                if not cursor:
                    return found

        ranked = ["nanom", "ranom", "'a'am", "nanomen"]
        assert words("water", "contains", "translation") == ranked
        assert words("water", "contains", "translation", corpus_id="corpus_words") == ranked
        assert words("water", "exact", "translation") == ranked[:2]
        assert words("nanom", "prefix", "formosan") == ["nanom", "nanomen"]
        assert words("anom", "contains", "formosan") == ["nanom", "nanomen", "ranom"]
        # The fixture corpus adds lima and rima. Equally common words are in alphabetical order.
        everything = ["'a'am", "nanom", "lima", "nanomen", "ranom", "rima"]
        assert words("m", "contains", "formosan") == everything


def test_sentences_with_the_complete_word_come_first(settings, public_repo, tmp_path):
    rows = [
        (form, _sense("story")) for form in ("malima ako", "lima ako", "limaay ako", "ako lima")
    ]
    with _corpora(settings, public_repo, tmp_path, {"Words": rows}) as (client, url):
        url = url.replace("/dictionary", "/concordance")

        def sentences(**changes):
            found, cursor = [], None
            while True:  # One result per page, so every page boundary is crossed.
                query = {"q": "lima", "match": "contains", "corpus_id": "corpus_words"}
                query |= {"language_id": "lang_amis", "limit": 1, **changes}
                page = client.get(url, params=query | ({"cursor": cursor} if cursor else {}))
                found += [item["original"] for item in page.json()["items"]]
                cursor = page.json()["next_cursor"]
                if not cursor:
                    return found

        assert sentences() == ["lima ako", "ako lima", "malima ako", "limaay ako"]
        assert sentences(match="prefix") == ["lima ako", "ako lima", "limaay ako"]
        assert sentences(match="exact") == ["lima ako", "ako lima"]
        assert sentences(requirement="translation") == sentences()
        assert sentences(requirement="audio") == []
        # A phrase has no complete-word group, so its sentences keep source order.
        assert sentences(q="a ako") == ["malima ako", "lima ako"]


@pytest.mark.parametrize("value", ["nan", "inf", "-inf", "0", "-1"])
def test_nonfinite_configuration_is_rejected(monkeypatch, value):
    monkeypatch.setenv("KAKARAYAN_QUERY_TIMEOUT_SECONDS", value)
    with pytest.raises(ValueError, match="positive number"):
        Settings.from_environment()
