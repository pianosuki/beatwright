"""End-to-end video delivery from a fresh audio/tempo project."""

from __future__ import annotations

import hashlib
import math
import shutil
import struct
import subprocess
import wave
from collections.abc import Callable
from contextlib import nullcontext
from fractions import Fraction
from pathlib import Path
from typing import Self

import pytest
from pytest import MonkeyPatch

from beatwright.compiler.config import configure_scenes
from beatwright.model import JsonObject
from beatwright.project import init_project
from beatwright.targets.video.export import (
    ExportCanceled,
    VideoProfile,
    _draft_profile,
    _frame_window,
    build_video,
)

pytestmark = pytest.mark.skipif(
    not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="FFmpeg tools unavailable"
)


def _audio(path: Path) -> None:
    with wave.open(str(path), "wb") as file:
        file.setnchannels(1)
        file.setsampwidth(2)
        file.setframerate(8000)
        file.writeframes(
            b"".join(
                struct.pack(
                    "<h",
                    0 if index < 1600 else round(6000 * math.sin(2 * math.pi * 220 * index / 8000)),
                )
                for index in range(8000)
            )
        )


@pytest.mark.parametrize("excerpt", [False, True])
@pytest.mark.parametrize("use_worker", [False, True])
def test_compiled_video_keeps_exact_frame_clock_and_audio_identity(
    tmp_path: Path, monkeypatch: MonkeyPatch, use_worker: bool, excerpt: bool
) -> None:
    audio = tmp_path / "original.wav"
    _audio(audio)
    project = tmp_path / "project"
    init_project(project, "Compiled video", audio)
    compiled = tmp_path / "compiled"
    digest = "a" * 64
    events = []

    def verify(directory: Path, artwork: Path, **kwargs: object) -> None:
        assert (directory, artwork) == (compiled, project)
        assert kwargs["expected_sha256"] == digest
        events.append("verified")

    class Session:
        manifest_sha256 = digest
        canvas = (960, 540)
        duration_ms = 1000

        def __init__(self: Self, directory: Path, *, expected_sha256: str) -> None:
            assert directory == compiled and expected_sha256 == digest

        def __enter__(self: Self) -> Self:
            return self

        def __exit__(self: Self, *_: object) -> None:
            events.append("closed")

        def sample(self: Self, time: Fraction, *, stop: Callable[[], bool] | None) -> JsonObject:
            events.append(time)
            return {
                "composition_profile": "encoded_srgb_source_over_v1",
                "passes": [],
                "drawables": [],
            }

    monkeypatch.setattr("beatwright.runtime.timeline.verify_timeline", verify)
    monkeypatch.setattr("beatwright.runtime.timeline.TimelineSession", Session)
    monkeypatch.setattr("beatwright.runtime.engine.engine_identity", lambda: {"proof": "native"})
    worker_calls = []

    class Raster:
        def identity(self: Self) -> JsonObject:
            return {"profile": "test viewport", "sha256": "b" * 64}

        def capture(self: Self) -> nullcontext[Self]:
            return nullcontext(self)

        def render(
            self: Self,
            svg: str,
            width: int,
            height: int,
            *,
            rgba: bool,
            cancel: Callable[[], bool] | None,
        ) -> bytes:
            assert cancel is None
            assert 'fill="#0c1520"' not in svg
            worker_calls.append((width, height))
            assert rgba
            return bytes((12, 21, 32, 255)) * (width * height)

    worker = Raster() if use_worker else None
    monkeypatch.setattr("beatwright.runtime.timeline_raster.load_timeline_raster", lambda: worker)
    result = build_video(
        project,
        tmp_path / "delivery",
        VideoProfile(width=640, height=360, fps=3),
        timeline=(compiled, digest),
        start_ms=10 if excerpt else None,
        end_ms=650 if excerpt else None,
        draft=excerpt,
    )
    frames = 1 if excerpt else 3
    size = (320, 180) if excerpt else (640, 360)
    assert result["frame_count"] == frames
    assert int(result["video_stream"]["nb_frames"]) == frames
    assert result["draft"] is excerpt
    assert result["frame_window_ms"] == ([333, 667] if excerpt else [0, 1000])
    assert (result["video_stream"]["width"], result["video_stream"]["height"]) == size
    assert result["timeline_manifest_sha256"] == digest
    assert result["audio_sha256"] == hashlib.sha256(audio.read_bytes()).hexdigest()
    # Chunk workers sample concurrently, so the instants arrive in any order.
    assert events[0] == "verified" and events[-1] == "closed"
    expected = [Fraction(1000, 3)] if excerpt else [0, Fraction(1000, 3), Fraction(2000, 3)]
    assert sorted(events[1:-1]) == expected
    if excerpt:
        _assert_tone(tmp_path / "delivery" / "video.mp4")
    if worker:
        assert result["timeline_raster"] == worker.identity()
        assert worker_calls == [size] * frames
    else:
        assert "timeline_raster" not in result
        assert not worker_calls


