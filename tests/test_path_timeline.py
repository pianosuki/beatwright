"""Compile, reopen and deliver connected paths without executing scene code."""

from __future__ import annotations

import hashlib
import io
import json
import shutil
import subprocess
import sys
import time
import zlib
from fractions import Fraction
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from beatwright.author import Canvas, at_ms
from beatwright.author.paths import (
    Panorama,
    PathClip,
    PathExposure,
    PathFrame,
    PathTint,
    capture_paths,
    path_timeline,
)
from beatwright.compiler.config import configure_scenes, configure_timeline_build
from beatwright.compiler.path_pages import build_path_pages
from beatwright.compiler.registry import export_build
from beatwright.compiler.timeline import publish_timeline
from beatwright.model import JsonObject
from beatwright.preview.app import create_app
from beatwright.project import ConflictError, init_project
from beatwright.runtime.path_timeline import PathSession
from beatwright.runtime.timeline import TimelineCanceled, verify_timeline
from beatwright.targets.video.estimate import _sample_instants

pytestmark = pytest.mark.integration


def draw(t: Fraction, frame: PathFrame) -> None:
    frame.stroke("rim", [(3, 4, 1), (11, float(t % 15), 2), (26, 6, 1)])


def lighting(t: Fraction) -> PathExposure:
    return PathExposure(
        16,
        235,
        (float(t) / 32, 2),
        2,
        fade=(20, 0.18),
        cross_glow=(0.23, 2, 4),
        tint=PathTint((81, 90, 240), 0.6, 1.4, (10, 3, 0.2)),
    )


def clip(start: int, end: int) -> PathClip:
    return capture_paths(
        draw,
        canvas=Canvas(32, 18),
        during=(at_ms(start), at_ms(end)),
        fps=60,
        anchors=(at_ms(Fraction(223, 7)),),
        panorama=Panorama(2, 2, b"abcd"),
    )


def artifact(directory: Path) -> JsonObject:
    pages = build_path_pages(
        path_timeline((clip(17, 119), clip(119, 3000)), exposure=lighting), directory
    )
    pages["source_sha256"] = "1" * 64
    (directory / "manifest.json").write_text(json.dumps(pages))
    return pages


def test_shared_lighting_exact_seeks_and_page_eviction(tmp_path: Path) -> None:
    manifest = artifact(tmp_path)
    assert len(manifest["pages"]) > 4
    with PathSession(tmp_path) as reader:
        assert reader.inspect(16)["sample_ms"] is None
        assert reader.inspect(3000)["sample_ms"] is None
        assert not any(reader.render(3000, width=32, format="rgb24"))
        assert reader.inspect(32)["sample_ms"] == "223/7"
        for start, end in ((119, 3000), (17, 119)):
            source = clip(start, end)
            for t in reversed(source.times):
                for fmt in ("rgb24", "yuv420p"):
                    assert reader.render(t, width=64, format=fmt) == source.render(
                        t, width=64, format=fmt, exposure=lighting(t)
                    )
        assert reader.inspect(119)["sample_ms"] == "119"
        assert reader.report()["samples"] == len(clip(17, 119)) + len(clip(119, 3000))
    with pytest.raises(ValueError, match="closed"):
        reader.inspect(119)


def test_rejects_broken_windows_and_mismatched_pin(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="contiguous"):
        build_path_pages(path_timeline((clip(17, 119), clip(120, 230))), tmp_path)
    artifact(tmp_path)
    with pytest.raises(ValueError, match="identity"):
        PathSession(tmp_path, expected_sha256="c" * 64)
    with pytest.raises(ValueError, match="canvas"):
        PathSession(tmp_path, expected_canvas=(960, 540))
    with pytest.raises(TimelineCanceled):
        PathSession(tmp_path, stop=lambda: True)


