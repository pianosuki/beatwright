"""The vector playback track builds, verifies and serves through the preview."""

from __future__ import annotations

import hashlib
import json
import struct
import subprocess
import sys
from pathlib import Path
from time import monotonic, sleep

import pytest
from fastapi.testclient import TestClient
from PIL import Image as PillowImage

from beatwright.compiler.config import (
    configure_scenes,
    configure_timeline_build,
    configured_timeline,
)
from beatwright.preview.app import create_app
from beatwright.preview.playback import read_playback
from beatwright.project import init_project
from beatwright.project.assets import asset_path, import_image
from beatwright.runtime.timeline import timeline_content_digest
from beatwright.targets.playback.export import PlaybackProfile, build_playback

pytestmark = pytest.mark.integration


def project(tmp_path: Path) -> Path:
    directory = tmp_path / "playback"
    init_project(directory, "playback")
    dot = tmp_path / "dot.png"
    PillowImage.new("RGBA", (4, 4), (200, 40, 40, 255)).save(dot)
    import_image(directory, 0, "dot", dot)
    (directory / "scenes" / "main.py").write_text(
        "from beatwright.author import Scene\n"
        "def build(ctx):\n"
        "    return Scene('main', ctx.canvas, ())\n",
        encoding="utf-8",
    )
    (directory / "scenes" / "spike.py").write_text(
        "from beatwright.author import Image, Timeline, Transform, at_ms\n"
        "def build_timeline(ctx):\n"
        "    dot = ctx.asset('dot')\n"
        "    return Timeline(ctx.canvas, (\n"
        "        Image('i', (at_ms(0), at_ms(2000)), 4.5, 4.5, dot,\n"
        "              transform=Transform((480, 270))),\n"
        "    ))\n",
        encoding="utf-8",
    )
    configure_scenes(directory, 1, ["scenes.main"])
    configure_timeline_build(directory, 2, "scenes.spike")
    subprocess.run(
        [
            sys.executable,
            "-m",
            "beatwright.cli",
            "compile-timeline",
            str(directory),
            "--revision",
            "3",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return directory


def test_playback_builds_pages_and_serves_the_preview(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    directory = project(tmp_path)
    timeline = configured_timeline(directory)
    assert timeline is not None
    result = build_playback(
        directory,
        directory / "playback",
        PlaybackProfile(fps=10, page_seconds=1),
        timeline=timeline,
    )
    assert result["pages"] == 2
    assert result["frames"] == 20
    manifest, manifest_sha256 = read_playback(directory / "playback", content_digest(timeline))
    assert manifest["schema"] == "beatwright.playback.v1"
    assert manifest["fps"] == 10
    assert manifest["duration_ms"] == 2000
    assert len(manifest["assets"]) == 1
    page = (directory / "playback" / "0000.bin").read_bytes()
    magic, version, start, fps, frames, drawables, assets = struct.unpack("<4sHIHHIH", page[:20])
    assert (magic, version, start, fps, frames, drawables, assets) == (
        b"BWPB",
        1,
        0,
        10,
        10,
        10,
        1,
    )
    app = create_app(
        directory,
        timeline=timeline[0],
        timeline_sha256=timeline[1],
        require_configured=True,
    )
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)) as client:
        deadline = monotonic() + 3
        while True:
            state = client.get("/api/preview-state").json()
            if state["build"]["current"]:
                break
            assert monotonic() < deadline
            sleep(0.01)
        assert state["playback"]["manifest_sha256"] == manifest_sha256
        assert state["playback"]["duration_ms"] == 2000
        served = client.get("/api/playback/manifest")
        assert served.status_code == 200
        assert served.json()["timeline_sha256"] == content_digest(timeline)
        page_response = client.get("/api/playback/0000.bin")
        assert page_response.status_code == 200
        assert page_response.content == page
        digest = manifest["assets"][0]["digest"]
        asset = client.get(f"/api/assets/{digest}")
        assert asset.status_code == 200
        assert hashlib.sha256(asset.content).hexdigest() == digest

        group = f"/api/playback/images/{digest},{digest}"
        response = client.get(group)
        assert response.status_code == 200
        assert response.content == asset.content * 2
        length = len(asset.content)
        assert response.headers["X-Image-Sizes"] == f"{length},{length}"
        assert client.get(group + ",invalid").status_code == 400
        assert client.get(group + f",{digest}" * 15).status_code == 400
        with monkeypatch.context() as limited:
            limited.setattr("beatwright.preview.app._PLAYBACK_BATCH_BYTES", length)
            assert client.get(group).status_code == 413
            assert client.get(f"/api/assets/{digest}").content == asset.content
        asset_path(directory, digest).write_bytes(b"changed")
        assert client.get(group).status_code == 400


def test_playback_rejects_a_changed_page(tmp_path: Path) -> None:
    directory = project(tmp_path)
    timeline = configured_timeline(directory)
    assert timeline is not None
    build_playback(
        directory,
        directory / "playback",
        PlaybackProfile(fps=10, page_seconds=1),
        timeline=timeline,
    )
    page = directory / "playback" / "0000.bin"
    page.write_bytes(page.read_bytes() + b"x")
    try:
        read_playback(directory / "playback", content_digest(timeline))
    except ValueError as error:
        assert "changed after the build" in str(error)
    else:
        raise AssertionError("A changed playback page was accepted")


def test_the_page_fixture_matches_the_writer() -> None:
    """The committed fixture is the contract the browser parser reads."""
    from beatwright.targets.playback.export import PlaybackProfile, _page_bytes

    frames = [
        [
            [
                1,
                0.5,
                -0.25,
                1.25,
                -0.5,
                320.0,
                240.0,
                0.125,
                0.0625,
                0.5,
                1.0,
                0.25,
                0.0,
                1.0,
            ]
        ]
    ]
    payload = _page_bytes(4000, PlaybackProfile(fps=30, page_seconds=2), frames, [7])
    fixture = Path(__file__).resolve().parent / "fixtures" / "playback" / "page.bin"
    assert payload == fixture.read_bytes()


def content_digest(timeline: tuple[Path, str]) -> str:
    manifest = json.loads((timeline[0] / "manifest.json").read_text(encoding="utf-8"))
    return timeline_content_digest(manifest)


def test_timeline_content_digest_ignores_source_provenance() -> None:
    page = {"sha256": "a" * 64, "bytes": 10, "gzip_sha256": "b" * 64, "gzip_bytes": 5}
    base = {"version": 2, "canvas": [960, 540], "fidelity": [], "pages": [page]}
    first = {**base, "source_sha256": "c" * 64}
    second = {**base, "source_sha256": "d" * 64, "artwork_manifest_sha256": "e" * 64}
    assert timeline_content_digest(first) == timeline_content_digest(second)
    changed = {**base, "pages": [{**page, "sha256": "f" * 64}]}
    assert timeline_content_digest(first) != timeline_content_digest(changed)


def test_a_rebuild_retires_old_pages_but_preserves_unowned_files(tmp_path: Path) -> None:
    directory = project(tmp_path)
    timeline = configured_timeline(directory)
    profile = PlaybackProfile(fps=10, page_seconds=1)
    build_playback(directory, directory / "playback", profile, timeline=timeline)
    output = directory / "playback"
    assert (output / "0001.bin").exists()
    build_playback(directory, output, PlaybackProfile(page_seconds=2), timeline=timeline)
    assert not (output / "0001.bin").exists()
    extra = output / "9999.bin"
    extra.write_bytes(b"unowned")
    with pytest.raises(ValueError, match="unrecognized file"):
        build_playback(directory, output, profile, timeline=timeline)
    assert extra.read_bytes() == b"unowned"


def test_playback_rejects_an_oversized_page_declaration(tmp_path: Path) -> None:
    directory = project(tmp_path)
    timeline = configured_timeline(directory)
    assert timeline is not None
    build_playback(
        directory,
        directory / "playback",
        PlaybackProfile(fps=10, page_seconds=1),
        timeline=timeline,
    )
    manifest_path = directory / "playback" / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["pages"][0]["bytes"] = 32 * 1024 * 1024 + 1
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="page metadata is invalid"):
        read_playback(directory / "playback", content_digest(timeline))