def _assert_tone(video: Path) -> None:
    # The source is silent until 200 ms. A cut at the first frame after 10 ms
    # (333 1/3 ms at 3 fps) should already contain the tone, even at its start.
    raw = subprocess.check_output(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            str(video),
            "-map",
            "0:a:0",
            "-f",
            "s16le",
            "-ar",
            "8000",
            "-ac",
            "1",
            "-",
        ]
    )
    assert len(raw) >= 2400
    assert sum(abs(x[0]) for x in struct.iter_unpack("<h", raw[640:2400])) / 880 > 2000


@pytest.mark.parametrize("size", [(480, 270), (1920, 1080), (128, 72), (102, 98), (64, 64)])
def test_compiled_draft_keeps_a_legal_viewport(size: tuple[int, int]) -> None:
    width, height = size
    profile = _draft_profile(VideoProfile(width, height), proportional=True)
    assert profile.width * height == profile.height * width
    assert 64 <= profile.width <= width
    assert 64 <= profile.height <= height
    if width == 480:
        assert (profile.width, profile.height) == (224, 126)


def test_frame_window_respects_fractional_duration_and_clamps_to_media() -> None:
    assert _frame_window(None, None, Fraction(10001, 10000), 30) == (0, 31)
    with pytest.raises(ValueError, match="no whole frame"):
        _frame_window(999, 2000, Fraction(1), 30)
    assert _frame_window(500, 2000, Fraction(1), 30) == (15, 30)
    with pytest.raises(ValueError, match="no whole frame"):
        _frame_window(2000, 3000, Fraction(1), 30)


SCENE = """from beatwright.author import Scene, Rect, Transform, at_ms

def build(ctx):
    return Scene("scene", ctx.canvas, (
        Rect("rect", (at_ms(0), at_ms(1000)), 200, 100, "#ff0000",
             transform=Transform(position=(480, 270))),
    ))
"""


def write_scene(project: Path) -> Path:
    path = project / "scenes/main.py"
    path.write_text(SCENE)
    configure_scenes(project, 0, ["scenes.main"])
    return path


def test_authored_video_letterboxes_and_is_deterministic(tmp_path: Path) -> None:
    audio = tmp_path / "song.wav"
    _audio(audio)
    original_audio = audio.read_bytes()
    project = tmp_path / "project"
    init_project(project, "Video", audio)
    write_scene(project)
    output = tmp_path / "video"
    profile = VideoProfile(width=320, height=240, fps=4)
    events: list[JsonObject] = []
    first = build_video(project, output, profile, events.append)
    assert {e["message"] for e in events if e["phase"] == "encode"} == {
        "Encoding video with original audio"
    }
    second = build_video(project, output, profile)
    assert first["frame_count"] == 4
    assert first["audio_sha256"] == hashlib.sha256(original_audio).hexdigest()
    assert first["audio_stream"]["codec_name"] == "aac"
    assert first["video_stream"]["codec_name"] == "h264"
    assert (first["video_stream"]["width"], first["video_stream"]["height"]) == (320, 240)
    # With the frame cache disabled, matching bytes require a deterministic rerender.
    assert second["video_sha256"] == first["video_sha256"]
    assert not (project / ".cache" / "video").exists()
    assert audio.read_bytes() == original_audio


