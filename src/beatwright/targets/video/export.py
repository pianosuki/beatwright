"""Frame-exact local video delivery from native scenes and original project audio."""

from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import subprocess
import tempfile
import threading
from collections import deque
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import asdict, dataclass
from fractions import Fraction
from pathlib import Path
from time import perf_counter
from typing import TYPE_CHECKING, Self, cast

import resvg_py

from beatwright.compiler.config import ConfiguredTimeline, configured_timeline
from beatwright.compiler.inputs import capture_audio, python_source_identity
from beatwright.model import JsonObject
from beatwright.project import _load_unlocked, _project_lock, load_project, media_path
from beatwright.project.assets import font_path
from beatwright.project.canvas import canvas_size, video_dimensions
from beatwright.render.frames import admit_draw_frame_set, render_draw_frames_svg
from beatwright.render.geometry import renderer_signature as geometry_signature
from beatwright.render.typography import renderer_signature
from beatwright.runtime.path_timeline import PathSession, is_path_timeline
from beatwright.targets.delivery import (
    preflight_output,
    publish_output,
    source_signature,
    validate_output,
)

if TYPE_CHECKING:
    from beatwright.compiler.registry import PublishedBuild
    from beatwright.render.text_density import TextRasterTarget
    from beatwright.runtime.timeline import TimelineSession
    from beatwright.runtime.timeline_raster import TimelineRaster

type _TimelineInputs = tuple[JsonObject, JsonObject, str, Path | None]

VIDEO_EXPORT_SCHEMA = 2
MIB = 1024 * 1024
Progress = Callable[[JsonObject], None]


class ExportCanceled(RuntimeError):
    """The job owner stopped video rendering."""

    pass


def _check_cancel(cancel: Callable[[], bool] | None) -> None:
    if cancel and cancel():
        raise ExportCanceled("Video export canceled")


