"""Record how the compiler shaped text into images.

Publication reproduces the sidecar records from captured fonts and canonical cue wording.
The renderer draws the captured images, whose identities are independent of the sidecar.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING

from beatwright.model import JsonObject
from beatwright.render.images import MAX_PNG_BYTES, MAX_PNG_PIXELS, _png, read_image
from beatwright.render.svg_bounds import BBox
from beatwright.render.typography import (
    MAX_GLYPH_SIZE,
    _font_bytes,
    renderer_signature,
    select_text_font,
    text_baseline_geometry,
    text_raster,
    text_raster_em,
)

if TYPE_CHECKING:
    from beatwright.model.text import PreparedText, TextRequest
    from beatwright.render.scene import ImageAsset
    from beatwright.render.text_density import TextRasterTarget, TextSampling
    from beatwright.render.typography import TextRaster

type _GlyphKey = tuple[str | None, str, str, str | None, int, float]
type _GlyphCapture = tuple[ImageAsset, JsonObject, BBox | None, float | None]
type _GlyphCache = dict[_GlyphKey, _GlyphCapture]


def _canonical(value: object) -> str:
    return json.dumps(
        value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")
    )


def _baseline_geometry(
    bounds: Mapping[str, float], font_size: float, *, legacy: bool = False
) -> tuple[float, float, tuple[float, float]]:
    def units(value: float) -> float:
        return value * (font_size / 256) if legacy else (value / 256) * font_size

    return (
        units(bounds["width"]),
        units(bounds["height"]),
        (units(bounds["left"] + bounds["width"] / 2), units(bounds["top"] + bounds["height"] / 2)),
    )


def prepare_text(
    directory: Path,
    request: TextRequest,
    words: dict[str, str],
    *,
    publish: bool = True,
    glyph_cache: _GlyphCache | None = None,
    admit_capture: Callable[[int], None] | None = None,
) -> PreparedText:
    """Prepare one run. Callers cache immutable requests within the build."""
    from beatwright.model.text import PreparedText, TextRequest
    from beatwright.render.scene import ImageAsset

    if type(request) is not TextRequest:
        raise TypeError("Text preparation requires TextRequest")
    wording = request.text
    if request.cue_text_id is not None:
        if request.cue_text_id not in words:
            raise ValueError(f"Unknown cue ID {request.cue_text_id}")
        wording = words[request.cue_text_id]
    if (
        type(wording) is not str
        or not wording.strip()
        or len(wording) > 2048
        or any(c in wording for c in "\r\n\u2028\u2029")
    ):
        raise ValueError("Text requires nonempty single-line wording up to 2048 characters")
    selection = select_text_font(
        directory,
        wording,
        request.font,
        direction=request.direction,
        language=request.language,
        fallback_fonts=request.fallback_fonts,
    )
    if not selection["supported"]:
        gaps = []
        for report in selection["fonts"]:
            missing = report["missing"]
            if missing:
                font = report["font_ref"] or "built-in font"
                codes = ", ".join(missing[:8])
                if len(missing) > 8:
                    codes += f" and {len(missing) - 8} more"
                gaps.append(f"{font}: {codes}")
        raise ValueError(
            "No chosen font covers this complete text"
            + (f" (missing glyphs: {'; '.join(gaps)})" if gaps else "")
            + ". Import a suitable font or add a fallback"
        )
    selected = selection["font_ref"]
    bounds = text_baseline_geometry(
        directory,
        wording,
        request.font,
        outline=request.outline,
        direction=request.direction,
        language=request.language,
        fallback_fonts=request.fallback_fonts,
    )
    width, height, center = _baseline_geometry(
        bounds, request.font_size, legacy=request.sampling is None
    )
    if not all(math.isfinite(v) for v in (width, height, *center)) or min(width, height) <= 0:
        raise ValueError("Text logical baseline geometry is outside the finite positive range")
    requested_height = math.ceil(min(4096, max(1, height)))
    density: JsonObject | None = None
    raster: TextRaster | None
    if request.raster_em is not None:
        raster = text_raster_em(
            directory,
            wording,
            request.font,
            min(MAX_GLYPH_SIZE, request.raster_em),
            outline=request.outline,
            direction=request.direction,
            language=request.language,
            fallback_fonts=request.fallback_fonts,
            cache=False,
        )
        fit = None
        glyph_key = None
    elif request.sampling is None:
        raster = text_raster(
            directory,
            wording,
            request.font,
            request.outline,
            pixel_height=requested_height,
            cache=False,
            admit_pixels=None
            if admit_capture is None
            else lambda pixels: admit_capture(3 * pixels),
            direction=request.direction,
            language=request.language,
            fallback_fonts=request.fallback_fonts,
        )
        fit = None
        glyph_key = None
    else:
        from beatwright.render.text_density import density_demand, fit_raster
        from beatwright.render.typography import registered_text_dimensions, text_raster_registered

        sampling = request.sampling
        demand = density_demand(request.font_size, sampling.stretch, sampling.target)
        fit = fit_raster(
            demand,
            lambda em: registered_text_dimensions(
                directory,
                wording,
                selected,
                outline=request.outline,
                raster_em=em,
                direction=request.direction,
                language=request.language,
            ),
        )
        glyph_key = (
            selected,
            wording,
            request.direction,
            request.language,
            fit.raster_em,
            request.outline,
        )
        cached = glyph_cache.get(glyph_key) if glyph_cache is not None else None
        if cached is None and admit_capture is not None:
            admit_capture(3 * fit.width * fit.height)
        raster = (
            None
            if cached
            else text_raster_registered(
                directory,
                wording,
                selected,
                request.outline,
                raster_em=fit.raster_em,
                direction=request.direction,
                language=request.language,
            )
        )
        density = {
            "target": sampling.target.to_dict(),
            "stretch": asdict(sampling.stretch),
            "demand": asdict(demand),
            "fit": asdict(fit),
            "registration": "baseline_union_v1",
        }
    if raster is not None:
        if raster.width * raster.height > MAX_PNG_PIXELS:
            raise ValueError(
                "Text exceeds the shared-engine 4 Mi-pixel image limit. To fit the limit, split the phrase"
            )
        # The text producer emits metadata-free RGBA8 PNGs. Imported PNGs are
        # canonicalized separately. Publication regenerates and captures the masks.
        data = _png(raster.data)[0] if density is None else raster.data
        if len(data) > MAX_PNG_BYTES:
            raise ValueError("Text captured PNG exceeds the shared-engine 16 MiB limit")
        digest = hashlib.sha256(data).hexdigest()
        asset = ImageAsset(f"sha256:{digest}", digest, raster.width, raster.height)
        raster_info = {
            "raster_em": raster.raster_em,
            "pixel_width": raster.width,
            "pixel_height": raster.height,
        }
        capture_bounds: BBox | None = raster.capture_bounds if density is not None else None
        sampled_advance: float | None = raster.sampled_advance if density is not None else None
        if publish:
            path = directory / ".cache" / "assets" / f"{digest}.png"
            path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temporary:
                temporary.write(data)
                staged = Path(temporary.name)
            try:
                os.replace(staged, path)
            finally:
                staged.unlink(missing_ok=True)
        elif read_image(directory, asdict(asset)) != data:
            raise ValueError("Text captured PNG differs from reproduced shaping")
        if glyph_key is not None and glyph_cache is not None:
            # Keep descriptors and release generated PNG buffers.
            if len(glyph_cache) >= 64:
                del glyph_cache[next(iter(glyph_cache))]
            glyph_cache[glyph_key] = (asset, raster_info, capture_bounds, sampled_advance)
    else:
        if cached is None:
            raise ValueError("Text preparation requires a raster or a cached capture")
        asset, raster_info, capture_bounds, sampled_advance = cached
    if density is not None:
        assert capture_bounds is not None and sampled_advance is not None
        capture = dict(zip(("left", "top", "width", "height"), capture_bounds, strict=True))
        width, height, center = _baseline_geometry(capture, request.font_size)
        if not all(math.isfinite(v) for v in (width, height, *center)) or min(width, height) <= 0:
            raise ValueError("Text captured baseline geometry is outside the finite positive range")
        density["sampled_advance"] = sampled_advance
        density["logical_advance_drift"] = (
            (sampled_advance * 256 / raster_info["raster_em"] - bounds["advance"])
            / 256
            * request.font_size
        )
    source = {
        "version": 1 if density is None else 2,
        "request": request.to_dict(),
        "wording": wording,
        "selected_font": selected,
        "font_sha256": hashlib.sha256(_font_bytes(str(directory.resolve()), selected)).hexdigest(),
        "renderer": renderer_signature(),
        "reference_bounds": bounds,
        "raster": {
            **raster_info,
            "requested_height": requested_height,
        },
        "asset": asdict(asset),
        "width": width,
        "height": height,
        "center": center,
    }
    if density is not None:
        source["density"] = density
        source["capture_bounds"] = capture
    return PreparedText(asset, width, height, center, _canonical(source))


def validate_prepared_text(request: TextRequest, prepared: PreparedText) -> JsonObject:
    """Bind a custom resolver's immutable result to the requested authored run."""
    from beatwright.model.text import PreparedText
    from beatwright.render.scene import ImageAsset, _strict_json

    if type(prepared) is not PreparedText or type(prepared.asset) is not ImageAsset:
        raise ValueError("Text resolver requires PreparedText with ImageAsset")
    source = _strict_json(prepared.source_json)
    if type(source) is not dict or _canonical(source.get("request")) != _canonical(
        request.to_dict()
    ):
        raise ValueError("Text resolver source differs from authored request")
    if _sampling_from_source(source) != request.sampling:
        raise ValueError("Text resolver sampling differs from preparation request")
    expected = {
        "asset": asdict(prepared.asset),
        "width": prepared.width,
        "height": prepared.height,
        "center": prepared.center,
    }
    if any(_canonical(source.get(key)) != _canonical(value) for key, value in expected.items()):
        raise ValueError("Text resolver source differs from prepared geometry or image")
    return source