def test_uneven_chunks_keep_each_frame_on_the_song_grid(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    import json

    monkeypatch.setenv("BEATWRIGHT_VIDEO_WORKERS", "4")
    project = tmp_path / "project"
    init_project(project, "Clock")
    write_scene(project)
    output = tmp_path / "cut"
    # The first chunk has four frames. At 30 fps it
    # lasts 133 1/3 ms, which the MP4 container rounds to milliseconds.
    profile = VideoProfile(width=320, height=180, fps=30)
    events: list[JsonObject] = []
    result = build_video(project, output, profile, events.append, start_ms=128, end_ms=750)
    assert result["audio_stream"] is None
    assert {e["message"] for e in events if e["phase"] == "encode"} == {"Encoding silent video"}
    probe = json.loads(
        subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-of",
                "json",
                "-show_entries",
                "stream=time_base:packet=pts",
                str(output / "video.mp4"),
            ]
        )
    )
    tick = Fraction(probe["streams"][0]["time_base"])
    times = sorted(packet["pts"] * tick for packet in probe["packets"])
    assert times == [Fraction(i, 30) for i in range(19)]


def test_authored_draft_seeks_audio_to_first_rendered_frame(tmp_path: Path) -> None:
    audio = tmp_path / "song.wav"
    _audio(audio)
    project = tmp_path / "project"
    init_project(project, "Excerpt", audio)
    write_scene(project)
    output = tmp_path / "video"
    result = build_video(
        project,
        output,
        VideoProfile(width=320, height=180, fps=3),
        start_ms=10,
        end_ms=650,
        draft=True,
    )
    assert result["frame_window_ms"] == [333, 667]
    assert result["draft"]
    assert result["video_stream"]["width"] == 160
    assert int(result["video_stream"]["nb_frames"]) == 1
    _assert_tone(output / "video.mp4")


def test_video_profile_rejects_invalid_dimensions() -> None:
    with pytest.raises(ValueError, match="even"):
        VideoProfile(width=641)


def test_video_rejects_source_edit_during_render_before_install(tmp_path: Path) -> None:
    project = tmp_path / "project"
    init_project(project, "Snapshot")
    scene = write_scene(project)
    output = tmp_path / "video"
    build_video(project, output, VideoProfile(width=320, height=180, fps=1))
    old = (output / "video.mp4").read_bytes()
    changed = False

    def progress(event: JsonObject) -> None:
        nonlocal changed
        if event["phase"] == "render" and not changed:
            scene.write_text(scene.read_text().replace("480, 270", "481, 270"))
            changed = True

    with pytest.raises(ValueError, match="stale export"):
        build_video(project, output, VideoProfile(width=320, height=180, fps=2), progress)
    assert (output / "video.mp4").read_bytes() == old


