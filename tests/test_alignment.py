"""Exercise opt-in timing without downloading models or using a user's recording."""

from __future__ import annotations

import hashlib
import json
import sys
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from beatwright import alignment
from beatwright.alignment import inference, models, runtime
from beatwright.lyrics.app import create_app
from beatwright.model import JsonObject
from beatwright.project import (
    ConflictError,
    add_track,
    import_lyrics_text,
    init_project,
    load_project,
    relink_audio,
)

pytestmark = pytest.mark.integration

API = "/api/alignment/"
REQUEST = {"revision": 1, "text": "two words", "language": "en", "divisor": 2}


@pytest.fixture
def song(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    directory = tmp_path / "project"
    init_project(directory, "Song")
    audio = directory / "song.wav"
    audio.write_bytes(b"song")
    relink_audio(directory, 0, audio)
    monkeypatch.setattr(alignment, "duration", lambda *_: 3000)
    return directory


def prediction(audio: Path, language: str, task: alignment.Task, request: JsonObject) -> JsonObject:
    assert request["sustains"] is True
    return {
        "schema_version": 1,
        "alignment": {"language": language, "audio_sha256": runtime.digest(audio)},
        "phrases": [
            [
                {"text": "two", "onset_ms": 490, "release_ms": 962, "flags": ["check_lyrics"]},
                {"text": "words", "onset_ms": 1009, "release_ms": 1508, "flags": []},
            ]
        ],
    }


def client(directory: Path, automatic: bool = True) -> TestClient:
    return TestClient(
        create_app(directory, automatic=automatic),
        base_url="http://127.0.0.1:8766",
        client=("127.0.0.1", 50000),
    )


def wait_for_job(http: TestClient, job: str) -> JsonObject:
    for _ in range(200):
        response = http.get(API + "jobs/" + job)
        assert response.status_code == 200
        status = response.json()
        if status["state"] != "running":
            assert isinstance(status, dict)
            return status
        time.sleep(0.01)
    pytest.fail("Timing did not finish")


def test_draft_requires_matching_audio_and_revision(
    song: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(alignment, "predict", prediction)
    before = load_project(song)
    draft = alignment.align(song, 1, "two words", "en")
    assert load_project(song) == before
    assert draft.summary() == {"language": "en", "divisor": 2, "words": 2, "lines": 1, "flags": 1}
    assert [(w["onset_ms"], w["release_ms"]) for w in json.loads(draft.document)["phrases"][0]] == [
        (500, 1000),
        (1000, 1500),
    ]
    audio = song / "song.wav"
    audio.write_bytes(b"also")
    with pytest.raises(ValueError, match="different recording"):
        draft.apply()
    assert load_project(song) == before
    audio.write_bytes(b"song")
    relink_audio(song, 1, audio)
    with pytest.raises(ConflictError):
        draft.apply()
    with pytest.raises(ConflictError):
        alignment.align(song, 1, "words", "en")


def test_no_network_or_project_write_without_setup(
    song: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        models, "install_runtime", lambda *_args, **_kwargs: pytest.fail("unexpected setup")
    )
    before = load_project(song)
    assert not alignment.status("ja")["ready"]
    assert not runtime.storage().exists()
    with pytest.raises(ValueError, match="setup pt-BR"):
        alignment.align(song, 1, "uma voz", "pt-BR")
    with pytest.raises(ValueError, match="Offline"):
        alignment.prepare("ja", offline=True)
    with pytest.raises(ValueError, match="5,000"):
        alignment.align(song, 1, "a" * 5001, "en", install=True)
    with pytest.raises(ValueError, match="pt-BR"):
        alignment.align(song, 1, "time", "other", install=True)
    with pytest.raises(ValueError, match="beat grid"):
        alignment.align(song, 1, "time", "en", divisor=0, install=True)
    outside = song.parent / "song.wav"
    outside.write_bytes(b"other")
    (song / "song.wav").unlink()
    (song / "song.wav").symlink_to(outside)
    with pytest.raises(ValueError, match="inside"):
        alignment.align(song, 1, "time", "en", local_only=True, install=True)
    assert load_project(song) == before


def test_editor_requires_consent_and_saves_only_on_apply(
    song: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = load_project(song)
    calls: list[str] = []
    monkeypatch.setattr(alignment, "prepare", lambda language, **_: calls.append(language))
    monkeypatch.setattr(alignment, "predict", prediction)
    with client(song, False) as http:
        assert http.get(API + "status?language=en").status_code == 404
        assert http.post(API + "start", json=REQUEST).status_code == 404
    with client(song) as http:
        assert http.get("/api/lyrics-state").json()["project"]["auto_timing"]
        assert http.get(API + "status?language=en").json()["download_bytes"] > 2_000_000_000
        for field in ({"install": "yes"}, {"audio": "song.wav"}, {"source": "."}):
            assert http.post(API + "start", json={**REQUEST, **field}).status_code == 400
        first = http.post(API + "start", json=REQUEST).json()["job"]
        assert wait_for_job(http, first)["state"] == "ready"
        assert not calls
        assert http.post(API + "cancel", json={"job": first}).status_code == 200
        assert http.post(API + "apply", json={"job": first, "revision": 1}).status_code == 400
        job = http.post(API + "start", json={**REQUEST, "install": True}).json()["job"]
        status = wait_for_job(http, job)
        assert calls == ["en"]
        assert status["state"] == "ready" and status["flags"] == 1
        assert "two words" not in json.dumps(status)
        assert load_project(song) == before
        assert http.post(API + "apply", json={"job": job, "revision": 2}).status_code == 409
        result = http.post(API + "apply", json={"job": job, "revision": 1})
        assert result.status_code == 200, result.text
        assert load_project(song)[1]["phrases"][0]["words"][0]["onset_ms"] == 500
        assert http.post(API + "apply", json={"job": job, "revision": 1}).status_code == 400
        assert http.post("/api/history/undo", json={"revision": 2}).status_code == 200
        assert load_project(song)[1] == {**before[1], "revision": 3}


def test_cancelling_a_running_worker_keeps_the_project(
    song: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = threading.Event()
    stopped = threading.Event()

    def worker(audio: Path, language: str, task: alignment.Task, request: JsonObject) -> JsonObject:
        task.report("Matching")
        started.set()
        try:
            task.run([sys.executable, "-I", "-c", "import time; time.sleep(20)"], song)
        finally:
            stopped.set()
        raise AssertionError

    monkeypatch.setattr(alignment, "predict", worker)
    before = load_project(song)
    with client(song) as http:
        job = http.post(API + "start", json=REQUEST).json()["job"]
        assert started.wait(3)
        assert http.post(API + "start", json=REQUEST).status_code == 409
        assert http.post(API + "cancel", json={"job": job}).status_code == 200
        assert stopped.is_set()
        assert wait_for_job(http, job)["state"] == "cancelled"
        assert http.post(API + "apply", json={"job": job, "revision": 1}).status_code == 400
    assert load_project(song) == before


def test_offline_setup_rejects_corruption_and_recovers(
    song: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(models, "install_runtime", lambda *_args, **_opts: None)
    monkeypatch.setattr(models, "installed", lambda _: True)
    asset = models.Asset("music/vocab.json", 4, hashlib.sha256(b"good").hexdigest())
    monkeypatch.setattr(models, "LATIN", (asset,))
    source = song.parent / "source"
    local = source / asset.name
    local.parent.mkdir(parents=True)
    target = runtime.storage() / "models" / asset.name
    local.write_bytes(b"oops")
    with pytest.raises(ValueError, match="Checksum"):
        alignment.prepare("pt-BR", source=source, offline=True)
    assert not target.exists()
    local.write_bytes(b"good")
    assert alignment.prepare("pt-BR", source=source, offline=True)["ready"]
    target.write_bytes(b"bad!")
    assert not alignment.status("pt-BR", verify=True)["ready"]
    assert alignment.prepare("pt-BR", source=source, offline=True)["ready"]
    assert target.read_bytes() == b"good"
    assert alignment.status("en")["download_bytes"] == sum(a.size for a in models.SEPARATION)
    with runtime.exclusive(runtime.storage()), pytest.raises(ValueError, match="Another"):
        alignment.prepare("pt-BR", offline=True)


def test_audio_cache_checks_contents_and_excludes_lyrics(
    song: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    def worker(root: Path, task: alignment.Task, payload: JsonObject) -> JsonObject:
        calls.append(payload["action"])
        assert "text" not in payload
        (Path(payload["cache"]) / "bert8.npy").write_bytes(b"features")
        return {}

    monkeypatch.setattr(inference, "_worker", worker)
    monkeypatch.setattr(inference, "status", lambda *_args, **_opts: {"ready": True})
    audio = song / "song.wav"
    params = {"audio": str(audio), "audio_sha256": runtime.digest(audio), "language": "pt-BR"}
    task = alignment.Task()
    with runtime.exclusive(runtime.storage()):
        folder = inference._features(runtime.storage(), task, params)
        assert inference._features(runtime.storage(), task, params) == folder
        assert calls == ["features"]
        (folder / "bert8.npy").write_bytes(b"tampered")
        with pytest.raises(ValueError, match="Damaged"):
            inference._features(runtime.storage(), task, params)
        params["audio_sha256"] = "0" * 64
        with pytest.raises(ValueError, match="changed"):
            inference._features(runtime.storage(), task, params)
        assert list(folder.parent.iterdir()) == [folder]


def test_worker_progress_cannot_echo_lyrics_or_diagnostics(tmp_path: Path) -> None:
    messages: list[str] = []
    code, out, _ = alignment.Task(messages.append).run(
        [
            sys.executable,
            "-I",
            "-c",
            "import sys\n"
            "print('private lyric', file=sys.stderr)\n"
            "print('progress voice 55', file=sys.stderr)\n"
            "print('progress mix 110', file=sys.stderr)\n"
            "print('progress phonemes 100', file=sys.stderr)\n"
            "print('progress mix 87', file=sys.stderr)\n"
            "print('{}')",
        ],
        tmp_path,
        worker_progress=True,
    )
    assert code == 0 and json.loads(out) == {}
    assert messages == [
        "Separating vocals · 55%",
        "Analyzing the vocal track · 100%",
        "Analyzing the full mix · 87%",
    ]


def test_missing_ffmpeg_is_reported_before_installation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", "")
    monkeypatch.setattr(alignment, "prepare", lambda *_args, **_opts: pytest.fail("setup"))
    directory = tmp_path / "project"
    init_project(directory, "Song")
    audio = directory / "song.wav"
    audio.write_bytes(b"song")
    relink_audio(directory, 0, audio)
    with pytest.raises(ValueError, match="FFmpeg and ffprobe"):
        alignment.align(directory, 1, "two words", "en", install=True)


def test_tabs_can_discard_and_apply_their_own_drafts(
    song: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(alignment, "predict", prediction)
    first, second = "1" * 32, "2" * 32
    with client(song) as http:
        for token in (first, second):
            response = http.post(API + "start", json={**REQUEST, "job": token})
            assert response.json() == {"job": token}
            assert wait_for_job(http, token)["state"] == "ready"
        assert http.post(API + "start", json={**REQUEST, "job": first}).status_code == 409
        assert http.post(API + "cancel", json={"job": second}).status_code == 200
        assert wait_for_job(http, first)["words"] == 2
        assert http.post(API + "apply", json={"revision": 1, "job": first}).status_code == 200
        assert wait_for_job(http, first)["state"] == "error"
        assert http.post(API + "cancel", json={"job": first}).status_code == 200


def test_cancel_before_start_prevents_late_setup(
    song: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        alignment, "prepare", lambda *_args, **_kwargs: pytest.fail("unexpected setup")
    )
    job = "a" * 32
    with client(song) as http:
        for _ in range(2):
            assert http.post(API + "cancel", json={"job": job}).json()["cancelled"]
        response = http.post(API + "start", json={**REQUEST, "job": job, "install": True})
        assert response.status_code == 409
        assert http.post(API + "start", json={**REQUEST, "job": "bad"}).status_code == 400
        assert load_project(song)[0]["revision"] == 1


def test_auto_timing_fills_only_the_selected_empty_track(
    song: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(alignment, "predict", prediction)
    full = add_track(song, 1, "Other")["track"]["id"]
    import_lyrics_text(song, 2, full, "old")
    empty = add_track(song, 3, "Vocals", role="choir")["track"]
    before = load_project(song)
    with client(song) as http:
        job = http.post(API + "start", json={**REQUEST, "revision": 4}).json()["job"]
        assert wait_for_job(http, job)["state"] == "ready"
        apply = {"job": job, "revision": 4}
        for invalid in (full, "missing"):
            assert http.post(API + "apply", json={**apply, "track_id": invalid}).status_code == 400
            assert load_project(song) == before
        assert http.post(API + "apply", json={**apply, "track_id": empty["id"]}).status_code == 200
        updated, lyrics = load_project(song)
        assert updated["tracks"] == [before[0]["tracks"][0], {**empty, "language": "en"}]
        assert lyrics["phrases"][0] == before[1]["phrases"][0]
        assert lyrics["phrases"][1]["track_id"] == empty["id"]
        assert http.post("/api/history/undo", json={"revision": 5}).status_code == 200
        undo = load_project(song)
        assert (
            undo[0]["tracks"] == before[0]["tracks"] and undo[1]["phrases"] == before[1]["phrases"]
        )