def validate_text_sources(sidecar: object, drawables: Sequence[JsonObject]) -> list[JsonObject]:
    """Check bounded source assertions without trusting font or wording claims."""
    from beatwright.model.text import TextRequest

    if (
        type(sidecar) is not dict
        or set(sidecar) != {"version", "records"}
        or type(sidecar["version"]) is not int
        or sidecar["version"] != 1
    ):
        raise ValueError("Text source sidecar requires version 1 and records")
    records = sidecar["records"]
    if (
        type(records) is not list
        or not 1 <= len(records) <= 64
        or len(_canonical(sidecar).encode("utf-8")) > 1024 * 1024
    ):
        raise ValueError("Text source sidecar exceeds its bounded record profile")
    rows = {row["id"]: row for row in drawables}
    seen = set()
    fields = {
        "version",
        "request",
        "wording",
        "selected_font",
        "font_sha256",
        "renderer",
        "reference_bounds",
        "raster",
        "asset",
        "width",
        "height",
        "center",
        "drawable_id",
    }
    for record in records:
        if (
            type(record) is not dict
            or type(record.get("version")) is not int
            or record["version"] not in (1, 2)
            or set(record)
            != fields | ({"density", "capture_bounds"} if record["version"] == 2 else set())
        ):
            raise ValueError("Text source record fields are invalid")
        draw_id = record["drawable_id"]
        if type(draw_id) is not str or draw_id in seen or draw_id not in rows:
            raise ValueError("Text source record requires a unique image drawable")
        seen.add(draw_id)
        row = rows[draw_id]
        if row["kind"] != "image" or any(record[key] != row[key] for key in ("asset",)):
            raise ValueError("Text source record differs from drawable image geometry")
        native = (
            row["width"] == record["asset"]["pixel_width"] * 9 / 8
            and row["height"] == record["asset"]["pixel_height"] * 9 / 8
        )
        if not native and any(record[key] != row[key] for key in ("width", "height")):
            raise ValueError("Text source record differs from drawable image geometry")
        request = record["request"]
        required = {
            "text",
            "cue_text_id",
            "font",
            "font_size",
            "direction",
            "language",
            "fallback_fonts",
        }
        if type(request) is not dict or not required <= set(request) <= required | {
            "outline",
            "raster_em",
        }:
            raise ValueError("Text source request fields are invalid")
        normalized = TextRequest(**request, sampling=_sampling_from_source(record))
        if (
            type(record["wording"]) is not str
            or not record["wording"].strip()
            or len(record["wording"]) > 2048
            or any(c in record["wording"] for c in "\r\n\u2028\u2029")
        ):
            raise ValueError("Text source wording is invalid")
        if normalized.text is not None and normalized.text != record["wording"]:
            raise ValueError("Text source wording differs from requested literal")
        for key in ("font_sha256",):
            value = record[key]
            if (
                type(value) is not str
                or len(value) != 64
                or any(c not in "0123456789abcdef" for c in value)
            ):
                raise ValueError("Text source font digest is invalid")
        if (
            record["selected_font"] is not None
            and record["selected_font"] != f"sha256:{record['font_sha256']}"
        ):
            raise ValueError("Text source selected font disagrees with digest")
        if record["selected_font"] not in (normalized.font, *normalized.fallback_fonts):
            raise ValueError("Text source selected font is not a requested candidate")
        bounds = record["reference_bounds"]
        if (
            type(bounds) is not dict
            or set(bounds) != {"left", "top", "width", "height", "advance"}
            or any(type(v) not in (int, float) or not math.isfinite(v) for v in bounds.values())
            or bounds["width"] <= 0
            or bounds["height"] <= 0
        ):
            raise ValueError("Text source reference bounds are invalid")
        center = record["center"]
        if (
            type(center) is not list
            or len(center) != 2
            or any(type(v) not in (int, float) or not math.isfinite(v) for v in center)
        ):
            raise ValueError("Text source center is invalid")
        geometry = bounds
        if normalized.sampling is not None:
            geometry = record["capture_bounds"]
            if (
                type(geometry) is not dict
                or set(geometry) != {"left", "top", "width", "height"}
                or any(
                    type(v) not in (int, float) or not math.isfinite(v) for v in geometry.values()
                )
                or geometry["width"] <= 0
                or geometry["height"] <= 0
                or geometry["left"] > bounds["left"]
                or geometry["top"] > bounds["top"]
                or geometry["left"] + geometry["width"] < bounds["left"] + bounds["width"]
                or geometry["top"] + geometry["height"] < bounds["top"] + bounds["height"]
            ):
                raise ValueError("Text capture bounds must contain reference baseline bounds")
        width, height, expected_center = _baseline_geometry(
            geometry, normalized.font_size, legacy=normalized.sampling is None
        )
        expected = (width, height, *expected_center)
        actual = (record["width"], record["height"], *center)
        if (
            any(type(v) not in (int, float) or not math.isfinite(v) for v in actual)
            or actual != expected
        ):
            raise ValueError("Text source baseline geometry differs from reference bounds")
        raster = record["raster"]
        if (
            type(raster) is not dict
            or set(raster) != {"raster_em", "pixel_width", "pixel_height", "requested_height"}
            or any(type(v) is not int or v < 1 for v in raster.values())
            or raster["raster_em"] > 2048
            or raster["requested_height"] > 4096
            or raster["pixel_width"] != row["asset"]["pixel_width"]
            or raster["pixel_height"] != row["asset"]["pixel_height"]
        ):
            raise ValueError("Text source raster metadata is invalid")
        if normalized.sampling is not None:
            _validate_density(record, normalized)
        if type(record["renderer"]) is not dict:
            raise ValueError("Text source renderer metadata is invalid")
    return records


