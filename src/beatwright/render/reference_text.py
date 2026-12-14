"""Prepare reproducible masks for the experimental glyph-paint protocol.

Check the complete scene set against the resource limits before staging masks.
Reproduce them from the captured inputs before publishing.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Self

from PIL import features as pillow_features

from beatwright.model import JsonObject
from beatwright.model.text import TextRequest
from beatwright.model.text_runs import PROFILE as PAINT_PROFILE
from beatwright.model.text_runs import TextRun, admit_text_run_set, build_text_run
from beatwright.render.images import MAX_PNG_BYTES, _png, read_image
from beatwright.render.outlines import (
    MAX_SLOTS,
    MAX_SPANS,
    ReferenceCaptureCost,
    ReferenceRun,
    SourceSpan,
    paint_partitions,
    prepare_reference_run,
    raster_reference_glyphs,
)
from beatwright.render.scene import ImageAsset, _canonical, _sha, _strict_json
from beatwright.render.text_density import (
    StretchBound,
    TextRasterTarget,
    TextSampling,
    density_demand,
)

MAX_SOURCE_BYTES = 4 * 1024 * 1024
MAX_SET_SOURCE_BYTES = 16 * 1024 * 1024
MAX_SET_PNG_BYTES = 32 * 1024 * 1024


@dataclass(frozen=True, slots=True, kw_only=True)
class ReferenceTextRequest:
    """Wording, shaping options, and paint spans for one reference capture."""

    wording: TextRequest
    paint_profile: str
    pixel_em: int
    spans: tuple[SourceSpan, ...] = ()
    features: tuple[tuple[str, int], ...] = ()
    default_slot: int = 0
    sampling: TextSampling | None = None

    def __post_init__(self: Self) -> None:
        if type(self.wording) is not TextRequest or self.wording.sampling is not None:
            raise ValueError("Reference wording requires TextRequest without legacy sampling")
        if type(self.paint_profile) is not str or self.paint_profile != PAINT_PROFILE:
            raise ValueError("Reference text requires explicit reference_glyph_paint_v1 profile")
        if type(self.pixel_em) is not int or not 1 <= self.pixel_em <= 4096:
            raise ValueError("Reference pixel_em must be an integer in [1, 4096]")
        if self.sampling is not None:
            if type(self.sampling) is not TextSampling:
                raise TypeError("Reference sampling requires TextSampling")
            demand = density_demand(
                self.wording.font_size, self.sampling.stretch, self.sampling.target
            )
            if demand.saturated or demand.desired_em > demand.bucket_em:
                raise ValueError(
                    f"Reference density demand {demand.desired_em:g} exceeds {demand.bucket_em} em"
                )
            if self.pixel_em != demand.bucket_em:
                raise ValueError("Reference capture em differs from requested density bucket")
        if type(self.default_slot) is not int or not 0 <= self.default_slot < MAX_SLOTS:
            raise ValueError("Invalid reference default paint slot")
        if type(self.spans) not in (tuple, list) or len(self.spans) > MAX_SPANS:
            raise ValueError("Reference source spans exceed the bounded span profile")
        if any(type(span) is not SourceSpan for span in self.spans):
            raise ValueError("Reference source spans require SourceSpan records")
        if any(
            type(span.source_sha256) is not str
            or len(span.source_sha256) != 64
            or any(char not in "0123456789abcdef" for char in span.source_sha256)
            or any(type(value) is not int for value in (span.start, span.end, span.slot))
            for span in self.spans
        ):
            raise ValueError("Reference source spans require a source hash and integer bounds/slot")
        object.__setattr__(self, "spans", tuple(self.spans))
        if type(self.features) not in (tuple, list) or len(self.features) > 32:
            raise ValueError("Reference features require up to 32 OpenType pairs")
        if any(type(pair) not in (tuple, list) or len(pair) != 2 for pair in self.features):
            raise ValueError("Reference features require OpenType pairs")
        # Freeze structurally valid pairs here. The producer validates feature tags and values
        # during preparation.
        if any(type(tag) is not str or type(value) is not int for tag, value in self.features):
            raise ValueError("Reference feature pairs require a string tag and integer value")
        object.__setattr__(self, "features", tuple(tuple(pair) for pair in self.features))

    def to_dict(self: Self) -> JsonObject:
        """Encode the request with its source spans and raster density."""
        result = {
            "wording": self.wording.to_dict(),
            "paint_profile": self.paint_profile,
            "pixel_em": self.pixel_em,
            "spans": [asdict(span) for span in self.spans],
            "features": [list(pair) for pair in self.features],
            "default_slot": self.default_slot,
        }

        if self.sampling is not None:
            demand = density_demand(
                self.wording.font_size, self.sampling.stretch, self.sampling.target
            )
            result["sampling"] = {
                "target": self.sampling.target.to_dict(),
                "stretch": asdict(self.sampling.stretch),
                "requested_em": demand.desired_em,
                "achieved_em": self.pixel_em,
            }
        return result

    @classmethod
    def from_dict(cls: type[Self], value: object) -> Self:
        """Decode and validate a serialized reference text request."""
        if type(value) is not dict or set(value) - {"sampling"} != {
            "wording",
            "paint_profile",
            "pixel_em",
            "spans",
            "features",
            "default_slot",
        }:
            raise ValueError("Reference text request fields are invalid")
        wording = value["wording"]
        if type(wording) is not dict or set(wording) != {
            "text",
            "cue_text_id",
            "font",
            "font_size",
            "direction",
            "language",
            "fallback_fonts",
        }:
            raise ValueError("Reference wording fields are invalid")
        spans = value["spans"]
        if (
            type(spans) is not list
            or len(spans) > MAX_SPANS
            or any(
                type(span) is not dict or set(span) != {"source_sha256", "start", "end", "slot"}
                for span in spans
            )
        ):
            raise ValueError("Reference source span fields are invalid")
        sampling = None
        if "sampling" in value:
            record = value["sampling"]
            if (
                type(record) is not dict
                or set(record) != {"target", "stretch", "requested_em", "achieved_em"}
                or type(record["stretch"]) is not dict
                or set(record["stretch"]) != {"value", "saturated"}
            ):
                raise ValueError("Reference sampling fields are invalid")
            sampling = TextSampling(
                TextRasterTarget.from_dict(record["target"]), StretchBound(**record["stretch"])
            )
        result = cls(
            sampling=sampling,
            wording=TextRequest(**wording),
            paint_profile=value["paint_profile"],
            pixel_em=value["pixel_em"],
            spans=tuple(SourceSpan(**span) for span in spans),
            features=value["features"],
            default_slot=value["default_slot"],
        )
        if _canonical(result.to_dict()) != _canonical(value):
            raise ValueError("Reference text request requires canonical field values")
        return result


@dataclass(frozen=True, slots=True)
class CapturedTextMask:
    """A glyph mask's image descriptor and encoded PNG bytes."""

    asset: ImageAsset
    data: bytes


