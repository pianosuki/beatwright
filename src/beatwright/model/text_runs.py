"""Prepared reference glyph paint geometry for a single outer draw slot.

Capture rectangles are integer pixels, Y down from the shared baseline. A glyph's
size comes from its mask. Multiply pixel coordinates by font_size / pixel_em to
obtain logical coordinates. Empty captures use one transparent pixel at (0, 0).
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import struct
import sys
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Self

from beatwright.model import JsonObject
from beatwright.model.limits import MAX_PNG_PIXELS
from beatwright.model.paint import (
    MAX_GLYPHS,
    MAX_MASK_HEIGHT,
    MAX_MASK_WIDTH,
    MAX_SLOTS,
    PaintPartition,
)

if TYPE_CHECKING:
    from beatwright.model.scene import ImageAsset

PROFILE = "reference_glyph_paint_v1"
_MAX_EXACT_INT = (1 << 53) - 1
_SHA = re.compile(r"[0-9a-f]{64}")
_FIELDS = {
    "version",
    "profile",
    "geometry_sha256",
    "run_sha256",
    "font_size",
    "pixel_em",
    "glyph_count",
    "active_slots",
    "capture",
    "masks",
    "contributions",
}
_MASK_FIELDS = {"source_ref", "capture_sha256", "pixel_width", "pixel_height"}
_GLYPH_FIELDS = {"glyph_index", "mask_index", "left", "top", "slot"}


def _int(value: object, name: str, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"Text run {name} requires an integer in [{low}, {high}]")
    return value


def _fields(row: object, fields: set[str], name: str) -> JsonObject:
    if type(row) is not dict or row.keys() != fields:
        raise ValueError(f"Invalid text run {name} fields")
    return row


def _sequence[T](value: Sequence[T], name: str, limit: int, *, wire: bool = False) -> Sequence[T]:
    if type(value) not in ((list,) if wire else (tuple, list)) or len(value) > limit:
        raise ValueError(f"Text run {name} requires an array of at most {limit} entries")
    return value


def _digest(value: object, name: str) -> None:
    if type(value) is not str or not _SHA.fullmatch(value):
        raise ValueError(f"Invalid text run {name}")


def _mask(asset: ImageAsset) -> None:
    from beatwright.model.scene import ImageAsset

    if type(asset) is not ImageAsset or asset.source_ref != f"sha256:{asset.capture_sha256}":
        raise ValueError("Text run mask requires a canonical content-addressed ImageAsset")


@dataclass(frozen=True, slots=True)
class GlyphContribution:
    """Place one captured glyph mask and select its paint slot."""

    glyph_index: int
    mask_index: int
    left: int
    top: int
    slot: int


@dataclass(frozen=True, slots=True)
class TextRun:
    """The masks and ordered contributions for a prepared line of text."""

    geometry_sha256: str
    font_size: float
    pixel_em: int
    glyph_count: int
    active_slots: tuple[int, ...]
    masks: tuple[ImageAsset, ...]
    contributions: tuple[GlyphContribution, ...]

    def __post_init__(self: Self) -> None:
        _digest(self.geometry_sha256, "geometry_sha256")
        _int(self.pixel_em, "pixel_em", 1, 4096)
        _int(self.glyph_count, "glyph_count", 1, MAX_GLYPHS)
        if type(self.font_size) not in (int, float) or not 0 < self.font_size <= sys.float_info.max:
            raise ValueError("Text run font_size must be finite and positive")
        font_size = float(self.font_size)
        if font_size != self.font_size:
            raise ValueError("Text run font_size must be exactly representable as binary64")
        object.__setattr__(self, "font_size", font_size)
        for name, limit in (
            ("active_slots", MAX_SLOTS),
            ("masks", self.glyph_count),
            ("contributions", self.glyph_count),
        ):
            values = getattr(self, name)
            if type(values) is not tuple or len(values) > limit:
                raise ValueError(f"Text run {name} requires a tuple of at most {limit} entries")
        for slot in self.active_slots:
            _int(slot, "authored slot", 0, MAX_SLOTS - 1)
        if self.active_slots != tuple(sorted(set(self.active_slots))):
            raise ValueError("Text run active slots must be strictly increasing")
        for asset in self.masks:
            _mask(asset)
        if len({m.capture_sha256 for m in self.masks}) != len(self.masks):
            raise ValueError("Text run mask digests must be unique")
        previous = -1
        next_mask = 0
        used_slots = set()
        for glyph in self.contributions:
            if type(glyph) is not GlyphContribution:
                raise ValueError("Text run requires ordered glyph contributions")
            previous = _int(
                glyph.glyph_index, "visual glyph index", previous + 1, self.glyph_count - 1
            )
            _int(glyph.mask_index, "mask index", 0, min(next_mask, len(self.masks) - 1))
            if glyph.mask_index == next_mask:
                next_mask += 1
            asset = self.masks[glyph.mask_index]
            _int(glyph.left, "left", -_MAX_EXACT_INT, _MAX_EXACT_INT - asset.pixel_width)
            _int(glyph.top, "top", -_MAX_EXACT_INT, _MAX_EXACT_INT - asset.pixel_height)
            used_slots.add(_int(glyph.slot, "paint slot", 0, len(self.active_slots) - 1))
        if next_mask != len(self.masks) or len(used_slots) != len(self.active_slots):
            raise ValueError("Text run masks and active slots must each contribute ink")
        left, top, width, height = self.capture
        if width > MAX_MASK_WIDTH or height > MAX_MASK_HEIGHT or width * height > MAX_PNG_PIXELS:
            raise ValueError("Text run exceeds capture dimensions or pixel budget")
        # The producer admits aggregate padded glyph areas before rasterization.
        # Even cropped masks must fit this budget when counted once per draw.
        if self.draw_pixels > MAX_PNG_PIXELS:
            raise ValueError("Text run exceeds the aggregate glyph draw pixel budget")
        scale = self.font_size / self.pixel_em
        if scale == 0 or not all(
            math.isfinite(v * scale) for v in (left, top, left + width, top + height, width, height)
        ):
            raise ValueError("Text run exceeds finite logical registration")

    @property
    def capture(self: Self) -> tuple[int, int, int, int]:
        """Bound all glyph contributions in integer raster coordinates."""
        if not self.contributions:
            return (0, 0, 1, 1)
        left = min(g.left for g in self.contributions)
        top = min(g.top for g in self.contributions)
        right = max(g.left + self.masks[g.mask_index].pixel_width for g in self.contributions)
        bottom = max(g.top + self.masks[g.mask_index].pixel_height for g in self.contributions)
        return (left, top, right - left, bottom - top)

    @property
    def mask_pixels(self: Self) -> int:
        """Count decoded mask pixels once per mask in the run."""
        return sum(m.pixel_width * m.pixel_height for m in self.masks)

    @property
    def draw_pixels(self: Self) -> int:
        """Count mask pixels for every glyph contribution that draws them."""
        return sum(
            self.masks[g.mask_index].pixel_width * self.masks[g.mask_index].pixel_height
            for g in self.contributions
        )

    @property
    def capture_pixels(self: Self) -> int:
        """Return the area of the enclosing raster."""
        _, _, width, height = self.capture
        return width * height

    def _fields(self: Self) -> JsonObject:
        return {
            "version": 1,
            "profile": PROFILE,
            "geometry_sha256": self.geometry_sha256,
            "font_size": self.font_size,
            "pixel_em": self.pixel_em,
            "glyph_count": self.glyph_count,
            "active_slots": list(self.active_slots),
            "capture": list(self.capture),
            "masks": [asdict(asset) for asset in self.masks],
            "contributions": [asdict(glyph) for glyph in self.contributions],
        }

    @staticmethod
    def _hash(fields: JsonObject) -> str:
        # Encode the sole floating-point value as its big-endian binary64 bits.
        # The remaining sorted ASCII JSON is identical in Python and JavaScript.
        fields = {**fields, "font_size": struct.pack(">d", fields["font_size"]).hex()}
        return hashlib.sha256(
            json.dumps(fields, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()

    @property
    def run_sha256(self: Self) -> str:
        """Hash the canonical run descriptor."""
        return self._hash(self._fields())

    def to_dict(self: Self) -> JsonObject:
        """Encode the run and include its content digest."""
        fields = self._fields()
        return {**fields, "run_sha256": self._hash(fields)}

    @classmethod
    def from_dict(cls: type[Self], raw: object) -> Self:
        """Verify a serialized run, including its dimensions and digest."""
        from beatwright.model.scene import ImageAsset

        raw = _fields(raw, _FIELDS, "descriptor")
        _int(raw["version"], "version", 1, 1)
        if raw["profile"] != PROFILE:
            raise ValueError("Unsupported text run paint profile")
        _digest(raw["run_sha256"], "run_sha256")
        count = _int(raw["glyph_count"], "glyph_count", 1, MAX_GLYPHS)
        capture = _sequence(raw["capture"], "capture", 4, wire=True)
        if len(capture) != 4 or any(type(n) is not int for n in capture):
            raise ValueError("Text run capture requires four integers")
        slots = _sequence(raw["active_slots"], "active_slots", MAX_SLOTS, wire=True)
        masks = _sequence(raw["masks"], "masks", count, wire=True)
        glyphs = _sequence(raw["contributions"], "contributions", count, wire=True)
        result = cls(
            raw["geometry_sha256"],
            raw["font_size"],
            raw["pixel_em"],
            count,
            tuple(slots),
            tuple(ImageAsset(**_fields(m, _MASK_FIELDS, "mask")) for m in masks),
            tuple(
                GlyphContribution(**_fields(g, _GLYPH_FIELDS, "glyph contribution")) for g in glyphs
            ),
        )
        if result.capture != tuple(capture) or result.run_sha256 != raw["run_sha256"]:
            raise ValueError("Text run capture or hash differs from its descriptor")
        return result


def build_text_run(
    *,
    geometry_sha256: str,
    font_size: float,
    pixel_em: int,
    glyph_count: int,
    partitions: Sequence[PaintPartition],
    masks: Sequence[tuple[int, int, int, ImageAsset]],
) -> TextRun:
    """Bind canonical captured assets to shaped visual membership, including spaces."""
    _int(glyph_count, "glyph_count", 1, MAX_GLYPHS)
    membership: list[int] = []
    for part in _sequence(partitions, "partitions", glyph_count):
        if type(part) is not PaintPartition:
            raise ValueError("Text run requires PaintPartition membership")
        _int(part.first, "first partition index", len(membership), len(membership))
        _int(part.stop, "partition stop", part.first + 1, glyph_count)
        _int(part.slot, "authored slot", 0, MAX_SLOTS - 1)
        membership.extend([part.slot] * (part.stop - part.first))
    if len(membership) != glyph_count:
        raise ValueError("Text run partitions must cover the full visual inventory")
    assets: list[ImageAsset] = []
    indices: dict[str, int] = {}
    rows = []
    for row in _sequence(masks, "glyph masks", glyph_count):
        if type(row) not in (tuple, list) or len(row) != 4:
            raise ValueError("Text run glyph mask requires index, left, top and asset")
        index, left, top, asset = row
        _int(index, "glyph index", 0, glyph_count - 1)
        _mask(asset)
        mask_index = indices.get(asset.capture_sha256)
        if mask_index is None:
            mask_index = len(assets)
            indices[asset.capture_sha256] = mask_index
            assets.append(asset)
        elif assets[mask_index] != asset:
            raise ValueError("Text run mask digest has inconsistent dimensions")
        rows.append((index, mask_index, left, top, membership[index]))
    active = tuple(sorted({row[-1] for row in rows}))
    return TextRun(
        geometry_sha256,
        font_size,
        pixel_em,
        glyph_count,
        active,
        tuple(assets),
        tuple(GlyphContribution(i, m, x, y, active.index(slot)) for i, m, x, y, slot in rows),
    )


def admit_text_run_set(scenes: Sequence[Sequence[TextRun]]) -> JsonObject:
    """Admit prepared text instances and their shared mask table before publication.

    Work includes every glyph draw and one capture-sized assembly per instance.
    Peak scratch assumes one sequential assembly surface. Stage, parent passes,
    tint/readback surfaces, other image assets and PNG bytes need joint admission
    by the consumer with its output dimensions and actual surface lifetimes.
    """
    from beatwright.model.composition import MAX_PASS_WORK_PIXELS
    from beatwright.model.scene import MAX_DRAWABLES

    _sequence(scenes, "scene set", 4)
    if not scenes:
        raise ValueError("Text run admission requires at least one scene")

    reports = []
    unique: dict[str, ImageAsset] = {}
    unique_pixels = 0
    for index, runs in enumerate(scenes):
        _sequence(runs, f"scene {index} runs", MAX_DRAWABLES)
        if any(type(run) is not TextRun for run in runs):
            raise ValueError(f"Text run scene {index} requires prepared TextRun instances")
        contributions = sum(len(run.contributions) for run in runs)
        if contributions > 8192:
            raise ValueError(
                f"Text run scene {index} has {contributions} contributions, limit 8192"
            )
        draw = sum(run.draw_pixels for run in runs)
        surfaces = [run.capture_pixels for run in runs]
        assembly = sum(surfaces)
        if draw + assembly > MAX_PASS_WORK_PIXELS:
            raise ValueError(
                f"Text run scene {index} requires {draw + assembly} draw and assembly pixels, "
                f"limit {MAX_PASS_WORK_PIXELS}"
            )
        for run in runs:
            for mask in run.masks:
                previous = unique.get(mask.capture_sha256)
                if previous is None:
                    unique[mask.capture_sha256] = mask
                    unique_pixels += mask.pixel_width * mask.pixel_height
                    if unique_pixels > 16 * 1024 * 1024:
                        raise ValueError(
                            f"Text run scene set exceeds 16 Mi unique mask pixels ({unique_pixels})"
                        )
                elif previous != mask:
                    raise ValueError(
                        "Text run scene set repeats a mask digest with inconsistent dimensions"
                    )
        reports.append(
            {
                "runs": len(runs),
                "glyphs": sum(run.glyph_count for run in runs),
                "active_slots": sum(len(run.active_slots) for run in runs),
                "contributions": contributions,
                "draw_pixels": draw,
                "assembly_pixels": assembly,
                "work_pixels": draw + assembly,
                "peak_run_scratch_pixels": max(surfaces, default=0),
            }
        )
    totals = {
        key: sum(scene[key] for scene in reports)
        for key in reports[0]
        if key != "peak_run_scratch_pixels"
    }
    totals["peak_run_scratch_pixels"] = max(scene["peak_run_scratch_pixels"] for scene in reports)
    return {
        "scenes": reports,
        "unique_masks": len(unique),
        "unique_mask_pixels": unique_pixels,
        "totals": totals,
    }
