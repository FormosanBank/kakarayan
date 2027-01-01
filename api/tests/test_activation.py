from __future__ import annotations

import fcntl
import json
import os
import subprocess
from collections import namedtuple

import pytest
from backports import zstd
from fastapi.testclient import TestClient

from api.app import create_app
from api.contracts import READ_MODEL_VERSION
from api.prepare_release import prepare_release, prune_generations
from api.release import ReleaseError, load_release
from api.store import CorpusStore
from publisher.build import build_release


def test_release_is_fully_prepared_before_startup(release, settings, tmp_path) -> None:
    root = tmp_path / "data"
    database = root / "current" / "formosanbank.sqlite"
    active = root / "current" / "release-manifest.json"
    prepare_release(str(release.output / "release-manifest.json"), root)
    configured = type(settings)(
        manifest_path=active,
        database_path=database,
        expected_sha256=None,
        cors_origins=(),
    )
    state = load_release(configured)
    assert state.manifest["release_id"] == release.release_id
    assert json.loads(active.read_text())["release_id"] == release.release_id


def test_previous_immutable_release_can_be_reactivated(
    release, settings, public_repo, tmp_path
) -> None:
    source = next(public_repo.glob("Corpora/*/XML/*.xml"))
    source.write_text(source.read_text().replace("toki rima", "toki rima o"))
    subprocess.run(["git", "-C", str(public_repo), "add", "."], check=True)
    environment = {
        **os.environ,
        "GIT_AUTHOR_DATE": "2024-01-03T03:04:05+00:00",
        "GIT_COMMITTER_DATE": "2024-01-03T03:04:05+00:00",
    }
    subprocess.run(
        ["git", "-C", str(public_repo), "commit", "-qm", "second fixture"],
        check=True,
        env=environment,
    )
    second = build_release(public_repo, tmp_path / "second-release")
    root = tmp_path / "active"
    database = root / "current" / "formosanbank.sqlite"
    active = root / "current" / "release-manifest.json"
    prepare_release(str(second.output / "release-manifest.json"), root)
    assert json.loads(active.read_text())["release_id"] == second.release_id
    second_state = load_release(
        type(settings)(
            manifest_path=active,
            database_path=database,
            expected_sha256=None,
            cors_origins=(),
        )
    )
    with CorpusStore(second_state, settings) as running_store:
        prepare_release(str(release.output / "release-manifest.json"), root)
        configured = type(settings)(
            manifest_path=active,
            database_path=database,
            expected_sha256=None,
            cors_origins=(),
        )
        running_store.check_ready()
        assert running_store.release_id == second.release_id
        assert running_store.state.database_path.parent.name == second.release_id
        assert load_release(configured).manifest["release_id"] == release.release_id


def test_open_pages_keep_the_previous_release_during_a_rollout(
    release, settings, public_repo, tmp_path
) -> None:
    root = tmp_path / "data"
    prepare_release(str(release.output / "release-manifest.json"), root)
    source = next(public_repo.glob("Corpora/*/XML/*.xml"))
    source.write_text(source.read_text().replace("toki rima", "toki rima o"))
    subprocess.run(["git", "-C", str(public_repo), "commit", "-qam", "second"], check=True)
    second = build_release(public_repo, tmp_path / "second", include_prepared=False)
    prepare_release(str(second.output / "release-manifest.json"), root)
    configured = type(settings)(
        manifest_path=root / "current" / "release-manifest.json",
        database_path=root / "current" / "formosanbank.sqlite",
        expected_sha256=None,
        cors_origins=(),
        previous_directory=root / "previous",
    )

    def originals(client, release_id):
        response = client.get(
            f"/v1/releases/{release_id}/concordance",
            params={"q": "toki", "language_id": "lang_amis", "match": "contains"},
        )
        assert response.status_code == 200
        assert response.headers["x-kakarayan-release"] == release_id
        assert response.json()["release_id"] == release_id
        return [item["original"] for item in response.json()["items"]]

    with TestClient(create_app(configured)) as client:
        ready = client.get("/readyz").json()
        assert ready["release_id"] == second.release_id
        assert ready["releases"] == [second.release_id, release.release_id]
        assert originals(client, second.release_id) == ["toki rima o"]
        assert originals(client, release.release_id) == ["toki rima"]
        missing = "/v1/releases/fb-20200101-abcdef1/summaries?language_id=lang_amis"
        assert client.get(missing).status_code == 404

    # A previous release from another read model stays on disk for rollback only.
    manifest = root / "previous" / "release-manifest.json"
    manifest.write_text(
        json.dumps(
            {**json.loads(manifest.read_text()), "read_model_version": READ_MODEL_VERSION - 1}
        )
    )
    with TestClient(create_app(configured)) as client:
        assert client.get("/readyz").json()["releases"] == [second.release_id]