def reproduce_text_sources(
    directory: Path,
    sidecar: object,
    drawables: Sequence[JsonObject],
    words: dict[str, str],
    *,
    cache: dict[TextRequest, PreparedText] | None = None,
    target: TextRasterTarget | None = None,
    glyph_cache: _GlyphCache | None = None,
    admit_capture: Callable[[int], None] | None = None,
) -> dict[TextRequest, PreparedText]:
    """Reproduce source assertions from a held build before accepting publication."""
    from beatwright.model.text import TextRequest

    cache = {} if cache is None else cache
    glyph_cache = {} if glyph_cache is None else glyph_cache
    for record in validate_text_sources(sidecar, drawables):
        sampling = _sampling_from_source(record)
        if target is not None and sampling is not None and sampling.target != target:
            raise ValueError("Text source raster target differs from held compilation target")
        request = TextRequest(**record["request"], sampling=sampling)
        if request not in cache:
            cache[request] = prepare_text(
                directory,
                request,
                words,
                publish=False,
                glyph_cache=glyph_cache,
                admit_capture=admit_capture,
            )
        expected = json.loads(cache[request].source_json)
        actual = {key: value for key, value in record.items() if key != "drawable_id"}
        if _canonical(expected) != _canonical(actual):
            raise ValueError("Text source differs from captured font, wording or preparation")
    return cache


