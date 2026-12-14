from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from fractions import Fraction
from pathlib import Path
from time import monotonic, sleep
from typing import Self

import pytest
from fastapi.testclient import TestClient
from pytest import MonkeyPatch

from beatwright.model import JsonObject
from beatwright.preview.app import create_app
from beatwright.project import init_project

pytestmark = pytest.mark.integration


def test_preview_serves_renderer_and_rejects_editing(tmp_path: Path) -> None:
    init_project(tmp_path / "project", "Preview")
    app = create_app(tmp_path / "project")
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)) as client:
        page = client.get("/")
        assert page.status_code == 200
        assert "preview.js" in page.text
        assert "create-form" not in page.text
        assert client.get("/preview/preview.js").status_code == 200
        assert client.get("/studio/app.js").status_code == 404
        assert client.get("/api/state").status_code == 404
        assert client.get("/api/scenes").status_code == 404
        assert client.patch("/api/settings", json={}).status_code == 404
        assert client.post("/api/tracks", json={}).status_code == 404


def test_compiled_preview_binds_frame_clock_and_generation(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    directory = tmp_path / "project"
    audio = tmp_path / "song.ogg"
    original = b"original project audio"
    audio.write_bytes(original)
    init_project(directory, "Compiled preview", audio=audio)
    digest = "a" * 64
    events = []

    def verify(timeline: Path, artwork: Path, **kwargs: object) -> None:
        assert artwork == directory
        assert kwargs["expected_sha256"] == digest
        events.append("verified")

    class Session:
        duration_ms = 100
        canvas = (960, 540)
        manifest_sha256 = digest

        def __init__(self: Self, timeline: Path, *, expected_sha256: str, idle_bytes: int) -> None:
            assert idle_bytes == 40 << 20
            assert expected_sha256 == digest
            assert events == ["verified"]

        def sample(self: Self, time: Fraction, *, stop: Callable[[], bool]) -> JsonObject:
            assert not stop()
            events.append(time)
            return {
                "composition_profile": "encoded_srgb_source_over_v1",
                "passes": [],
                "drawables": [],
            }

        def close(self: Self) -> None:
            events.append("closed")

    monkeypatch.setattr("beatwright.preview.app.verify_timeline", verify)
    monkeypatch.setattr("beatwright.preview.app.TimelineSession", Session)
    monkeypatch.setattr("beatwright.runtime.engine.engine_identity", lambda: {"signed": "engine"})
    app = create_app(directory, timeline=tmp_path / "timeline", timeline_sha256=digest)
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)) as client:
        deadline = monotonic() + 3
        while True:
            state = client.get("/api/preview-state").json()
            if state["build"]["current"]:
                break
            assert monotonic() < deadline
            sleep(0.01)
        assert state["timeline"] == {
            "canvas": [960, 540],
            "duration_ms": 100,
            "manifest_sha256": digest,
            "audio_sha256": hashlib.sha256(original).hexdigest(),
        }
        audio.write_bytes(b"changed after publication")
        build = state["build"]["id"]
        assert build != digest
        assert client.get("/api/media/audio", params={"build": build}).content == original
        args = {"build": "b" * 64, "numerator": "1", "denominator": "2"}
        assert client.get("/api/timeline-frame", params=args).status_code == 409
        args["build"] = build
        response = client.get("/api/timeline-frame", params=args)
        assert response.status_code == 200
        assert all(response.json()[field] == value for field, value in args.items())
        cached = client.get("/api/timeline-frame", params=args)
        assert cached.status_code == 200
        assert cached.json() == response.json()
        assert client.patch("/api/settings", json={}).status_code == 404
    assert events == ["verified", Fraction(1, 2), "closed"]


def test_preview_refuses_a_replaced_configured_timeline_before_loading(tmp_path: Path) -> None:
    from beatwright.project import _write_json

    directory = tmp_path / "project"
    project = init_project(directory, "Timeline")
    project["compiled_timeline"] = {"directory": "first", "sha256": "a" * 64}
    _write_json(directory / "project.json", project)
    app = create_app(
        directory,
        timeline=directory / "first",
        timeline_sha256="a" * 64,
        require_configured=True,
    )
    project["compiled_timeline"] = {"directory": "second", "sha256": "b" * 64}
    _write_json(directory / "project.json", project)

    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
        deadline = monotonic() + 3
        while True:
            state = client.get("/api/preview-state").json()
            if state["errors"]:
                break
            assert monotonic() < deadline
            sleep(0.01)
    assert not state["build"]["current"]
    assert "Configured timeline changed" in state["errors"]["timeline"]["message"]


def test_missing_media_is_reported_on_the_state(tmp_path: Path) -> None:
    directory = tmp_path / "project"
    init_project(directory, "Missing media", scaffold=True)
    path = directory / "project.json"
    project = json.loads(path.read_text(encoding="utf-8"))
    project["media"]["audio_path"] = "media/absent.wav"
    path.write_text(json.dumps(project), encoding="utf-8")
    app = create_app(directory)
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)) as client:
        deadline = monotonic() + 10
        state = client.get("/api/preview-state").json()
        while not state["errors"] and monotonic() < deadline:
            sleep(0.1)
            state = client.get("/api/preview-state").json()
        assert "absent.wav" in state["errors"]["project"]["message"]


def test_preview_state_ships_only_requested_fields(tmp_path: Path) -> None:
    directory = tmp_path / "project"
    init_project(directory, "Fields", scaffold=True)
    app = create_app(directory)
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)) as client:
        deadline = monotonic() + 10
        while not client.get("/api/preview-state").json()["build"]["current"]:
            assert monotonic() < deadline
            sleep(0.1)
        full = client.get("/api/preview-state")
        slim = client.get(
            "/api/preview-state",
            params={"fields": "build,project.name,project.canvas"},
        )
        assert set(slim.json()) == {"build", "project"}
        assert set(slim.json()["project"]) == {"name", "canvas"}
        assert len(slim.content) < len(full.content)