def test_video_drains_large_encoder_errors(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    import sys
    import time

    project = tmp_path / "project"
    init_project(project, "Errors")
    write_scene(project)
    actual_popen = subprocess.Popen
    stub = "import sys; sys.stderr.write(('encoder failure\\n' * 20000)); sys.stderr.flush(); print('out_time_ms=0'); sys.exit(1)"

    def failing_encoder(command: list[str], **options: object) -> subprocess.Popen:
        if command[0] == "ffmpeg":
            return actual_popen([sys.executable, "-c", stub], **options)
        return actual_popen(command, **options)

    monkeypatch.setattr("beatwright.targets.video.export.subprocess.Popen", failing_encoder)
    started = time.monotonic()
    with pytest.raises(RuntimeError, match="encoder failure") as error:
        build_video(project, tmp_path / "video", VideoProfile(width=320, height=180, fps=1))
    assert time.monotonic() - started < 5
    assert len(str(error.value)) < 8192


def test_cancel_render_preserves_delivery_and_retry_completes(tmp_path: Path) -> None:
    import threading

    project = tmp_path / "project"
    init_project(project, "Cancellation")
    write_scene(project)
    output = tmp_path / "video"
    profile = VideoProfile(width=320, height=180, fps=1)
    finished = build_video(project, output, profile)
    old = {path.name: path.read_bytes() for path in output.iterdir()}
    canceled = threading.Event()

    def progress(event: JsonObject) -> None:
        if event["phase"] == "render":
            canceled.set()

    retry_profile = VideoProfile(width=320, height=180, fps=2)
    with pytest.raises(ExportCanceled):
        build_video(project, output, retry_profile, progress, canceled.is_set)
    assert {path.name: path.read_bytes() for path in output.iterdir()} == old
    result = build_video(project, output, retry_profile)
    assert result["frame_count"] == 2
    del finished


def test_cancel_stalled_encoder_terminates_child_and_preserves_delivery(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    import sys
    import threading
    import time

    project = tmp_path / "project"
    init_project(project, "Stalled encoder")
    write_scene(project)
    output = tmp_path / "video"
    profile = VideoProfile(width=320, height=180, fps=1)
    build_video(project, output, profile)
    old = (output / "video.mp4").read_bytes()
    actual_popen = subprocess.Popen
    canceled = threading.Event()
    children = []

    def stalled_encoder(command: list[str], **options: object) -> subprocess.Popen:
        if command[0] != "ffmpeg":
            return actual_popen(command, **options)
        process = actual_popen([sys.executable, "-c", "import time; time.sleep(60)"], **options)
        children.append(process)
        canceled.set()
        return process

    monkeypatch.setattr("beatwright.targets.video.export.subprocess.Popen", stalled_encoder)
    started = time.monotonic()
    with pytest.raises(ExportCanceled):
        build_video(project, output, profile, cancel=canceled.is_set)
    assert time.monotonic() - started < 5
    assert children[0].poll() is not None
    assert (output / "video.mp4").read_bytes() == old
    assert not list(tmp_path.glob(".beatwright-video-*"))


def test_video_cache_tracks_compositor_source(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    from beatwright.targets.video import export as video_export

    project = tmp_path / "project"
    init_project(project, "Renderer cache")
    write_scene(project)
    output = tmp_path / "video"
    profile = VideoProfile(width=64, height=64, fps=1)
    original = build_video(project, output, profile)
    warm = build_video(project, output, profile)
    assert warm["source_signature"] == original["source_signature"]
    assert warm["video_sha256"] == original["video_sha256"]

    monkeypatch.setattr(video_export, "python_source_identity", lambda: "another renderer build")
    changed = build_video(project, output, profile)
    assert changed["source_signature"] != original["source_signature"]
    assert changed["video_sha256"] == original["video_sha256"]


def test_compiled_video_will_not_publish_inside_its_timeline(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    project = tmp_path / "project"
    init_project(project, "Compiled video")
    timeline = tmp_path / "compiled"
    destination = timeline / "delivery"
    monkeypatch.setattr(
        "beatwright.targets.video.export.preflight_output",
        lambda *_: pytest.fail("output recovery invoked"),
    )
    with pytest.raises(ValueError, match="overlap the compiled timeline"):
        build_video(project, destination, timeline=(timeline, "a" * 64))
    assert not timeline.exists()


def test_changed_configured_timeline_is_refused_by_both_targets(tmp_path: Path) -> None:
    from beatwright.compiler.config import configured_timeline
    from beatwright.project import _write_json
    from beatwright.targets.osu.timeline import build_osu_timeline

    project_dir = tmp_path / "project"
    project = init_project(project_dir, "Timeline")
    project["compiled_timeline"] = {"directory": "before", "sha256": "a" * 64}
    _write_json(project_dir / "project.json", project)
    selected = configured_timeline(project_dir)
    project["compiled_timeline"] = {"directory": "after", "sha256": "b" * 64}
    _write_json(project_dir / "project.json", project)
    output = tmp_path / "delivery"

    with pytest.raises(ValueError, match="Configured timeline changed"):
        build_video(project_dir, output, timeline=selected)
    with pytest.raises(ValueError, match="Configured timeline changed"):
        build_osu_timeline(project_dir, output, "story", *selected, require_configured=True)
    assert not output.exists()