def _sampling_from_source(source: JsonObject) -> TextSampling | None:
    from beatwright.render.text_density import StretchBound, TextRasterTarget, TextSampling

    if source.get("version") == 1:
        return None
    density = source.get("density")
    if type(density) is not dict or set(density) != {
        "target",
        "stretch",
        "demand",
        "fit",
        "registration",
        "sampled_advance",
        "logical_advance_drift",
    }:
        raise ValueError("Text density metadata fields are invalid")
    if density["registration"] != "baseline_union_v1":
        raise ValueError("Unknown text raster registration")
    stretch = density["stretch"]
    if type(stretch) is not dict or set(stretch) != {"value", "saturated"}:
        raise ValueError("Text stretch metadata fields are invalid")
    return TextSampling(TextRasterTarget.from_dict(density["target"]), StretchBound(**stretch))


def _validate_density(record: JsonObject, request: TextRequest) -> None:
    from beatwright.render.text_density import density_demand
    from beatwright.render.typography import MAX_MASK_HEIGHT, MAX_MASK_WIDTH

    density = record["density"]
    sampling = request.sampling
    if sampling is None:
        raise ValueError("Text density validation requires a sampling target")
    demand = density_demand(request.font_size, sampling.stretch, sampling.target)
    if _canonical(density["demand"]) != _canonical(asdict(demand)):
        raise ValueError("Text density demand differs from source inputs")
    if any(
        type(density[k]) not in (int, float) or not math.isfinite(density[k])
        for k in ("sampled_advance", "logical_advance_drift")
    ):
        raise ValueError("Text sampled advance and drift must be finite")
    fit = density["fit"]
    if type(fit) is not dict or set(fit) != {"raster_em", "width", "height", "reasons"}:
        raise ValueError("Text raster fit metadata fields are invalid")
    em = fit["raster_em"]
    if (
        type(em) is not int
        or em < 1
        or em > demand.bucket_em
        or em & (em - 1)
        or em != record["raster"]["raster_em"]
    ):
        raise ValueError("Text fitted raster em differs from density bucket")
    if (
        any(
            type(fit[k]) is not int or fit[k] < record["raster"][f"pixel_{k}"]
            for k in ("width", "height")
        )
        or fit["width"] > MAX_MASK_WIDTH
        or fit["height"] > MAX_MASK_HEIGHT
        or fit["width"] * fit["height"] > MAX_PNG_PIXELS
    ):
        raise ValueError("Text fitted raster dimensions exceed admission")
    reasons = (["max_em"] if demand.desired_em > 2048 else []) + (
        ["allocation"] if em < demand.bucket_em else []
    )
    if fit["reasons"] != reasons:
        raise ValueError("Text density reduction reasons differ from fitted demand")
    capture = record["capture_bounds"]
    raster = record["raster"]
    if any(capture[k] * em / 256 != raster[f"pixel_{k}"] for k in ("width", "height")) or any(
        not (capture[k] * em / 256).is_integer() for k in ("left", "top")
    ):
        raise ValueError("Text capture bounds differ from the baseline sampling grid")
    drift = (
        (density["sampled_advance"] * 256 / em - record["reference_bounds"]["advance"])
        / 256
        * request.font_size
    )
    if density["logical_advance_drift"] != drift:
        raise ValueError("Text logical advance drift differs from sampled advance")
