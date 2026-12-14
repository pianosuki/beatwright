"""A video estimate measures the delivery's scale from a bounded sample."""

from __future__ import annotations

import json
import math
import shutil
import struct
import subprocess
import sys
import wave
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest

from beatwright.compiler.config import configure_scenes
from beatwright.project import init_project, relink_audio
from beatwright.targets.video.estimate import estimate_video
from beatwright.targets.video.export import VideoProfile

pytestmark = pytest.mark.skipif(
    not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="FFmpeg tools unavailable"
)


def _audio(path: Path) -> None:
    with wave.open(str(path), "wb") as file:
        file.setnchannels(1)
        file.setsampwidth(2)
        file.setframerate(8000)
        file.writeframes(struct.pack("<h", 0) * 8000)


def _project(tmp_path: Path) -> Path:
    directory = tmp_path / "estimate"
    audio = tmp_path / "song.wav"
    _audio(audio)
    init_project(directory, "Estimate", audio)
    (directory / "scenes" / "main.py").write_text(
        "from beatwright.author import Rect, Scene, Transform, at_ms\n"
        "\n"
        "def build(ctx):\n"
        "    return Scene('estimate', ctx.canvas, (\n"
        "        Rect('box', (at_ms(0), at_ms(4000)), 64, 64, '#205080',\n"
        "             transform=Transform((480, 270))),\n"
        "    ))\n",
        encoding="utf-8",
    )
    configure_scenes(directory, 0, ["scenes.main"])
    return directory


def cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "beatwright.cli", *args, "--json"],
        capture_output=True,
        text=True,
        timeout=300,
    )


def test_estimate_video_counts_frames_and_projects_from_its_sample(tmp_path: Path) -> None:
    directory = _project(tmp_path)

    result = cli("estimate", str(directory), "--target", "video", "--budget-bytes", "100000000")

    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)["data"]
    assert data["target"] == "video"
    assert data["estimate_kind"] == "sampled_projection"
    # The one-second mono 8 kHz wav sets the export length to 1 s of frames.
    assert data["frames"] == 30
    assert 1 <= data["sampled_frames"] <= 24
    assert data["sample_bytes_per_frame"] > 0
    assert data["projected_video_bytes"] > 0
    # The audio track uses the export's AAC rate.
    assert data["projected_audio_bytes"] == math.ceil(192_000 / 8 * data["duration_seconds"])
    assert data["projected_bytes"] == (
        data["projected_video_bytes"] + data["projected_audio_bytes"]
    )
    assert data["budget_headroom_bytes"] == 100_000_000 - data["projected_bytes"]
    assert data["timeline_manifest_sha256"] is None


def test_a_video_estimate_refuses_an_undeclared_scene(tmp_path: Path) -> None:
    directory = tmp_path / "empty"
    init_project(directory, "Empty")
    result = cli("estimate", str(directory), "--target", "video")
    assert result.returncode == 1
    error = json.loads(result.stderr)["error"]
    assert error["code"] in {"invalid_input", "scene_build_failed"}


def test_moved_timeline_estimate_uses_recording_length_and_project_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = tmp_path / "project"
    init_project(project, "Portable")
    audio = project / "beat.wav"
    _audio(audio)
    relink_audio(project, 0, audio)
    moved = project.rename(tmp_path / "moved")
    session = SimpleNamespace(
        duration_ms=2400,
        manifest_sha256="b" * 64,
        sample=lambda t: {
            "composition_profile": "encoded_srgb_source_over_v1",
            "passes": [],
            "drawables": [],
        },
    )
    monkeypatch.setattr(
        "beatwright.runtime.timeline.TimelineSession", lambda path: nullcontext(session)
    )
    data = estimate_video(moved, VideoProfile(320, 180, 4), timeline=(moved / "timeline", "b" * 64))
    assert data["duration_seconds"] == 1
    assert data["frames"] == 4
    assert data["timeline_manifest_sha256"] == session.manifest_sha256