@dataclass(frozen=True, slots=True)
class ReferenceLayout:
    """Baseline-local logical bounds in canvas units, including the advance."""

    left: float
    top: float
    right: float
    bottom: float
    advance: float

    @property
    def width(self: Self) -> float:
        """Return the logical width, using one unit for an empty extent."""
        return (self.right - self.left) or 1.0

    @property
    def height(self: Self) -> float:
        """Return the logical height, using one unit for an empty extent."""
        return (self.bottom - self.top) or 1.0

    @classmethod
    def from_run(cls: type[Self], run: ReferenceRun, font_size: float) -> ReferenceLayout:
        """Scale a font-unit run into baseline-relative logical bounds."""
        scale = font_size / run.upem
        xmin, ymin, xmax, ymax = run.ink_bounds or (0, 0, 0, 0)
        return cls(
            min(0, run.advance, xmin) * scale,
            -max(0, ymax) * scale,
            max(0, run.advance, xmax) * scale,
            -min(0, ymin) * scale,
            run.advance * scale,
        )


@dataclass(frozen=True, slots=True)
class PreparedReferenceText:
    """A shaped run, verified masks, and the record needed to reproduce it."""

    run: TextRun
    source_json: str
    captured_masks: tuple[CapturedTextMask, ...]
    layout: ReferenceLayout
    request: ReferenceTextRequest
    source_sha256: str = field(init=False)

    def __post_init__(self: Self) -> None:
        object.__setattr__(self, "source_sha256", _sha(self.source_json.encode("utf-8")))


