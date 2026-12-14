"""Verified vector playback track for the browser player."""

from __future__ import annotations

import hashlib
import json
import math
import re
import struct
from collections.abc import Callable, Collection
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Self

from beatwright.model import JsonObject
from beatwright.runtime.playback import (
    DRAWABLE,
    FRAME_HEADER,
    PAGE_HEADER,
    PAGE_MAGIC,
    PAGE_VERSION,
    SCHEMA,
)

_DIGEST = re.compile(r"[0-9a-f]{64}")
_FILE = re.compile(r"[0-9]{4}\.bin")


@dataclass
class _PlaybackPreview:
    directory: Path
    project: JsonObject
    manifest: JsonObject
    manifest_sha256: str
    build_id: str
    audio: Path | None
    audio_sha256: str | None
    lease: TemporaryDirectory[str]

    def close(self: Self) -> None:
        self.lease.cleanup()


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _read_bounded(path: Path, limit: int, kind: str) -> bytes:
    """Read a track file without trusting its declared size."""
    with path.open("rb") as source:
        data = source.read(limit + 1)
    _require(len(data) <= limit, f"Playback {kind} exceeds {limit} bytes")
    return data


def read_playback(
    directory: Path,
    expected: str | Collection[str],
    *,
    visit: Callable[[JsonObject, int, bytes], None] | None = None,
) -> tuple[JsonObject, str]:
    """Load a playback track and verify every page against its manifest."""
    raw = _read_bounded(directory / "manifest.json", 4 * 1024 * 1024, "manifest")
    manifest = json.loads(raw)
    _require(isinstance(manifest, dict), "Playback manifest is not an object")
    _require(manifest.get("schema") == SCHEMA, "Unsupported playback track")
    _require(isinstance(manifest.get("timeline_sha256"), str), "Missing playback timeline hash")
    allowed = {expected} if isinstance(expected, str) else set(expected)
    _require(
        manifest.get("timeline_sha256") in allowed,
        "Playback track does not match the compiled timeline",
    )
    canvas = manifest.get("canvas")
    _require(
        isinstance(canvas, list)
        and len(canvas) == 2
        and all(type(value) is int and value > 0 for value in canvas),
        "Playback canvas is invalid",
    )
    _require(
        type(manifest.get("duration_ms")) is int and manifest["duration_ms"] > 0,
        "Playback duration is invalid",
    )
    _require(
        type(manifest.get("fps")) is int and 1 <= manifest["fps"] <= 120,
        "Playback frame rate is invalid",
    )
    _require(
        type(manifest.get("page_seconds")) is int and 1 <= manifest["page_seconds"] <= 30,
        "Playback page duration is invalid",
    )
    assets = manifest.get("assets")
    _require(isinstance(assets, list), "Playback assets are invalid")
    _require(len(assets) <= 65536, "Playback asset count is invalid")
    for asset in assets:
        _require(
            isinstance(asset, dict)
            and isinstance(asset.get("digest"), str)
            and _DIGEST.fullmatch(asset["digest"]) is not None
            and type(asset.get("width")) is int
            and asset["width"] > 0
            and type(asset.get("height")) is int
            and asset["height"] > 0,
            "Playback asset is invalid",
        )
    pages = manifest.get("pages")
    _require(isinstance(pages, list) and 1 <= len(pages) <= 8192, "Playback pages are invalid")
    for index, page in enumerate(pages):
        _require(isinstance(page, dict), "Playback page is invalid")
        name = page.get("file")
        digest = page.get("sha256")
        size = page.get("bytes")
        _require(
            isinstance(name, str)
            and _FILE.fullmatch(name) is not None
            and isinstance(digest, str)
            and _DIGEST.fullmatch(digest) is not None
            and type(size) is int
            and 0 < size <= 32 * 1024 * 1024,
            "Playback page metadata is invalid",
        )
        payload = _read_bounded(directory / name, 32 * 1024 * 1024, f"page {name}")
        _require(
            len(payload) == size and hashlib.sha256(payload).hexdigest() == digest,
            f"Playback page {name} changed after the build",
        )
        if visit is not None:
            visit(manifest, index, payload)
    return manifest, hashlib.sha256(raw).hexdigest()


