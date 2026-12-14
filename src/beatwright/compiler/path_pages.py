"""Compile sampled geometry into independently seekable, content-addressed pages."""

from __future__ import annotations

import hashlib
import json
import tempfile
import time
import zlib
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict, dataclass
from fractions import Fraction
from pathlib import Path

from beatwright.model import JsonObject
from beatwright.model.authoring import Canvas
from beatwright.model.path_exposure import Panorama, PathExposure
from beatwright.runtime.path_timeline import (
    HEADER,
    KIND,
    MAX_BYTES,
    MAX_HEADER,
    MAX_PAGES,
    MAX_SAMPLES,
    PAGE_BYTES,
    PAGE_FRAMES,
    VERSION,
    PathFile,
    PathSession,
)


@dataclass(frozen=True, slots=True)
class PathBatch:
    """One contiguous section of an authored path timeline."""

    canvas: Canvas
    fps: int
    end: Fraction
    work: int
    panorama: Panorama | None
    samples: Iterable[tuple[Fraction, bytes]]


@dataclass(frozen=True, slots=True)
class PathTimeline:
    """A single-use sequence of captures and their video lighting."""

    batches: Iterable[PathBatch]
    exposure: Callable[[Fraction], PathExposure] | None


def _store(directory: Path, payload: bytes) -> str:
    digest = hashlib.sha256(payload).hexdigest()
    (directory / (digest + ".bwp")).write_bytes(payload)
    return digest


def build_path_pages(document: PathTimeline, directory: Path) -> JsonObject:
    """Stream bounded pages and keep the optional shared panorama separate."""
    directory.mkdir(parents=True, exist_ok=True)
    pages: list[JsonObject] = []
    buffer = bytearray()
    frames = total = count = 0
    end = None
    config = None
    sky = None
    default = PathExposure(16, 235)

    def flush() -> None:
        nonlocal frames, total
        compressed = zlib.compress(buffer, level=1)
        total += max(len(compressed), len(buffer))
        if total > MAX_BYTES or len(pages) >= MAX_PAGES:
            raise ValueError("Path timeline exceeds 512 MiB or page count limit")
        pages.append(
            {
                "sha256": _store(directory, compressed),
                "bytes": len(compressed),
                "decoded": len(buffer),
            }
        )
        buffer.clear()
        frames = 0

    for batch in document.batches:
        settings = batch.canvas, batch.fps, batch.work, batch.panorama
        if config is None:
            config = settings
            texture = batch.panorama
            if texture is not None:
                total += len(texture.pixels)
                sky = {
                    "width": texture.width,
                    "height": texture.height,
                    "sha256": _store(directory, texture.pixels),
                }
        if config != settings:
            raise ValueError("Path captures must share a canvas, fps, work limit and panorama")
        empty = True
        for t, packet in batch.samples:
            if (empty and end is not None and t != end) or t >= batch.end:
                raise ValueError("Path captures must be contiguous on the same clock")
            empty = False
            count += 1
            if count > MAX_SAMPLES:
                raise ValueError("Path timeline exceeds 65536 samples")
            levels = document.exposure(t) if document.exposure is not None else default
            if not isinstance(levels, PathExposure):
                raise TypeError("Exposure must return a PathExposure at each sample")
            data = json.dumps(
                [t.numerator, t.denominator, asdict(levels)], separators=(",", ":"), allow_nan=False
            ).encode()
            if len(data) > MAX_HEADER or not 8 <= len(packet) <= 4 << 20:
                raise ValueError("Invalid path sample size")
            if (
                frames >= PAGE_FRAMES
                or len(buffer) + HEADER.size + len(data) + len(packet) > PAGE_BYTES
            ):
                flush()
            buffer.extend(HEADER.pack(len(data), len(packet)))
            buffer.extend(data)
            buffer.extend(packet)
            frames += 1
        if empty:
            raise ValueError("Empty path capture")
        end = batch.end
    if config is None or end is None or end.denominator != 1:
        raise ValueError("A path timeline needs captures ending at a whole millisecond")
    flush()
    canvas, fps, work, _ = config
    return {
        "version": VERSION,
        "kind": KIND,
        "canvas": [canvas.width, canvas.height],
        "end_ms": int(end),
        "fps": fps,
        "max_work": work,
        "pages": pages,
        "panorama": sky,
    }


@dataclass(frozen=True, slots=True)
class _VerifiedPaths:
    directory: Path
    manifest: bytes
    files: tuple[PathFile, ...]


def verify_path_pages(
    directory: Path, summary: JsonObject, canvas: tuple[int, int], source_sha256: str
) -> JsonObject:
    """Construct the manifest in the parent and admit only referenced bytes."""
    doc = {
        k: summary[k]
        for k in ("version", "kind", "canvas", "end_ms", "fps", "max_work", "panorama")
    }
    doc["pages"] = [summary["pages"][str(i)] for i in range(len(summary["pages"]))]
    doc["source_sha256"] = source_sha256
    raw = json.dumps(doc, sort_keys=True, indent=2, allow_nan=False).encode() + b"\n"
    with (directory / "manifest.json").open("xb") as out:
        out.write(raw)
    with PathSession(
        directory, expected_sha256=hashlib.sha256(raw).hexdigest(), expected_canvas=canvas
    ) as session:
        return {
            **session.report(),
            "proof": _VerifiedPaths(directory, raw, tuple(session.files())),
            "module": summary["module"],
            "module_hash": summary["module_hash"],
            "timing_ms": summary.get("timing_ms", {}),
        }


def publish_paths(
    directory: Path, timeline: Mapping[str, object], expected_revision: int
) -> JsonObject:
    """Copy only verified content and register it through the project's atomic swap."""
    from beatwright.compiler.config import register_timeline

    started = time.perf_counter()
    proof = timeline.get("proof")
    if type(proof) is not _VerifiedPaths:
        raise ValueError("Missing path verification")
    digest = hashlib.sha256(proof.manifest).hexdigest()
    doc = json.loads(proof.manifest)
    if (
        timeline.get("source_sha256") != doc["source_sha256"]
        or timeline.get("manifest_sha256") != digest
    ):
        raise ValueError("Path timeline identity changed after verification")
    with tempfile.TemporaryDirectory(prefix=".timeline-", dir=directory) as lease:
        stage = Path(lease)
        for file in proof.files:
            data = file.read(proof.directory)
            (stage / (file.digest + ".bwp")).write_bytes(data)
        (stage / "manifest.json").write_bytes(proof.manifest)
        receipt = register_timeline(
            directory,
            expected_revision,
            stage,
            manifest_sha256=digest,
            source_sha256=doc["source_sha256"],
        )
    timing = timeline.get("timing_ms")
    return {
        **{
            k: timeline[k]
            for k in (
                "kind",
                "pages",
                "samples",
                "runs",
                "artwork",
                "fps",
                "duration_ms",
                "warnings",
            )
        },
        "timeline_sha256": digest,
        "reused": 0,
        "timing_ms": {
            **(timing if isinstance(timing, dict) else {}),
            "publish": round((time.perf_counter() - started) * 1000),
        },
        **receipt,
    }