def prepare_reference_text(
    directory: Path,
    request: ReferenceTextRequest,
    words: Mapping[str, str],
    *,
    admit_plan: Callable[[ReferenceCaptureCost], None] | None = None,
) -> PreparedReferenceText:
    """Capture from held inputs without mutating the project or asset cache."""
    if type(request) is not ReferenceTextRequest:
        raise TypeError("Reference preparation requires ReferenceTextRequest")
    intent = request.wording
    text = intent.text
    if intent.cue_text_id is not None:
        if intent.cue_text_id not in words:
            raise ValueError(f"Unknown cue ID {intent.cue_text_id}")
        text = words[intent.cue_text_id]
        # Literal and cue-backed text share the same single-line wording policy.
        TextRequest(
            text,
            None,
            intent.font,
            intent.font_size,
            intent.direction,
            intent.language,
            intent.fallback_fonts,
        )
    if text is None:
        raise ValueError("Text requires exactly one of text or cue_text_id")
    source_sha256 = _sha(text.encode("utf-8"))
    if any(span.source_sha256 != source_sha256 for span in request.spans):
        raise ValueError("Reference span source hash differs from resolved wording")
    shaped = prepare_reference_run(
        directory,
        text,
        intent.font,
        direction=intent.direction,
        language=intent.language,
        fallback_fonts=intent.fallback_fonts,
        features=request.features,
    )
    partitions = paint_partitions(shaped, request.spans, default_slot=request.default_slot)
    # Store the full source/glyph inventory and outline assertions. Reproduction regenerates and
    # hashes each path, which can be several megabytes.
    geometry = asdict(shaped)
    capture_libraries = {
        name: version for name, version in shaped.libraries if name in {"resvg-py", "pillow"}
    }
    geometry["libraries"] = tuple(
        (name, version) for name, version in shaped.libraries if name not in capture_libraries
    )
    for outline in geometry["outlines"]:
        outline["path_sha256"] = _sha(outline.pop("path").encode("utf-8"))
    geometry_sha256 = _sha(_canonical(geometry).encode("utf-8"))
    raw_masks = raster_reference_glyphs(shaped, pixel_em=request.pixel_em, admit_plan=admit_plan)
    canonical_masks = {}
    captured = {}
    positioned = []
    size = 0
    for mask in raw_masks:
        raw_digest = _sha(mask.data)
        if raw_digest not in canonical_masks:
            data, width, height = _png(mask.data)
            if (width, height) != (mask.width, mask.height):
                raise ValueError("Reference mask dimensions differ from capture registration")
            digest = _sha(data)
            asset = ImageAsset(f"sha256:{digest}", digest, width, height)
            canonical_masks[raw_digest] = asset
            if digest not in captured:
                size += len(data)
                if size > MAX_PNG_BYTES:
                    raise ValueError("Canonical reference masks exceed 16 MiB byte budget")
                captured[digest] = CapturedTextMask(asset, data)
        asset = canonical_masks[raw_digest]
        positioned.append((mask.index, mask.left, mask.top, asset))
    run = build_text_run(
        geometry_sha256=geometry_sha256,
        font_size=intent.font_size,
        pixel_em=request.pixel_em,
        glyph_count=len(shaped.glyphs),
        partitions=partitions,
        masks=positioned,
    )
    source = {
        "version": 1,
        "profile": PAINT_PROFILE,
        "request": request.to_dict(),
        "capture_profile": {
            "profile": "metadata_free_rgba8_png_compress9_v1",
            "libraries": {**capture_libraries, "zlib": pillow_features.version("zlib")},
        },
        "geometry": geometry,
        "partitions": [asdict(part) for part in partitions],
        "run": run.to_dict(),
    }
    source_json = _canonical(source)
    if len(source_json.encode("utf-8")) > MAX_SOURCE_BYTES:
        raise ValueError("Reference source record exceeds 4 MiB")
    return PreparedReferenceText(
        run,
        source_json,
        tuple(captured.values()),
        ReferenceLayout.from_run(shaped, intent.font_size),
        request,
    )


