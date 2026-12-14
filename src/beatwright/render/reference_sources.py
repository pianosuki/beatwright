"""Source-bound reference text inventories for captured draw scenes."""

from __future__ import annotations

import os
import tempfile
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, replace
from pathlib import Path
from typing import Self, cast

from beatwright.model import JsonObject
from beatwright.model.limits import artwork_limits
from beatwright.model.text_runs import TextRun
from beatwright.render.outlines import ReferenceCaptureCost
from beatwright.render.reference_text import (
    MAX_SET_SOURCE_BYTES,
    MAX_SOURCE_BYTES,
    CapturedTextMask,
    PreparedReferenceText,
    reproduce_reference_text,
)
from beatwright.render.scene import _canonical, _sha, _strict_json
from beatwright.render.text_density import TextRasterTarget

MAX_SIDECAR_BYTES = 20 * 1024 * 1024


class ReferenceCapturePool:
    """Own unique immutable source and PNG bytes for one held scene set."""

    def __init__(self: Self) -> None:
        self.records: dict[str, PreparedReferenceText] = {}
        self.masks: dict[str, CapturedTextMask] = {}
        self.source_bytes = self.png_bytes = self.pixels = 0

    def retain(self: Self, prepared: PreparedReferenceText) -> PreparedReferenceText:
        """Retain a prepared source and its unique masks by digest."""
        existing = self.records.get(prepared.source_sha256)
        if existing is not None:
            if existing != prepared:
                raise ValueError("Reference source digest has conflicting captured data")
            return existing
        source_bytes = len(prepared.source_json.encode("utf-8"))
        masks = []
        pending: dict[str, CapturedTextMask] = {}
        for mask in prepared.captured_masks:
            digest = mask.asset.capture_sha256
            held = self.masks.get(digest) or pending.get(digest)
            if held is not None and held != mask:
                raise ValueError("Reference mask digest has conflicting captured data")
            masks.append(mask if held is None else held)
            if held is None:
                pending[digest] = mask
        png_bytes = sum(len(mask.data) for mask in pending.values())
        pixels = sum(mask.asset.pixel_width * mask.asset.pixel_height for mask in pending.values())
        if len(self.records) >= 256:
            raise ValueError("Reference preparation set exceeds 256 unique runs")
        if self.source_bytes + source_bytes > 16 * 1024 * 1024:
            raise ValueError("Reference preparation sources exceed 16 MiB")
        if self.png_bytes + png_bytes > 32 * 1024 * 1024:
            raise ValueError("Reference preparation PNGs exceed 32 MiB")
        if self.pixels + pixels > 16 * 1024 * 1024:
            raise ValueError("Reference preparation masks exceed 16 Mi-pixels")
        retained = replace(prepared, captured_masks=tuple(masks))
        self.records[prepared.source_sha256] = retained
        self.masks.update(pending)
        self.source_bytes += source_bytes
        self.png_bytes += png_bytes
        self.pixels += pixels
        return retained


class ReferencePreparationBudget:
    """Bound logical producer work before raster allocations."""

    def __init__(self: Self) -> None:
        self.runs = self.contributions = self.pixels = self.outline_bytes = 0
        self.capture_pixels = 0
        self.path_captures: set[str] = set()

    def admit_path_capture(self: Self, identity: str, pixels: int) -> None:
        """Charge each distinct path capture once."""
        if identity in self.path_captures:
            return
        if len(self.path_captures) >= 256:
            raise ValueError("Path preparation set exceeds 256 authored captures")
        self.admit_capture(pixels)
        self.path_captures.add(identity)

    def admit_capture(self: Self, pixels: int) -> None:
        """Charge capture pixels against the combined preparation limit."""
        total = self.capture_pixels + pixels
        self._check_combined(self.pixels, total)
        self.capture_pixels = total

    @staticmethod
    def _check_combined(reference_pixels: int, capture_pixels: int) -> None:
        limit = artwork_limits()[0]
        if reference_pixels + capture_pixels > limit:
            raise ValueError(f"Prepared raster set exceeds {limit} pixels of pending work")

    def admit(self: Self, plan: ReferenceCaptureCost) -> None:
        """Charge a reference run's contributions, raster work, and outlines."""
        counts = (
            self.runs + 1,
            self.contributions + plan.contributions,
            self.pixels + plan.draw_pixels + plan.assembly_pixels,
            self.outline_bytes + plan.outline_bytes,
        )
        if counts[0] > 256 or counts[1] > 32768:
            raise ValueError("Reference preparation set exceeds its glyph count budget")
        if counts[2] > 32 * 1024 * 1024:
            raise ValueError("Reference preparation set exceeds 32 Mi-pixels pending work")
        if counts[3] > 32 * 1024 * 1024:
            raise ValueError("Reference preparation set exceeds 32 MiB outline work")
        self._check_combined(counts[2], self.capture_pixels)
        self.runs, self.contributions, self.pixels, self.outline_bytes = counts


