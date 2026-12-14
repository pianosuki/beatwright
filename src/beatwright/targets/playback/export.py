"""Build a paged vector playback track from a compiled timeline."""

from __future__ import annotations

import hashlib
import json
import math
import struct
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Self, cast

from beatwright.model import JsonObject
from beatwright.project import load_project
from beatwright.render.timeline_visibility import visible_timeline_frame
from beatwright.runtime.playback import (
    DRAWABLE,
    FRAME_HEADER,
    PAGE_HEADER,
    PAGE_MAGIC,
    PAGE_VERSION,
    SCHEMA,
)
from beatwright.runtime.timeline import TimelineSession, timeline_content_digest
from beatwright.targets.delivery import preflight_output, publish_output


@dataclass(frozen=True)
class PlaybackProfile:
    """Playback frame rate and page duration."""

    fps: int = 30
    page_seconds: int = 2

    def __post_init__(self: Self) -> None:
        if type(self.fps) is not int or not 1 <= self.fps <= 120:
            raise ValueError("Playback frame rate must be 1..120 fps")
        if type(self.page_seconds) is not int or not 1 <= self.page_seconds <= 30:
            raise ValueError("Playback page duration must be 1..30 seconds")


def _byte(value: float) -> int:
    return max(0, min(255, round(value * 255)))


def _page_bytes(
    start_ms: int,
    profile: PlaybackProfile,
    frames: list[list[list[object]]],
    assets: list[int],
) -> bytes:
    total = sum(len(rows) for rows in frames)
    header = PAGE_HEADER.pack(
        PAGE_MAGIC,
        PAGE_VERSION,
        start_ms,
        profile.fps,
        len(frames),
        total,
        len(assets),
    )
    table = struct.pack(f"<{len(assets)}H", *assets) if assets else b""
    body = bytearray()
    for rows in frames:
        body += FRAME_HEADER.pack(len(rows))
        for row in rows:
            local, a, b, c, d, tx, ty, width, height, opacity, red, green, blue, alpha = row
            body += DRAWABLE.pack(
                local,
                a,
                b,
                c,
                d,
                tx,
                ty,
                width,
                height,
                opacity,
                _byte(cast(float, red)),
                _byte(cast(float, green)),
                _byte(cast(float, blue)),
                _byte(cast(float, alpha)),
            )
    return header + table + bytes(body)


def build_playback(
    directory: Path,
    output: Path,
    profile: PlaybackProfile | None = None,
    *,
    timeline: tuple[Path, str] | None = None,
    progress: Callable[[int, int], None] | None = None,
) -> JsonObject:
    """Sample the compiled timeline into paged drawable frames."""
    from beatwright.compiler.config import configured_timeline

    if output.is_symlink():
        raise ValueError("Playback output cannot be a symbolic link")
    directory, output = directory.resolve(), output.resolve()
    if timeline is None:
        timeline = configured_timeline(directory)
    if timeline is None:
        raise ValueError("Playback requires a compiled timeline")
    compiled, digest = timeline
    from beatwright.runtime.path_timeline import KIND, UNSUPPORTED, read_manifest

    manifest_sha256, timeline_manifest = read_manifest(compiled)
    if manifest_sha256 != digest:
        raise ValueError("Timeline manifest does not match the publication identity")
    if timeline_manifest.get("kind") == KIND:
        raise ValueError(UNSUPPORTED)
    content_digest = timeline_content_digest(timeline_manifest)
    compiled = compiled.resolve()
    if output.is_relative_to(compiled) or compiled.is_relative_to(output):
        raise ValueError("Playback output must not overlap the compiled timeline")
    project, _ = load_project(directory)
    preflight_output(directory, output, project, "playback")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".beatwright-playback-", dir=output.parent) as temp:
        stage = Path(temp)
        result = _write_track(
            stage, profile or PlaybackProfile(), compiled, digest, content_digest, progress
        )
        if read_manifest(compiled)[0] != digest:
            raise ValueError("Timeline changed during playback export")
        publish_output(directory, output, project, "playback", stage)
    return {"directory": str(output), **result}