def reproduce_reference_text(
    directory: Path,
    source_json: str,
    words: Mapping[str, str],
    *,
    admit_plan: Callable[[ReferenceCaptureCost], None] | None = None,
) -> PreparedReferenceText:
    """Verify held wording, layout, membership and captured bytes without repair."""
    if (
        type(source_json) is not str
        or len(source_json) > MAX_SOURCE_BYTES
        or len(source_json.encode("utf-8")) > MAX_SOURCE_BYTES
    ):
        raise ValueError("Reference source record requires at most 4 MiB JSON")
    source = _strict_json(source_json)
    if (
        type(source) is not dict
        or set(source)
        != {"version", "profile", "request", "capture_profile", "geometry", "partitions", "run"}
        or type(source["version"]) is not int
        or source["version"] != 1
    ):
        raise ValueError("Reference source record fields are invalid")
    if source["profile"] != PAINT_PROFILE:
        raise ValueError("Reference source paint profile is invalid")
    request = ReferenceTextRequest.from_dict(source["request"])
    # Validate the untrusted runtime descriptor before expensive reproduction.
    run = TextRun.from_dict(source["run"])
    if request.pixel_em != run.pixel_em or request.wording.font_size != run.font_size:
        raise ValueError("Reference source request differs from run sampling or size")
    if _sha(_canonical(source["geometry"]).encode("utf-8")) != run.geometry_sha256:
        raise ValueError("Reference source geometry differs from run identity")
    expected = prepare_reference_text(directory, request, words, admit_plan=admit_plan)
    if expected.source_json != _canonical(source):
        raise ValueError("Reference source differs from held wording, font, membership or capture")
    for mask in expected.captured_masks:
        if read_image(directory, asdict(mask.asset)) != mask.data:
            raise ValueError("Reference captured mask differs from reproduced bytes")
    return expected


def admit_reference_text_set(scenes: Sequence[Sequence[PreparedReferenceText]]) -> JsonObject:
    """Measure captured text. Callers must also admit other assets and surfaces.

    Prepare or independently reproduce the inputs first. This step checks content hashes and
    mask inventories. A hash alone cannot prove that a mask is canonical for the claimed wording
    and font.
    """
    if type(scenes) not in (tuple, list) or not 1 <= len(scenes) <= 4:
        raise ValueError("Reference text admission requires one to four scenes")
    runs = []
    for scene in scenes:
        if type(scene) not in (tuple, list) or len(scene) > 64:
            raise ValueError("Reference text scene supports at most 64 outer text slots")
        if any(
            type(prepared) is not PreparedReferenceText or type(prepared.run) is not TextRun
            for prepared in scene
        ):
            raise ValueError("Reference text admission requires prepared text records")
        runs.append(tuple(prepared.run for prepared in scene))
    report = admit_text_run_set(runs)
    assets: dict[str, ImageAsset] = {}
    sources = set()
    verified_sources = set()
    verified_bytes = {}
    source_bytes = png_bytes = 0
    for scene in scenes:
        for prepared in scene:
            if (
                type(prepared.source_json) is not str
                or len(prepared.source_json) > MAX_SOURCE_BYTES
            ):
                raise ValueError("Reference source record exceeds 4 MiB")
            # Scenes hold all objects throughout admission. Reuse encoding and hashing results
            # for the same immutable object. Verify distinct objects even when their claimed
            # digests match.
            if id(prepared.source_json) not in verified_sources:
                source = prepared.source_json.encode("utf-8")
                if len(source) > MAX_SOURCE_BYTES:
                    raise ValueError("Reference source record exceeds 4 MiB")
                source_hash = _sha(source)
                verified_sources.add(id(prepared.source_json))
                if source_hash not in sources:
                    sources.add(source_hash)
                    source_bytes += len(source)
                    if source_bytes > MAX_SET_SOURCE_BYTES:
                        raise ValueError("Reference scene-set source records exceed 16 MiB")
            if type(prepared.captured_masks) is not tuple or len(prepared.captured_masks) != len(
                prepared.run.masks
            ):
                raise ValueError("Reference captured mask inventory differs from the run")
            for asset, mask in zip(prepared.run.masks, prepared.captured_masks, strict=True):
                if (
                    type(mask) is not CapturedTextMask
                    or type(mask.asset) is not ImageAsset
                    or mask.asset != asset
                    or type(mask.data) is not bytes
                    or len(mask.data) > MAX_PNG_BYTES
                ):
                    raise ValueError("Reference captured mask bytes differ from the run")
                byte_id = id(mask.data)
                if byte_id not in verified_bytes:
                    verified_bytes[byte_id] = _sha(mask.data)
                if verified_bytes[byte_id] != asset.capture_sha256:
                    raise ValueError("Reference captured mask bytes differ from the run")
                previous = assets.get(asset.capture_sha256)
                if previous is not None and previous != asset:
                    raise ValueError("Reference mask digest has inconsistent dimensions")
                if previous is None:
                    assets[asset.capture_sha256] = asset
                    png_bytes += len(mask.data)
                    if png_bytes > MAX_SET_PNG_BYTES:
                        raise ValueError("Reference scene-set captured PNGs exceed 32 MiB")
    return {**report, "unique_png_bytes": png_bytes, "unique_source_bytes": source_bytes}