def validate_reference_sources(value: object, drawables: Sequence[JsonObject]) -> JsonObject:
    """Validate complete row bindings before any source replay or file access."""
    if type(value) is not dict or set(value) != {"version", "sources", "bindings"}:
        raise ValueError("Reference source sidecar fields are invalid")
    if type(value["version"]) is not int or value["version"] != 1:
        raise ValueError("Reference source sidecar version is invalid")
    sources, bindings = value["sources"], value["bindings"]
    if type(sources) is not dict or len(sources) > 64:
        raise ValueError("Reference sources require at most 64 source bodies")
    if type(bindings) is not list or len(bindings) > 64:
        raise ValueError("Reference sources require at most 64 drawable bindings")
    rows = {row["id"]: row for row in drawables if row["kind"] == "text"}
    used, seen = set(), set()
    total = 0
    parsed = {}
    for digest, body in sources.items():
        if (
            type(digest) is not str
            or len(digest) != 64
            or any(char not in "0123456789abcdef" for char in digest)
            or type(body) is not str
            or len(body) > MAX_SOURCE_BYTES
        ):
            raise ValueError("Reference source identity or body is invalid")
        data = body.encode("utf-8")
        total += len(data)
        if len(data) > MAX_SOURCE_BYTES or total > MAX_SET_SOURCE_BYTES:
            raise ValueError("Reference source bodies exceed their byte budget")
        if _sha(data) != digest:
            raise ValueError("Reference source body differs from its digest")
        source = _strict_json(body)
        if type(source) is not dict or _canonical(source) != body:
            raise ValueError("Reference source body requires canonical JSON")
        parsed[digest] = TextRun.from_dict(source.get("run"))
    for binding in bindings:
        if type(binding) is not dict or set(binding) != {"drawable_id", "source_sha256"}:
            raise ValueError("Reference source binding fields are invalid")
        name, digest = binding["drawable_id"], binding["source_sha256"]
        if type(name) is not str or name not in rows or name in seen:
            raise ValueError("Reference source requires exactly one binding per text drawable")
        if type(digest) is not str or digest not in parsed:
            raise ValueError("Reference source binding points to an absent source")
        if parsed[digest].to_dict() != rows[name]["text_run"]:
            raise ValueError("Reference source run differs from its bound drawable")
        seen.add(name)
        used.add(digest)
    if seen != set(rows) or used != set(sources):
        raise ValueError("Reference sources contain missing bindings or unused bodies")
    if len(_canonical(value).encode("utf-8")) > MAX_SIDECAR_BYTES:
        raise ValueError("Reference source transport exceeds 20 MiB")
    return value


def reproduce_reference_sources(
    directory: Path,
    value: JsonObject,
    drawables: Sequence[JsonObject],
    words: Mapping[str, str],
    *,
    cache: dict[str, PreparedReferenceText] | None = None,
    target: TextRasterTarget | None = None,
    admit_plan: Callable[[ReferenceCaptureCost], None] | None = None,
    pool: ReferenceCapturePool | None = None,
) -> tuple[PreparedReferenceText, ...]:
    """Reproduce unique bodies, retaining every placement for work accounting."""
    validate_reference_sources(value, drawables)
    cache = {} if cache is None else cache
    pool = ReferenceCapturePool() if pool is None else pool
    rows = {row["id"]: row for row in drawables}
    result = []
    checked_targets = set()
    for binding in value["bindings"]:
        digest = binding["source_sha256"]
        if target is not None and digest not in checked_targets:
            from beatwright.render.reference_text import ReferenceTextRequest

            source = cast("JsonObject", _strict_json(value["sources"][digest]))
            sampling = ReferenceTextRequest.from_dict(source["request"]).sampling
            if sampling is None or sampling.target != target:
                raise ValueError(
                    "Reference text raster target differs from held compilation target"
                )
            checked_targets.add(digest)
        if digest not in cache:
            cache[digest] = pool.retain(
                reproduce_reference_text(
                    directory, value["sources"][digest], words, admit_plan=admit_plan
                )
            )
        prepared = cache[digest]
        row = rows[binding["drawable_id"]]
        if prepared.run.to_dict() != row["text_run"]:
            raise ValueError("Reproduced reference run differs from its drawable")
        if (prepared.layout.width, prepared.layout.height) != (row["width"], row["height"]):
            raise ValueError("Reference layout differs from its drawable")
        result.append(prepared)
    return tuple(result)


def stage_reference_masks(
    directory: Path, prepared_records: Iterable[PreparedReferenceText]
) -> None:
    """Stage already admitted canonical bytes once, without decoding or repair."""
    from beatwright.render.images import read_image

    destination = directory / ".cache" / "assets"
    seen = set()
    for prepared in prepared_records:
        for mask in prepared.captured_masks:
            digest = mask.asset.capture_sha256
            if digest in seen:
                continue
            seen.add(digest)
            destination.mkdir(parents=True, exist_ok=True)
            path = destination / f"{digest}.png"
            if path.exists():
                if read_image(directory, asdict(mask.asset)) != mask.data:
                    raise ValueError("Existing reference mask differs from captured bytes")
                continue
            with tempfile.NamedTemporaryFile(dir=destination, delete=False) as temporary:
                temporary.write(mask.data)
                staged = Path(temporary.name)
            try:
                os.replace(staged, path)
            finally:
                staged.unlink(missing_ok=True)
