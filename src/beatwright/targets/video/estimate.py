"""Estimate video export size from a sample of encoded frames."""

from __future__ import annotations

import math
import subprocess
import tempfile
from collections.abc import Callable, Sequence
from fractions import Fraction
from pathlib import Path
from typing import TYPE_CHECKING

import resvg_py

from beatwright.model import JsonObject
from beatwright.project import load_project, media_path
from beatwright.project.canvas import canvas_size
from beatwright.render.frames import render_draw_frames_svg
from beatwright.runtime.path_timeline import PathSession, is_path_timeline
from beatwright.targets.video.export import (
    VideoProfile,
    _duration,
    _effective_profile,
    _text_target,
)

if TYPE_CHECKING:
    from beatwright.compiler.config import ConfiguredTimeline
    from beatwright.runtime.timeline_raster import TimelineRaster

# Bound the projection's cost by sampling and report the measurement behind it.
MAX_SAMPLE_FRAMES = 24
# The audio track is delivered through AAC at the export's own rate.
AAC_BITS_PER_SECOND = 192_000


def _sample_instants(duration: Fraction, fps: int) -> list[Fraction]:
    """Spread the sample over the piece. Use one frame if the piece is shorter."""
    frames = max(1, math.ceil(duration * fps))
    count = min(MAX_SAMPLE_FRAMES, frames)
    # Convert the duration from seconds to the renderer's millisecond clock.
    return [
        Fraction((index * (frames - 1) // max(1, count - 1)) * 1000, fps) for index in range(count)
    ]


def _encode_sample(
    profile: VideoProfile,
    svgs: Sequence[str],
    raster: TimelineRaster | None,
    *,
    paths: PathSession | None = None,
    instants: Sequence[Fraction] = (),
) -> int:
    """Encode the sampled frames with the delivery's own settings, in bytes."""
    with tempfile.TemporaryDirectory(prefix="beatwright-video-estimate-") as temporary:
        stage = Path(temporary)
        for index, svg in enumerate(svgs):
            payload = (
                raster.render(svg, profile.width, profile.height)
                if raster is not None
                else resvg_py.svg_to_bytes(
                    svg_string=svg,
                    width=profile.width,
                    height=profile.height,
                    background="#0c1520",
                )
            )
            (stage / f"{index:05d}.png").write_bytes(bytes(payload))
        inputs = ["-framerate", str(profile.fps), "-i", str(stage / "%05d.png")]
        if paths is not None:
            raw = stage / "frames.yuv"
            with raw.open("wb") as stream:
                for instant in instants:
                    stream.write(paths.render(instant, width=profile.width, format="yuv420p"))
            inputs = [
                "-f",
                "rawvideo",
                "-pix_fmt",
                "yuv420p",
                "-video_size",
                f"{profile.width}x{profile.height}",
                "-framerate",
                str(profile.fps),
                "-i",
                str(raw),
            ]
        video = stage / "sample.mp4"
        command = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-nostdin",
            "-y",
            *inputs,
            "-c:v",
            "libx264",
            "-preset",
            "medium",
            "-crf",
            str(profile.crf),
            "-pix_fmt",
            "yuv420p",
            "-threads",
            "1",
            "-map_metadata",
            "-1",
            "-metadata",
            "creation_time=1970-01-01T00:00:00Z",
            str(video),
        ]
        result = subprocess.run(command, capture_output=True, text=True)
        if result.returncode != 0 or not video.is_file():
            raise RuntimeError(f"FFmpeg failed on the estimate sample: {result.stderr[-512:]}")
        return video.stat().st_size


def _projected_size(
    profile: VideoProfile,
    duration: Fraction,
    instants: Sequence[Fraction],
    sample_svg: Callable[[Fraction], str],
    raster: TimelineRaster | None,
    audio: Path | None,
) -> tuple[int, float]:
    """Render the sample, encode it, and return the projected video bytes."""
    svgs = [sample_svg(instant) for instant in instants]
    sample_bytes = _encode_sample(profile, svgs, raster)
    per_frame = sample_bytes / len(instants) if instants else 0.0
    projected_video = math.ceil(per_frame * math.ceil(duration * profile.fps))
    return projected_video, per_frame


def estimate_video(
    directory: Path,
    profile: VideoProfile | None = None,
    *,
    timeline: ConfiguredTimeline | tuple[Path, str] | None = None,
    budget_bytes: int | None = None,
) -> JsonObject:
    """Measure a video delivery's frame count and project its size.

    The duration and frame count are exact. The estimate samples up to 24 frames
    across the video, encodes them with the profile's settings and extrapolates
    from the measured rate. The result includes the sample measurements.

    Args:
        directory: The project or the delivery copy holding the timeline.
        profile: Output dimensions, frame rate and H.264 quality.
        timeline: A registered compiled timeline and its manifest SHA-256.
        budget_bytes: An optional bound the projection is measured against.

    Raises:
        ValueError: The project cannot deliver a video under the profile.
    """
    from beatwright.compiler.config import ConfiguredTimeline
    from beatwright.compiler.registry import export_build
    from beatwright.runtime.timeline import TimelineSession
    from beatwright.runtime.timeline_raster import load_timeline_raster

    directory = directory.resolve()
    project, lyrics = load_project(directory)
    profile = _effective_profile(project, profile)
    canvas = canvas_size(project)
    if timeline is not None and not isinstance(timeline, ConfiguredTimeline):
        timeline = ConfiguredTimeline(Path(timeline[0]), str(timeline[1]))
    audio_name = project.get("media", {}).get("audio_path")
    audio = media_path(audio_name, directory) if audio_name else None
    if audio and not audio.is_file():
        raise FileNotFoundError(f"Original project audio is missing at {audio}")

    if timeline is not None:
        if profile.width * canvas[1] != profile.height * canvas[0]:
            raise ValueError("Compiled timeline video requires the original canvas aspect ratio")
        if is_path_timeline(timeline.directory):
            with PathSession(
                timeline.directory, expected_sha256=timeline.sha256, expected_canvas=canvas
            ) as paths:
                duration, _ = _duration(
                    project, lyrics, [], audio, timeline_end_ms=paths.duration_ms
                )
                instants = _sample_instants(duration, profile.fps)
                per_frame = _encode_sample(profile, (), None, paths=paths, instants=instants) / len(
                    instants
                )
                projected_video = math.ceil(per_frame * math.ceil(duration * profile.fps))
                manifest_sha256: str | None = paths.manifest_sha256
        else:
            raster = load_timeline_raster()
            with TimelineSession(timeline.directory) as session:
                if session.manifest_sha256 != timeline.sha256:
                    raise ValueError("Timeline manifest does not match the publication identity")
                duration, _ = _duration(
                    project, lyrics, [], audio, timeline_end_ms=session.duration_ms
                )
                instants = _sample_instants(duration, profile.fps)

                def sample(instant: Fraction) -> str:
                    return render_draw_frames_svg(
                        canvas[0],
                        canvas[1],
                        [session.sample(instant)],
                        directory=directory,
                        transparent=raster is not None,
                        flat_image_timeline=True,
                        output_size=(profile.width, profile.height),
                        crop_flat_layers=raster is not None,
                    )

                projected_video, per_frame = _projected_size(
                    profile, duration, instants, sample, raster, audio
                )
                manifest_sha256 = session.manifest_sha256
    else:
        with export_build(directory, raster_target=lambda p: _text_target(p, profile)) as published:
            scenes = list(published.scenes().values())
            duration, _ = _duration(project, lyrics, scenes, audio)
            instants = _sample_instants(duration, profile.fps)

            def sample(instant: Fraction) -> str:
                width, height = canvas_size(published.project)
                return render_draw_frames_svg(
                    width,
                    height,
                    published.draw_frames(instant),
                    directory=published.root,
                    output_size=(profile.width, profile.height),
                )

            projected_video, per_frame = _projected_size(
                profile, duration, instants, sample, None, audio
            )
            manifest_sha256 = None
    frames = math.ceil(duration * profile.fps)
    if frames > 1_000_000:
        raise ValueError("Video exceeds the one-million-frame safety limit")
    projected_audio = math.ceil(AAC_BITS_PER_SECOND / 8 * float(duration)) if audio else 0
    projected = projected_video + projected_audio
    report: JsonObject = {
        "target": "video",
        "estimate_kind": "sampled_projection",
        "profile": {
            "width": profile.width,
            "height": profile.height,
            "fps": profile.fps,
            "crf": profile.crf,
        },
        "duration_seconds": round(float(duration), 3),
        "frames": frames,
        "sampled_frames": len(instants),
        "sample_bytes_per_frame": round(per_frame, 1),
        "projected_video_bytes": projected_video,
        "projected_audio_bytes": projected_audio,
        "projected_bytes": projected,
        "timeline_manifest_sha256": manifest_sha256,
    }
    if budget_bytes is not None:
        report["budget_headroom_bytes"] = budget_bytes - projected
    return report