def _write_track(
    output: Path,
    profile: PlaybackProfile,
    compiled: Path,
    digest: str,
    content_digest: str,
    progress: Callable[[int, int], None] | None,
) -> JsonObject:
    """Write one complete track into an empty staging directory."""
    assets: list[JsonObject] = []
    asset_index: dict[str, int] = {}
    pages: list[JsonObject] = []
    total_frames = 0
    with TimelineSession(compiled, expected_sha256=digest) as session:
        width, height = session.canvas
        duration = session.duration_ms
        page_ms = profile.page_seconds * 1000
        page_count = max(1, math.ceil(duration / page_ms))
        for page_number in range(page_count):
            start = page_number * page_ms
            end = min(duration, start + page_ms)
            frame_count = max(1, round((end - start) * profile.fps / 1000))
            local_assets: list[int] = []
            local_index: dict[int, int] = {}
            frames: list[list[list[object]]] = []
            for index in range(frame_count):
                time = Fraction(start) + Fraction(index * 1000, profile.fps)
                frame = visible_timeline_frame(session.sample(time), width, height)
                rows: list[list[object]] = []
                drawables = frame.get("drawables")
                if not isinstance(drawables, list):
                    raise ValueError("Playback frame has no drawable list")
                for item in drawables:
                    drawable = cast(JsonObject, item)
                    asset = cast(JsonObject, drawable["asset"])
                    asset_digest = cast(str, asset["capture_sha256"])
                    if asset_digest not in asset_index:
                        asset_index[asset_digest] = len(assets)
                        assets.append(
                            {
                                "digest": asset_digest,
                                "width": cast(int, asset["pixel_width"]),
                                "height": cast(int, asset["pixel_height"]),
                            }
                        )
                    global_index = asset_index[asset_digest]
                    if global_index not in local_index:
                        local_index[global_index] = len(local_assets)
                        local_assets.append(global_index)
                    mapping = cast(JsonObject, drawable["map"])
                    color_value = drawable.get("color")
                    color = (
                        cast(JsonObject, color_value)
                        if isinstance(color_value, dict)
                        else {"r": 1.0, "g": 1.0, "b": 1.0, "a": 1.0}
                    )
                    rows.append(
                        [
                            local_index[global_index],
                            cast(float, mapping["a"]),
                            cast(float, mapping["b"]),
                            cast(float, mapping["c"]),
                            cast(float, mapping["d"]),
                            cast(float, mapping["tx"]),
                            cast(float, mapping["ty"]),
                            cast(float, drawable["width"]),
                            cast(float, drawable["height"]),
                            cast(float, drawable["opacity"]),
                            cast(float, color["r"]),
                            cast(float, color["g"]),
                            cast(float, color["b"]),
                            cast(float, color["a"]),
                        ]
                    )
                frames.append(rows)
            payload = _page_bytes(start, profile, frames, local_assets)
            name = f"{page_number:04d}.bin"
            (output / name).write_bytes(payload)
            pages.append(
                {
                    "file": name,
                    "sha256": hashlib.sha256(payload).hexdigest(),
                    "bytes": len(payload),
                    "start_ms": start,
                    "end_ms": end,
                    "frames": frame_count,
                }
            )
            total_frames += frame_count
            if progress is not None:
                progress(page_number + 1, page_count)

    manifest: JsonObject = {
        "schema": SCHEMA,
        "timeline_sha256": content_digest,
        "canvas": [width, height],
        "duration_ms": duration,
        "fps": profile.fps,
        "page_seconds": profile.page_seconds,
        "assets": assets,
        "pages": pages,
    }
    (output / "manifest.json").write_text(
        json.dumps(manifest, separators=(",", ":"), sort_keys=True), encoding="utf-8"
    )
    return {
        "pages": len(pages),
        "frames": total_frames,
        "assets": len(assets),
        "bytes": sum(page["bytes"] for page in pages),
    }


def main() -> int:
    """Build a playback track from the command line for one project."""
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--fps", type=int, default=30)
    parser.add_argument("--page-seconds", type=int, default=2)
    args = parser.parse_args()
    result = build_playback(
        args.directory,
        args.output,
        PlaybackProfile(fps=args.fps, page_seconds=args.page_seconds),
        progress=lambda done, total: print(f"page {done}/{total}", file=sys.stderr),
    )
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