def test_playback_rejects_too_many_pages(tmp_path: Path) -> None:
    directory = project(tmp_path)
    timeline = configured_timeline(directory)
    assert timeline is not None
    build_playback(
        directory,
        directory / "playback",
        PlaybackProfile(fps=10, page_seconds=1),
        timeline=timeline,
    )
    manifest_path = directory / "playback" / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["pages"] = [manifest["pages"][0]] * 8193
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="pages are invalid"):
        read_playback(directory / "playback", content_digest(timeline))


def test_track_check_samples_at_browser_times_and_rejects_malformed_pages(tmp_path: Path) -> None:
    from beatwright.preview.playback import check_playback

    directory = project(tmp_path)
    timeline = configured_timeline(directory)
    assert timeline is not None
    track = tmp_path / "export"
    build_playback(directory, track, PlaybackProfile(fps=10, page_seconds=1), timeline=timeline)
    receipt = check_playback(track, timeline)
    assert receipt["verified"] and receipt["sample"] is None
    assert receipt["timeline_manifest_sha256"] == timeline.sha256
    assert receipt["timeline_content_sha256"] == content_digest(timeline)
    assert receipt["pages"] == 2 and receipt["frames"] == 20
    for ms, page, index, sample in (
        (0, 0, 0, 0),
        (49, 0, 0, 0),
        (50, 0, 1, 100),
        (999, 0, 9, 900),
        (1000, 1, 0, 1000),
        (1999, 1, 9, 1900),
    ):
        item = check_playback(track, timeline, at_ms=ms)["sample"]
        assert (item["page"], item["index_in_page"], item["sample_ms"]) == (page, index, sample)
        assert item["drawables"] == [{"asset": 0, "opacity": 1.0, "rgba": [255, 255, 255, 255]}]
    for time in (-1, 2000):
        with pytest.raises(ValueError, match="end is exclusive"):
            check_playback(track, timeline, at_ms=time)
    with pytest.raises(ValueError, match="manifest changed"):
        check_playback(track, (timeline.directory, "f" * 64))
    file = track / "0001.bin"
    file.write_bytes(b"oops" + file.read_bytes()[4:])
    with pytest.raises(ValueError, match="changed after the build"):
        check_playback(track, timeline, at_ms=0)
    manifest = track / "manifest.json"
    doc = json.loads(manifest.read_bytes())
    doc["pages"][1]["sha256"] = hashlib.sha256(file.read_bytes()).hexdigest()
    manifest.write_text(json.dumps(doc))
    with pytest.raises(ValueError, match="Invalid playback page"):
        check_playback(track, timeline, at_ms=0)