def test_activation_rejects_low_disk_wrong_owner_and_concurrent_writer(
    release, tmp_path, monkeypatch
):
    root = tmp_path / "data"
    root.mkdir()
    source = str(release.output / "release-manifest.json")
    usage = namedtuple("Usage", "total used free")
    with monkeypatch.context() as patch:
        patch.setattr("api.prepare_release.shutil.disk_usage", lambda _root: usage(100, 99, 1))
        with pytest.raises(ReleaseError, match="Not enough free disk"):
            prepare_release(source, root)
    assert not (root / "current").exists()
    with monkeypatch.context() as patch:
        patch.setattr("api.prepare_release.os.geteuid", lambda: root.stat().st_uid + 1)
        with pytest.raises(ReleaseError, match="owned by"):
            prepare_release(source, root)
    with (root / ".activation.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(ReleaseError, match="Another release activation"):
            prepare_release(source, root)


@pytest.mark.parametrize("failure", ["download", "validation", "durability", "selection"])
def test_failed_activation_never_changes_current_generation(
    release, tmp_path, monkeypatch, failure
):
    root = tmp_path / "data"
    original = root / "generations" / "old"
    original.mkdir(parents=True)
    (original / "release-manifest.json").write_text('{"release_id":"old"}')
    (root / "current").symlink_to("generations/old")

    def fail(*_args, **_kwargs):
        raise ReleaseError("injected failure")

    target = {
        "download": "_acquire",
        "validation": "_validate_generation",
        "durability": "_sync_directory",
        "selection": "_select_generation",
    }[failure]
    monkeypatch.setattr(f"api.prepare_release.{target}", fail)
    with pytest.raises(ReleaseError, match="injected failure"):
        prepare_release(str(release.output / "release-manifest.json"), root)
    assert (root / "current").resolve() == original
    assert not list(root.glob(".staging-*"))


@pytest.mark.parametrize("damage", ["truncated", "changed", "extended"])
def test_activation_keeps_only_bytes_that_match_the_manifest(public_repo, tmp_path, damage):
    release = build_release(
        public_repo, tmp_path / "release", compress_database=True, release_only=True
    )
    archive = release.output / "formosanbank.sqlite.zst"
    body = archive.read_bytes()
    archive.write_bytes(
        {
            "truncated": body[:-100],
            "changed": body[:-40] + bytes(40),
            "extended": body + b"more",
        }[damage]
    )
    root = tmp_path / "data"
    with pytest.raises((ReleaseError, EOFError, zstd.ZstdError)):
        prepare_release(str(release.output / "release-manifest.json"), root)
    assert not (root / "current").exists()
    assert not list(root.glob(".staging-*"))
    archive.write_bytes(body)
    assert prepare_release(str(release.output / "release-manifest.json"), root).is_dir()


def test_prune_keeps_only_the_selected_generations(tmp_path):
    root = tmp_path / "data"
    generations = root / "generations"
    names = [f"fb-2024010{day}-1234567abcde" for day in range(1, 5)]
    for name in (*names, "operator-notes"):
        (generations / name).mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (generations / "fb-20240109-1234567abcde").symlink_to(outside)
    (root / "formosanbank.sqlite").write_bytes(b"flat")

    with pytest.raises(ReleaseError, match="must name a retained generation"):
        prune_generations(root)
    (root / "current").symlink_to("generations/fb-20240199-1234567abcde")
    with pytest.raises(ReleaseError, match="must name a retained generation"):
        prune_generations(root)
    assert all((generations / name).is_dir() for name in names)

    (root / "current").unlink()
    (root / "current").symlink_to(f"generations/{names[3]}")
    (root / "previous").symlink_to(f"generations/{names[1]}")
    with (root / ".activation.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with pytest.raises(ReleaseError, match="Another release activation"):
            prune_generations(root)

    assert prune_generations(root) == [names[0], names[2]]
    assert {path.name for path in generations.iterdir()} == {
        names[1],
        names[3],
        "operator-notes",
        "fb-20240109-1234567abcde",
    }
    assert outside.is_dir() and (root / "formosanbank.sqlite").exists()
    assert prune_generations(root) == []


def test_retained_generation_reactivation_needs_no_download(release, tmp_path, monkeypatch):
    root = tmp_path / "data"
    source = str(release.output / "release-manifest.json")
    first = prepare_release(source, root)

    def fail(*_args, **_kwargs):
        raise AssertionError("a retained generation was downloaded again")

    monkeypatch.setattr("api.prepare_release._acquire", fail)
    assert prepare_release(source, root) == first


def test_failed_restart_can_recover_the_retained_generation(release, settings, tmp_path):
    root = tmp_path / "data"
    source = str(release.output / "release-manifest.json")
    prepare_release(source, root)
    configured = type(settings)(
        manifest_path=root / "current" / "release-manifest.json",
        database_path=root / "current" / "formosanbank.sqlite",
        expected_sha256=None,
        cors_origins=(),
    )
    with TestClient(create_app(configured)) as old:
        query = f"/v1/releases/{release.release_id}/dictionary"
        params = {"q": "lima", "language_id": "lang_amis", "match": "exact"}
        baseline = old.get(query, params=params).json()
        broken = root / "generations" / "broken"
        broken.mkdir()
        (broken / "release-manifest.json").write_text("{}")
        replacement = root / "replacement"
        replacement.symlink_to("generations/broken")
        replacement.replace(root / "current")
        with TestClient(create_app(configured)) as failed:
            assert failed.get("/readyz").status_code == 503
        assert old.get(query, params=params).json() == baseline
        prepare_release(source, root)
        with TestClient(create_app(configured)) as recovered:
            assert recovered.get("/readyz").json()["release_id"] == release.release_id
            assert recovered.get(query, params=params).json() == baseline
