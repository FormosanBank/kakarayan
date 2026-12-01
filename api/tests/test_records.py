import json
import sqlite3
import subprocess
from contextlib import closing
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from api.config import Settings
from api.dictionary_evidence import load_evidence
from api.records import DETAIL_MAX_BYTES, DETAIL_MAX_ROWS, sentence_detail
from publisher.build import build_release
from publisher.tables import TABLE_COLUMNS


def test_record_expansion_has_constant_query_count_and_explicit_bounds(settings):
    with closing(sqlite3.connect(settings.database_path)) as connection, connection:
        connection.row_factory = sqlite3.Row
        identifier = connection.execute("SELECT parent_id FROM words LIMIT 1").fetchone()[0]
        statements = []
        connection.set_trace_callback(statements.append)
        small = sentence_detail(connection, identifier)
        small_count = len(statements)
        assert not small["detail_truncated"]
        columns = TABLE_COLUMNS["words"]
        rest = ",".join(f'"{column}"' for column in columns[1:])
        connection.executemany(
            f"INSERT INTO words SELECT ?,{rest} FROM words WHERE parent_id=? LIMIT 1",
            [(f"word_test_{index}", identifier) for index in range(3000)],
        )
        statements.clear()
        record = sentence_detail(connection, identifier)
        assert len(statements) <= small_count + 1
        assert record["detail_truncated"]
        assert len(record["words"]) < DETAIL_MAX_ROWS
        assert record["source_path"] and record["xml_id"]
        assert len(json.dumps(record).encode()) < DETAIL_MAX_BYTES
        connection.execute(
            "UPDATE forms SET text=? WHERE owner_type='sentence' AND owner_id=?",
            ("測試" * 500_000, identifier),
        )
        record = sentence_detail(connection, identifier)
        assert record["detail_truncated"]
        assert len(json.dumps(record).encode()) < DETAIL_MAX_BYTES


def test_dictionary_evidence_is_batched_over_headwords(settings):
    with closing(sqlite3.connect(settings.database_path)) as connection:
        connection.row_factory = sqlite3.Row
        statements = []
        connection.set_trace_callback(statements.append)
        for heads in [["lima"], ["lima", "waco", "rima"]]:
            statements.clear()
            evidence, examples = load_evidence(
                connection, heads, ["t.language_id=?"], ["lang_amis"], None, {}
            )
            assert len(statements) <= 6
            assert set(evidence) == set(heads)
            assert len(examples) <= 2 * len(heads)
            assert evidence["lima"]["meanings"]


def test_headword_definitions_survive_frequent_earlier_sentences(settings, public_repo, tmp_path):
    first = public_repo / "Corpora" / "TestCorpus"
    source = (first / "XML" / "fixture.xml").read_text()
    header = source[: source.index("<AUDIO")]

    def sense(text, language="eng", alternate=False):
        version = ' ver="alt"' if alternate else ""
        return f'<TRANSL xml:lang="{language}"{version}>{text}</TRANSL>'

    def add(corpus, text_id, rows):
        folder = public_repo / "Corpora" / corpus / "XML"
        folder.mkdir(parents=True, exist_ok=True)
        (folder.parent / "README.md").write_bytes((first / "README.md").read_bytes())
        body = "".join(
            f'<S id="{text_id}-{index}"><FORM kindOf="original">{form}</FORM>{senses}</S>'
            for index, (form, senses) in enumerate(rows)
        )
        (folder / f"{text_id}.xml").write_text(
            header.replace('id="fixture"', f'id="{text_id}"') + body + "</TEXT>"
        )

    gloss = (
        '<W id="gloss"><FORM kindOf="original">lima</FORM>'
        '<TRANSL xml:lang="eng" kindOf="gloss">NUM</TRANSL></W>'
    )
    stories = [("lima waco", sense(f"Story {n}.")) for n in range(30)]
    stories[0] = ("lima waco", sense("Story 0.") + gloss)
    add("AStories", "stories", stories)
    long_entry = sense("five") + "".join(sense(f"sense {n}", alternate=True) for n in range(20))
    add("YDictionary", "headwords", [("lima", long_entry), ("waco", "")])
    add("ZDictionary", "entries", [("lima", sense("hand") + sense("五", "zho"))])
    subprocess.run(["git", "-C", str(public_repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(public_repo), "commit", "-qm", "dictionaries"], check=True)
    release = build_release(public_repo, tmp_path / "dictionary-release")
    configured = replace(
        settings,
        manifest_path=release.output / "release-manifest.json",
        database_path=release.output / "formosanbank.sqlite",
        expected_sha256=None,
    )
    with closing(sqlite3.connect(configured.database_path)) as database:
        assert database.execute(
            "SELECT headword, COUNT(*) FROM dictionary_entries GROUP BY headword"
        ).fetchall() == [("lima", 2)]

    with TestClient(create_app(configured)) as client:
        url = f"/v1/releases/{release.release_id}/dictionary"
        query = {"q": "lima", "language_id": "lang_amis", "match": "exact"}
        item = client.get(url, params=query).json()["items"][0]
        texts = [meaning["text"] for meaning in item["meanings"]]
        assert texts[:4] == ["five", "hand", "五", "sense 0"]
        assert len(texts) == 12
        assert texts[8] == "NUM"
        assert not any(text.startswith("Story") for text in texts)
        assert {"corpus_ydictionary", "corpus_zdictionary"} <= set(item["corpus_ids"])
        assert all(example["token_count"] == 2 for example in item["examples"])

        scoped = client.get(url, params={**query, "corpus_id": "corpus_zdictionary"}).json()
        assert [meaning["text"] for meaning in scoped["items"][0]["meanings"]] == ["hand", "五"]
        chinese = client.get(url, params={**query, "translation_language": "zho"}).json()
        assert chinese["items"][0]["meanings"][0] == {"text": "五", "xml_lang": "zho"}


@pytest.mark.parametrize("value", ["nan", "inf", "-inf", "0", "-1"])
def test_nonfinite_configuration_is_rejected(monkeypatch, value):
    monkeypatch.setenv("KAKARAYAN_QUERY_TIMEOUT_SECONDS", value)
    with pytest.raises(ValueError, match="positive number"):
        Settings.from_environment()