def _inspect_page(
    manifest: JsonObject, index: int, data: bytes, at_ms: int | None
) -> JsonObject | None:
    """Read the stored frame nearest the requested time using the browser's clock."""
    page = manifest["pages"][index]
    fps = manifest["fps"]
    duration = manifest["duration_ms"]
    span = manifest["page_seconds"] * 1000
    start = index * span
    end = min(duration, start + span)
    _require(duration <= 2147483647, "Playback duration exceeds the song clock")
    frames = max(1, round((end - start) * fps / 1000))
    _require(
        len(manifest["pages"]) == (duration + span - 1) // span
        and page.get("file") == f"{index:04d}.bin"
        and all(type(page.get(key)) is int for key in ("start_ms", "end_ms", "frames"))
        and page.get("start_ms") == start
        and page.get("end_ms") == end
        and page.get("frames") == frames,
        "Playback page ranges do not match the track clock",
    )
    problem = f"Invalid playback page {index:04d}.bin"
    _require(len(data) >= PAGE_HEADER.size, problem)
    magic, version, clock, rate, count, total, assets = PAGE_HEADER.unpack_from(data)
    _require(
        (magic, version, clock, rate, count) == (PAGE_MAGIC, PAGE_VERSION, start, fps, frames),
        problem,
    )
    offset = PAGE_HEADER.size + 2 * assets
    _require(len(data) == offset + frames * FRAME_HEADER.size + total * DRAWABLE.size, problem)
    table = struct.unpack_from(f"<{assets}H", data, PAGE_HEADER.size)
    _require(all(i < len(manifest["assets"]) for i in table), problem)
    choice = None
    if at_ms is not None and start <= at_ms < end:
        choice = min(frames - 1, ((at_ms - start) * fps + 500) // 1000)
    sample = None
    for frame in range(frames):
        _require(offset + FRAME_HEADER.size <= len(data), problem)
        (rows,) = FRAME_HEADER.unpack_from(data, offset)
        offset += FRAME_HEADER.size
        limit = offset + rows * DRAWABLE.size
        _require(limit <= len(data), problem)
        if frame == choice:
            drawables = []
            for row in DRAWABLE.iter_unpack(memoryview(data)[offset:limit]):
                local, *_, opacity, red, green, blue, alpha = row
                _require(local < assets and math.isfinite(opacity), problem)
                drawables.append(
                    {"asset": table[local], "opacity": opacity, "rgba": [red, green, blue, alpha]}
                )
            sample = {
                "requested_ms": at_ms,
                "sample_ms": start + frame * 1000 / fps,
                "page": index,
                "index_in_page": frame,
                "drawables": drawables,
            }
        offset = limit
    _require(offset == len(data), problem)
    return sample


def check_playback(
    directory: Path, timeline: tuple[Path, str], *, at_ms: int | None = None
) -> JsonObject:
    """Check the track against a pinned image timeline and optionally inspect a stored frame."""
    from beatwright.runtime.path_timeline import KIND, read_manifest
    from beatwright.runtime.timeline import timeline_content_digest

    compiled, pin = timeline
    digest, document = read_manifest(compiled)
    _require(digest == pin, "Timeline manifest changed before playback verification")
    _require(document.get("kind") != KIND, "Playback requires a compiled image timeline")
    content = timeline_content_digest(document)
    sample = None

    def inspect(manifest: JsonObject, index: int, data: bytes) -> None:
        nonlocal sample
        if index == 0:
            _require(
                manifest["canvas"] == document["canvas"],
                "Playback canvas differs from the timeline",
            )
            _require(
                at_ms is None or 0 <= at_ms < manifest["duration_ms"],
                "Choose a time within the playback track (the end is exclusive)",
            )
        if (frame := _inspect_page(manifest, index, data, at_ms)) is not None:
            sample = frame

    manifest, track_sha = read_playback(directory, {pin, content}, visit=inspect)
    _require(read_manifest(compiled)[0] == pin, "Timeline changed during playback verification")
    raw = _read_bounded(directory / "manifest.json", 4 * 1024 * 1024, "manifest")
    _require(hashlib.sha256(raw).hexdigest() == track_sha, "Playback changed during verification")
    return {
        "verified": True,
        "directory": str(directory),
        "timeline_manifest_sha256": pin,
        "timeline_content_sha256": content,
        "playback_manifest_sha256": track_sha,
        "pages": len(manifest["pages"]),
        "frames": sum(page["frames"] for page in manifest["pages"]),
        "fps": manifest["fps"],
        "duration_ms": manifest["duration_ms"],
        "sample": sample,
    }