def _frame_window(
    start_ms: int | None, end_ms: int | None, duration: Fraction, fps: int
) -> tuple[int, int]:
    """Bound the frame range. Frame k is at Fraction(k * 1000, fps) ms.

    Both bounds are optional. The window is half-open, including frames at or after
    ``start_ms`` and before ``end_ms``.
    """
    for label, value in (("--start-ms", start_ms), ("--end-ms", end_ms)):
        if value is not None and (type(value) is not int or value < 0):
            raise ValueError(f"{label} must be a nonnegative integer millisecond")
    if start_ms is not None and end_ms is not None and end_ms <= start_ms:
        raise ValueError("--end-ms must follow --start-ms")
    first = 0 if start_ms is None else -(-start_ms * fps // 1000)
    stop = duration if end_ms is None else min(duration, Fraction(end_ms, 1000))
    end_frame = math.ceil(stop * fps)
    if first >= end_frame:
        raise ValueError("The requested time window holds no whole frame")
    return first, end_frame


def _frame_workers() -> int:
    """Bound raster workers so one export cannot exhaust memory or cores."""
    raw = os.environ.get("BEATWRIGHT_VIDEO_WORKERS", "0")
    try:
        workers = int(raw)
    except ValueError as error:
        raise ValueError("BEATWRIGHT_VIDEO_WORKERS must be a positive integer") from error
    if workers == 0:
        return min(4, os.cpu_count() or 1)
    if workers < 1:
        raise ValueError("BEATWRIGHT_VIDEO_WORKERS must be a positive integer")
    return workers


@dataclass(frozen=True)
class VideoProfile:
    """Output dimensions, frame rate, and H.264 quality."""

    width: int = 960
    height: int = 540
    fps: int = 30
    crf: int = 18

    def __post_init__(self: Self) -> None:
        if (
            type(self.width) is not int
            or type(self.height) is not int
            or not 64 <= self.width <= 4096
            or not 64 <= self.height <= 4096
            or self.width % 2
            or self.height % 2
        ):
            raise ValueError(
                "Video width and height must be even and within 64..4096 pixels per axis"
            )
        if type(self.fps) is not int or not 1 <= self.fps <= 120:
            raise ValueError("Video frame rate must be 1..120 fps")
        if type(self.crf) is not int or not 0 <= self.crf <= 35:
            raise ValueError("Video CRF must be 0..35")


def _draft_profile(profile: VideoProfile, *, proportional: bool) -> VideoProfile:
    """Choose even dimensions and keep a compiled timeline on its exact aspect."""
    width, height = profile.width, profile.height
    if proportional:
        # A legal multiple of the reduced aspect needs both dimensions even.
        steps = math.gcd(width, height) // 2
        dx, dy = width // steps, height // steps
        scale = max(steps // 2, math.ceil(64 / min(dx, dy)))
        width, height = scale * dx, scale * dy
    else:
        width = max(64, width // 4 * 2)
        height = max(64, height // 4 * 2)
    return VideoProfile(width, height, profile.fps, profile.crf)


def _effective_profile(project: JsonObject, profile: VideoProfile | None) -> VideoProfile:
    return profile or VideoProfile(
        **{
            **video_dimensions(project),
            **project.get("settings", {}).get("output_profiles", {}).get("video", {}),
        }
    )


def _text_target(project: JsonObject, profile: VideoProfile | None) -> TextRasterTarget:
    from beatwright.render.text_density import TextRasterTarget

    resolved = _effective_profile(project, profile)
    return TextRasterTarget.video(*canvas_size(project), resolved.width, resolved.height)


def _hash_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _probe(path: Path) -> JsonObject:
    try:
        completed = subprocess.run(
            ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
    except FileNotFoundError as error:
        raise RuntimeError("FFprobe is required for video export") from error
    except subprocess.TimeoutExpired as error:
        raise ValueError("FFprobe timed out reading media") from error
    if completed.returncode:
        raise ValueError(f"Cannot read media with FFprobe: {completed.stderr.strip()}")
    return cast(JsonObject, json.loads(completed.stdout))


def _duration(
    project: JsonObject,
    lyrics: JsonObject,
    scenes: list[JsonObject],
    audio: Path | None,
    *,
    timeline_end_ms: Fraction | int = 0,
) -> tuple[Fraction, JsonObject | None]:
    if audio:
        info = _probe(audio)
        if not any(stream.get("codec_type") == "audio" for stream in info.get("streams", [])):
            raise ValueError("Original project media has no audio stream")
        value = info.get("format", {}).get("duration")
        if value is None:
            raise ValueError("Original audio has no measurable duration")
        duration = Fraction(value)
        if duration <= 0:
            raise ValueError("Original audio duration must be positive")
        return duration, info
    end_ms = max(
        [0, timeline_end_ms]
        + [
            Fraction(
                int(scene["exact_window"]["end"]["numerator"]),
                int(scene["exact_window"]["end"]["denominator"]),
            )
            for scene in scenes
        ]
        + [section["end_ms"] for section in project["sections"]]
        + [word["release_ms"] for phrase in lyrics["phrases"] for word in phrase["words"]]
    )
    if end_ms <= 0:
        raise ValueError("A project without audio needs a scene, section, or cue ending after zero")
    return Fraction(end_ms) / 1000, None


def _progress(
    callback: Progress | None, phase: str, current: int, total: int, message: str
) -> None:
    if callback:
        callback({"phase": phase, "current": current, "total": total, "message": message})


def build_video(
    directory: Path,
    output: Path,
    profile: VideoProfile | None = None,
    progress: Progress | None = None,
    cancel: Callable[[], bool] | None = None,
    *,
    timeline: tuple[Path, str] | None = None,
    start_ms: int | None = None,
    end_ms: int | None = None,
    draft: bool = False,
    _build: PublishedBuild | None = None,
    _timeline: TimelineSession | PathSession | None = None,
    _timeline_raster: TimelineRaster | None = None,
    _timeline_inputs: _TimelineInputs | None = None,
) -> JsonObject:
    """Render a native snapshot to MP4 with the project's audio.

    Args:
        directory: The project or the delivery copy holding the timeline.
        output: The delivery directory to publish ``video.mp4`` into.
        profile: Output dimensions, frame rate and H.264 quality.
        progress: Rendering and encoding progress callbacks.
        cancel: Pollable cancellation.
        timeline: A compiled timeline and its manifest SHA-256.
        start_ms: Inclusive lower bound in project milliseconds.
        end_ms: Exclusive upper bound in project milliseconds.
        draft: Half the resolution and the ultrafast preset, for iteration.
    """
    directory, output = directory.resolve(), output.resolve()
    _check_cancel(cancel)
    if timeline is not None:
        compiled, digest = timeline
        compiled = compiled.resolve()
        if output.is_relative_to(compiled) or compiled.is_relative_to(output):
            raise ValueError("Video output must not overlap the compiled timeline")
    project, lyrics = _timeline_inputs[:2] if _timeline_inputs else load_project(directory)
    preflight_output(directory, output, project, "video")
    if timeline is not None:
        from beatwright.runtime.timeline import TimelineCanceled, TimelineSession, verify_timeline
        from beatwright.runtime.timeline_raster import load_timeline_raster

        with _project_lock(directory):
            project, lyrics = _load_unlocked(directory)
            if (
                isinstance(timeline, ConfiguredTimeline)
                and configured_timeline(directory, project=project) != timeline
            ):
                raise ValueError("Configured timeline changed before capture. Retry")
            signature = source_signature(directory, _locked=True)
        profile = _effective_profile(project, profile)
        canvas = canvas_size(project)
        if profile.width * canvas[1] != profile.height * canvas[0]:
            raise ValueError("Compiled timeline video requires the original canvas aspect ratio")
        paths = is_path_timeline(compiled)
        raster = None if paths else load_timeline_raster()
        try:
            if not paths:
                verify_timeline(
                    compiled,
                    directory,
                    expected_sha256=digest,
                    expected_canvas=canvas,
                    stop=cancel,
                    reuse=True,
                )
            with (
                tempfile.TemporaryDirectory(prefix=".beatwright-video-media-") as lease,
                (
                    PathSession(
                        compiled, expected_sha256=digest, expected_canvas=canvas, stop=cancel
                    )
                    if paths
                    else TimelineSession(compiled, expected_sha256=digest)
                ) as session,
                raster.capture() if raster is not None else nullcontext() as captured,
            ):
                audio, _ = capture_audio(project, directory, Path(lease))
                return build_video(
                    directory,
                    output,
                    profile,
                    progress,
                    cancel,
                    start_ms=start_ms,
                    end_ms=end_ms,
                    draft=draft,
                    _timeline=session,
                    _timeline_raster=captured,
                    _timeline_inputs=(project, lyrics, signature, audio),
                )
        except TimelineCanceled as error:
            raise ExportCanceled("Video export canceled") from error
    build = _build
    timeline_session = _timeline
    inputs = _timeline_inputs
    if build is None and timeline_session is None:
        from beatwright.compiler.registry import export_build

        with export_build(directory, raster_target=lambda p: _text_target(p, profile)) as build:
            original = json.loads(build.inputs.snapshot.canonical_json)["project"]
            validate_output(directory, output, original, "video")
            return build_video(
                build.root,
                output,
                profile,
                progress,
                cancel,
                start_ms=start_ms,
                end_ms=end_ms,
                draft=draft,
                _build=build,
            )
    if build is None and inputs is None:
        raise ValueError("Timeline rendering requires its captured inputs")
    snapshot_signature = (
        build.inputs.signature if build is not None else cast("_TimelineInputs", inputs)[2]
    )
    timeline_identity: JsonObject = {}
    timeline_raster = _timeline_raster
    if timeline_session is None:
        if build is None:
            raise ValueError("Video rendering requires a published build")
        project, lyrics = build.project, build.lyrics
        scenes = list(build.scenes().values())
    else:
        from beatwright.runtime.engine import engine_identity

        if timeline_session.canvas != canvas_size(project):
            raise ValueError("Timeline canvas differs from project canvas")
        scenes = []
        timeline_identity = {
            "timeline_manifest_sha256": timeline_session.manifest_sha256,
            "shared_engine": engine_identity(),
        }
    if build:
        build.assert_current()
    elif source_signature(directory) != snapshot_signature:
        raise ValueError("Project or scene changed while taking the video snapshot. Retry")
    profile = _effective_profile(project, profile)
    if timeline_raster is not None:
        timeline_identity["timeline_raster"] = timeline_raster.identity()
    audio_name = project.get("media", {}).get("audio_path")
    captured_inputs = cast("_TimelineInputs", inputs)
    audio = (
        captured_inputs[3]
        if timeline_session is not None
        else media_path(audio_name, directory)
        if audio_name
        else None
    )
    if audio and not audio.is_file():
        raise FileNotFoundError(f"Original project audio is missing at {audio}")
    duration, _ = _duration(
        project,
        lyrics,
        scenes,
        audio,
        timeline_end_ms=timeline_session.duration_ms if timeline_session is not None else 0,
    )
    frames = math.ceil(duration * profile.fps)
    if frames > 1_000_000:
        raise ValueError("Video exceeds the one-million-frame safety limit")
    if draft:
        profile = _draft_profile(profile, proportional=timeline_session is not None)
    first_frame, end_frame = _frame_window(start_ms, end_ms, duration, profile.fps)
    total_frames = end_frame - first_frame
    audio_hash = _hash_file(audio) if audio else None
    identity_project = (
        json.loads(build.inputs.snapshot.canonical_json)["project"] if build else project
    )
    canonical_project = {key: value for key, value in identity_project.items() if key != "history"}
    signature = _hash_bytes(
        json.dumps(
            {
                "export_schema": VIDEO_EXPORT_SCHEMA,
                "profile": asdict(profile),
                "draft_preset": draft,
                "frame_window": [
                    str(Fraction(first_frame * 1000, profile.fps)),
                    str(Fraction(end_frame * 1000, profile.fps)),
                ],
                "project": canonical_project,
                "lyrics": lyrics,
                "scenes": [
                    (scene["id"], scene["digest"], scene["source_hash"]) for scene in scenes
                ],
                "shared_engine": build.engine if build else None,
                **timeline_identity,
                "audio_sha256": audio_hash,
                "duration": str(duration),
                "renderer_sources": python_source_identity(),
                "text_renderer": renderer_signature(),
                "geometry_renderer": geometry_signature(),
                "font_sources": {
                    name: _hash_file(font_path(directory, font["hash"]))
                    for name, font in project.get("imported_fonts", {}).items()
                },
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    )
    # The reserve covers one raw frame per chunk encoder plus the encoded chunks.
    reserve = max(64 * MIB, profile.width * profile.height * 4 * (_frame_workers() + 2))
    work_disk = output.parent if output.parent.is_dir() else directory
    if shutil.disk_usage(work_disk).free < reserve:
        raise ValueError(f"Video export needs at least {reserve // MIB} MiB free to encode")
    started = perf_counter()
    width, height = canvas_size(project)
    workers = min(total_frames, _frame_workers())
    preset = "ultrafast" if draft else "medium"
    rendered = [0]
    render_lock = threading.Lock()

    def render_frame(svg: str) -> bytes:
        if timeline_raster is None:
            return resvg_py.svg_to_bytes(
                svg_string=svg, width=profile.width, height=profile.height, background="#0c1520"
            )
        return timeline_raster.render(svg, profile.width, profile.height, rgba=True, cancel=cancel)

    def sample_svg(exact_time: Fraction) -> str:
        if timeline_session is not None and not isinstance(timeline_session, PathSession):
            try:
                frame = timeline_session.sample(exact_time, stop=cancel)
                return render_draw_frames_svg(
                    width,
                    height,
                    [frame],
                    directory=directory,
                    transparent=timeline_raster is not None,
                    flat_image_timeline=True,
                    output_size=(profile.width, profile.height),
                    crop_flat_layers=timeline_raster is not None,
                )
            except ValueError as error:
                raise ValueError(f"Timeline video frame at {exact_time} ms: {error}") from error
        shared_frames = build.draw_frames(exact_time) if build else None
        if shared_frames is None:
            raise ValueError("Frame rendering requires a published build")
        admit_draw_frame_set(
            width,
            height,
            shared_frames,
            output_width=profile.width,
            output_height=profile.height,
        )
        return render_draw_frames_svg(
            width,
            height,
            shared_frames,
            directory=directory,
            output_size=(profile.width, profile.height),
        )

    def encode_chunk(chunk: int, first: int, last: int) -> None:
        """Render one contiguous frame range straight into its own encoder."""
        chunk_path = encoded_dir / f"chunk-{chunk:04d}.mp4"
        command = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-nostdin",
            "-y",
            "-f",
            *(
                [
                    "rawvideo",
                    "-pix_fmt",
                    "rgba" if timeline_raster is not None else "yuv420p",
                    "-video_size",
                    f"{profile.width}x{profile.height}",
                ]
                if timeline_raster is not None or isinstance(timeline_session, PathSession)
                else ["image2pipe"]
            ),
            "-framerate",
            str(profile.fps),
            "-i",
            "pipe:0",
            "-an",
            "-c:v",
            "libx264",
            "-preset",
            preset,
            "-crf",
            str(profile.crf),
            "-pix_fmt",
            "yuv420p",
            "-threads",
            "1",
            str(chunk_path),
        ]
        try:
            process = subprocess.Popen(
                command, stdin=subprocess.PIPE, stderr=subprocess.PIPE, text=False
            )
        except FileNotFoundError as error:
            raise RuntimeError("FFmpeg is required for video export") from error
        stdin = process.stdin
        assert stdin is not None
        errors: deque[bytes] = deque(maxlen=64)

        def drain_chunk_errors() -> None:
            assert process.stderr is not None
            for line in process.stderr:
                errors.append(line[:1024])

        diagnostics = threading.Thread(target=drain_chunk_errors, daemon=True)
        diagnostics.start()
        try:
            for index in range(first, last):
                _check_cancel(cancel)
                exact_time = Fraction(index * 1000, profile.fps)
                if isinstance(timeline_session, PathSession):
                    pixels = timeline_session.render(
                        exact_time, width=profile.width, format="yuv420p"
                    )
                    if len(pixels) != profile.width * profile.height * 3 // 2:
                        raise RuntimeError(f"Unexpected size for path frame {index}")
                else:
                    pixels = render_frame(sample_svg(exact_time))
                    if timeline_raster is None and not pixels.startswith(b"\x89PNG\r\n\x1a\n"):
                        raise RuntimeError(f"Frame {index} did not render as PNG")
                stdin.write(pixels)
                with render_lock:
                    rendered[0] += 1
                    done = rendered[0]
                    if done % max(1, profile.fps) == 0 or done == total_frames:
                        elapsed = perf_counter() - started
                        remaining = (total_frames - done) / (done / elapsed) if elapsed else 0
                        _progress(
                            progress,
                            "render",
                            done,
                            total_frames,
                            f"Rendering native scene frames · {remaining:.0f}s left",
                        )
            stdin.close()
        except BaseException:
            if process.poll() is None:
                process.kill()
            stdin.close()
            raise
        finally:
            diagnostics.join(5)
            if process.stderr is not None:
                process.stderr.close()
        code = process.wait()
        if code:
            tail = b"".join(errors).decode("utf-8", "replace")[-512:]
            raise RuntimeError(f"FFmpeg failed on chunk {chunk}, frames {first}..{last}: {tail}")

    _check_cancel(cancel)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".beatwright-video-", dir=output.parent) as temporary:
        work = Path(temporary)
        stage = work / "stage"
        stage.mkdir()
        video = stage / "video.mp4"
        encoded_dir = work / "chunks"
        encoded_dir.mkdir()
        bounds = [
            (
                first_frame + total_frames * index // workers,
                first_frame + total_frames * (index + 1) // workers,
            )
            for index in range(workers)
        ]
        with ThreadPoolExecutor(max_workers=len(bounds)) as pool:
            futures = [
                pool.submit(encode_chunk, chunk_id, *bound) for chunk_id, bound in enumerate(bounds)
            ]
            for future in futures:
                future.result()
        chunks = sorted(encoded_dir.glob("chunk-*.mp4"))
        if len(chunks) != len(bounds):
            raise RuntimeError("Video chunk encoders did not all produce output")
        # MP4 container durations can lose a fraction of a millisecond at
        # each join. Round absolute frame boundaries to FFmpeg's microsecond
        # clock once, then take differences so rounding cannot accumulate.
        list_path = work / "concat.txt"
        previous = 0
        with list_path.open("w", encoding="ascii") as playlist:
            for chunk, (_, last) in zip(chunks, bounds, strict=True):
                boundary = round(Fraction((last - first_frame) * 1_000_000, profile.fps))
                playlist.write(f"file 'chunks/{chunk.name}'\nduration {boundary - previous}us\n")
                previous = boundary
        # The chunks are closed-GOP H.264. The mux copies them, adds the original audio and
        # skips a second encode pass.
        command = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-nostdin",
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(list_path),
        ]
        if audio:
            command += ["-i", str(audio)]
        command += ["-map", "0:v:0"]
        if audio:
            command += ["-map", "1:a:0"]
        command += ["-c:v", "copy"]
        if audio:
            if first_frame:
                # Seek the decoded samples to the same frame as the picture.
                # The requested start may be between frames or inside a packet.
                offset = Fraction(first_frame, profile.fps)
                command += ["-af", f"atrim=start={float(offset):.9f},asetpts=PTS-STARTPTS"]
            command += ["-c:a", "aac", "-b:a", "192k"]
        command += [
            "-t",
            f"{float(Fraction(total_frames, profile.fps)):.6f}",
            "-map_metadata",
            "-1",
            "-metadata",
            "creation_time=1970-01-01T00:00:00Z",
            "-movflags",
            "+faststart",
            "-progress",
            "pipe:1",
            "-nostats",
            str(video),
        ]
        message = "Encoding video with original audio" if audio else "Encoding silent video"
        _progress(progress, "encode", 0, total_frames, message)
        try:
            process = subprocess.Popen(
                command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
            )
        except FileNotFoundError as error:
            raise RuntimeError("FFmpeg is required for video export") from error
        errors: deque[str] = deque(maxlen=128)

        def drain_errors() -> None:
            assert process.stderr is not None
            for line in process.stderr:
                errors.append(line[:2048])

        diagnostics = threading.Thread(target=drain_errors, daemon=True)
        diagnostics.start()
        stopped = threading.Event()

        def watch_cancel() -> None:
            while not stopped.wait(0.1):
                if cancel and cancel() and process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        process.kill()
                    return

        watcher = threading.Thread(target=watch_cancel, daemon=True)
        watcher.start()
        assert process.stdout is not None
        try:
            for line in process.stdout:
                if line.startswith("out_time_ms="):
                    try:
                        encoded = min(
                            total_frames,
                            round(int(line.split("=", 1)[1]) / 1_000_000 * profile.fps),
                        )
                        _progress(progress, "encode", encoded, total_frames, message)
                    except ValueError:
                        pass
            code = process.wait()
        finally:
            stopped.set()
            if process.poll() is None:
                process.kill()
            process.wait()
            watcher.join()
            diagnostics.join()
            process.stdout.close()
            assert process.stderr is not None
            process.stderr.close()
        _check_cancel(cancel)
        if code:
            assert process.stderr is not None
            raise RuntimeError(f"FFmpeg failed: {''.join(errors).strip()}")
        video_info = _probe(video)
        video_stream = next(
            (item for item in video_info["streams"] if item["codec_type"] == "video"), None
        )
        audio_stream = next(
            (item for item in video_info["streams"] if item["codec_type"] == "audio"), None
        )
        if (
            video_stream is None
            or int(video_stream["width"]) != profile.width
            or int(video_stream["height"]) != profile.height
        ):
            raise RuntimeError("Encoded video dimensions do not match the profile")
        if bool(audio) != bool(audio_stream):
            raise RuntimeError("Encoded audio stream does not match the project")
        if audio and _hash_file(audio) != audio_hash:
            raise RuntimeError(
                "Original audio changed during export. The generated video was not installed"
            )
        manifest = {
            "schema_version": VIDEO_EXPORT_SCHEMA,
            "target": "video",
            "profile": asdict(profile),
            "duration_ms": round(Fraction(total_frames, profile.fps) * 1000),
            "frame_count": total_frames,
            "frame_window_ms": [
                round(Fraction(first_frame * 1000, profile.fps)),
                round(Fraction(end_frame * 1000, profile.fps)),
            ],
            "draft": draft,
            "audio_source": "original" if audio else None,
            "audio_sha256": audio_hash,
            **timeline_identity,
            "source_signature": signature,
            "source_snapshot_signature": snapshot_signature,
            "video_bytes": video.stat().st_size,
            "video_sha256": _hash_file(video),
            "video_stream": {
                key: video_stream.get(key)
                for key in (
                    "codec_name",
                    "width",
                    "height",
                    "r_frame_rate",
                    "nb_frames",
                    "duration",
                )
            },
            "audio_stream": (
                {
                    key: audio_stream.get(key)
                    for key in ("codec_name", "sample_rate", "channels", "duration")
                }
                if audio_stream
                else None
            ),
        }
        if build:
            if build.engine:
                manifest["shared_engine"] = build.engine
            manifest["input_snapshot"] = {
                "id": build.inputs.signature,
                "build_id": build.id,
                "manifest": build.inputs.manifest(),
            }
        (stage / "manifest.json").write_text(
            json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        with build.publication_guard() if build else _project_lock(directory):
            if build is None and source_signature(directory, _locked=True) != snapshot_signature:
                raise ValueError("Project or source media changed during export. Retry")
            _check_cancel(cancel)
            publish_output(directory, output, project, "video", stage)
    _progress(progress, "complete", total_frames, total_frames, "Video export complete")
    return {**manifest, "output": str(output / "video.mp4")}