@pytest.mark.parametrize(
    "damage", ("packet", "compressed", "inflate", "order", "skip", "sky", "symlink")
)
def test_untrusted_contents_are_checked_even_with_new_hashes(tmp_path: Path, damage: str) -> None:
    manifest = artifact(tmp_path)
    page = manifest["pages"][0]
    file = tmp_path / (page["sha256"] + ".bwp")
    payload = file.read_bytes()
    if damage == "symlink":
        file.rename(tmp_path / "other")
        file.symlink_to(tmp_path / "other")
    elif damage == "sky":
        (tmp_path / (manifest["panorama"]["sha256"] + ".bwp")).write_bytes(b"dcba")
    elif damage == "order":
        manifest["pages"].reverse()
    elif damage == "skip":
        del manifest["pages"][1]
    else:
        if damage == "packet":
            payload = zlib.compress(zlib.decompress(payload).replace(b"BWP1", b"BWP9", 1))
        elif damage == "compressed":
            payload += zlib.compress(b"hidden")
        else:
            payload = zlib.compress(b"0" * (8 << 20))
        page.update(sha256=hashlib.sha256(payload).hexdigest(), bytes=len(payload))
        (tmp_path / (page["sha256"] + ".bwp")).write_bytes(payload)
    (tmp_path / "manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError):
        PathSession(tmp_path)


def test_replaced_page_cannot_enter_a_running_session(tmp_path: Path) -> None:
    manifest = artifact(tmp_path)
    with PathSession(tmp_path) as reader:
        (tmp_path / (manifest["pages"][0]["sha256"] + ".bwp")).write_bytes(b"bad")
        with pytest.raises(ValueError, match="manifest"):
            reader.inspect(20)


def project(tmp_path: Path) -> Path:
    root = tmp_path / "scene"
    init_project(root, "Paths")
    (root / "scenes/main.py").write_text(
        """from beatwright.author import Scene, at_ms
from beatwright.author.paths import capture_paths, path_timeline, PathExposure

def build(ctx):
    return Scene("pool", ctx.canvas, ())

def draw(t, frame):
    frame.stroke("light", [(480, 200, 8), (510, 320, 12)])

def build_timeline(ctx):
    clip = capture_paths(draw, canvas=ctx.canvas, during=(at_ms(0), at_ms(200)), fps=30)
    return path_timeline(clip, exposure=lambda t: PathExposure(16, 235))
"""
    )
    configure_scenes(root, 0, ["scenes.main"])
    configure_timeline_build(root, 1, "scenes.main")
    return root


def compile_scene(root: Path) -> str:
    with export_build(root) as build:
        assert build.timeline
        receipt = publish_timeline(root, build.timeline, 2, build.root)
    assert receipt["samples"] == 6
    return str(receipt["timeline_sha256"])


def test_failed_republication_keeps_the_registered_scene(tmp_path: Path) -> None:
    root = project(tmp_path)
    digest = compile_scene(root)
    with export_build(root) as build:
        assert build.timeline
        with pytest.raises(ConflictError):
            publish_timeline(root, build.timeline, 2, build.root)
        proof = build.timeline["proof"]
        for page in proof.directory.glob("*.bwp"):
            page.write_bytes(b"bad")
        with pytest.raises(ValueError, match="manifest"):
            publish_timeline(root, build.timeline, 3, build.root)
    assert not list(root.glob(".timeline-*"))
    assert (
        verify_timeline(
            root / "timeline", root, expected_sha256=digest, expected_canvas=(960, 540)
        )["samples"]
        == 6
    )


def test_preview_pins_the_frame_clock_and_ignores_old_playback(tmp_path: Path) -> None:
    root = project(tmp_path)
    digest = compile_scene(root)
    (root / "playback").mkdir()
    (root / "playback/manifest.json").write_text("stale")
    (root / "scenes/main.py").write_text('raise RuntimeError("preview imported the author")')
    app = create_app(
        root, timeline=root / "timeline", timeline_sha256=digest, require_configured=True
    )
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)) as client:
        deadline = time.monotonic() + 5
        while True:
            state = client.get("/api/preview-state").json()
            if state["build"]["current"]:
                break
            assert not state["errors"] and time.monotonic() < deadline, state
            time.sleep(0.01)
        assert state["timeline"]["kind"] == "connected_paths"
        params = {"build": "1" * 64, "numerator": "100", "denominator": "3"}
        assert client.get("/api/timeline-frame", params=params).status_code == 409
        params["build"] = state["build"]["id"]
        response = client.get("/api/timeline-frame", params=params)
        assert response.headers["content-type"] == "application/octet-stream"
        assert response.headers["x-beatwright-format"] == "gray8"
        assert response.headers["x-beatwright-sample"] == "100/3"
        assert response.headers["x-beatwright-time"] == "100/3"
        assert response.headers["x-beatwright-build"] == params["build"]

        def source(t: Fraction, frame: PathFrame) -> None:
            frame.stroke("light", [(480, 200, 8), (510, 320, 12)])

        original = capture_paths(
            source, canvas=Canvas(960, 540), during=(at_ms(0), at_ms(200)), fps=30
        )
        assert response.content == original.render(
            Fraction(100, 3), width=960, format="gray8", exposure=PathExposure(16, 235)
        )
        with (
            PathSession(root / "timeline") as session,
            Image.open(io.BytesIO(session.png(Fraction(100, 3)))) as picture,
        ):
            assert picture.tobytes() == original.render(
                Fraction(100, 3), width=960, format="rgb24", exposure=PathExposure(16, 235)
            )


def test_estimate_samples_the_video_clock_in_milliseconds() -> None:
    instants = _sample_instants(Fraction(16), 60)
    assert len(instants) == 24
    assert instants[0] == 0 and instants[-1] == Fraction(959000, 60)
    assert all((t * 60 / 1000).denominator == 1 for t in instants)
    assert _sample_instants(Fraction(1, 100), 30) == [0]


def test_cli_inspection_and_target_choices(tmp_path: Path) -> None:
    root = project(tmp_path)
    compile_scene(root)

    def cli(*args: str, code: int = 0) -> JsonObject:
        result = subprocess.run(
            [sys.executable, "-m", "beatwright.cli", *args, "--json"],
            text=True,
            capture_output=True,
        )
        assert result.returncode == code, (result.stdout, result.stderr)
        doc: JsonObject = json.loads(result.stdout if code != 1 else result.stderr)
        return doc

    frame = cli("timeline", "frame", str(root / "timeline"), "0", "--index", "1", "--fps", "30")
    assert frame["data"]["sample_ms"] == "100/3"
    for command in ("plan", "estimate"):
        plan = cli(command, str(root), "--target", "osu", code=3)
        assert not plan["data"]["ready"] and "wireframe" in plan["data"]["issue"]
    for target in ("osu", "playback"):
        output = tmp_path / target
        failure = cli("build", target, str(root), "--output", str(output), code=1)
        assert "connected paths" in failure["error"]["message"] and not output.exists()
    if shutil.which("ffmpeg") and shutil.which("ffprobe"):
        output = tmp_path / "film"
        result = cli(
            "build",
            "video",
            str(root),
            "--width",
            "320",
            "--height",
            "180",
            "--fps",
            "30",
            "--output",
            str(output),
        )
        assert int(result["data"]["video_stream"]["nb_frames"]) == 6
        assert cli("estimate", str(root), "--target", "video")["data"]["frames"] == 6
