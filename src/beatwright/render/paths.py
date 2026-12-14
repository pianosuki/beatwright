"""Captured monochrome paths for the shared draw scene."""

from __future__ import annotations

import hashlib
import io
import re
from collections.abc import Iterable, Sequence
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING, cast

from PIL import Image

from beatwright.model import JsonObject
from beatwright.model.geometry import PROFILE as PROFILE
from beatwright.model.geometry import REGISTRATION as REGISTRATION
from beatwright.model.geometry import normalize_path as normalize_path
from beatwright.render.geometry import (
    PathGeometry,
    _store_png,
    path_pixels,
    path_raster_dimensions,
    renderer_signature,
)
from beatwright.render.images import MAX_PNG_BYTES, MAX_PNG_PIXELS, read_image

if TYPE_CHECKING:
    from beatwright.render.reference_sources import ReferencePreparationBudget

_SOURCE_GEOMETRY = ("width", "height", "path_commands", "path_fill", "stroke_width")


def path_capture_pixels(element: PathGeometry) -> int:
    """Count the path's nominal raster pixels and enforce the image limit."""
    width, height = path_raster_dimensions(element)
    pixels = width * height
    if pixels > MAX_PNG_PIXELS:
        raise ValueError("Prepared Path exceeds the shared-engine 4 Mi-pixel image limit")
    return pixels


def prepare_path(directory: Path, element: PathGeometry, *, publish: bool = True) -> str:
    """Capture coverage from normalized geometry and optionally publish the PNG."""
    from beatwright.render.scene import ImageAsset, _canonical

    path_capture_pixels(element)
    png, width, height = path_pixels(element, cache=False)
    with io.BytesIO(png) as buffer, Image.open(buffer) as image:
        if image.mode != "RGBA" or image.size != (width, height):
            raise ValueError("Path producer returned unexpected raster geometry")
        alpha = image.getchannel("A")
    image.close()
    del png
    # Keep the same coverage when the ordinary image fallback applies encoded ink.
    try:
        coverage_sha256 = hashlib.sha256(alpha.tobytes()).hexdigest()
        white = Image.new("RGBA", (width, height), "white")
        try:
            white.putalpha(alpha)
            with io.BytesIO() as output:
                white.save(output, format="PNG", optimize=False, compress_level=9)
                data = output.getvalue()
        finally:
            white.close()
    finally:
        alpha.close()
    if len(data) > MAX_PNG_BYTES:
        raise ValueError("Path captured PNG exceeds the shared-engine 16 MiB limit")
    digest = hashlib.sha256(data).hexdigest()
    asset = ImageAsset(f"sha256:{digest}", digest, width, height)
    if publish:
        _store_png(directory, data, width, height)
    elif read_image(directory, asdict(asset)) != data:
        raise ValueError("Path captured PNG differs from reproduced resvg coverage")
    return _canonical(
        {
            **element,
            "profile": PROFILE,
            "registration": REGISTRATION,
            "renderer": renderer_signature(),
            "asset": asdict(asset),
            "coverage_sha256": coverage_sha256,
        }
    )


def validate_path_sources(
    sidecar: object, drawables: Sequence[JsonObject], text_sources: dict[str, object] | None = None
) -> list[JsonObject]:
    """Match path producer records to the drawable rows they describe."""
    from beatwright.render.scene import _canonical

    if (
        type(sidecar) is not dict
        or set(sidecar) != {"version", "records"}
        or type(sidecar["version"]) is not int
        or sidecar["version"] != 1
    ):
        raise ValueError("Path source sidecar requires version 1 and records")
    records = sidecar["records"]
    if type(records) is not list or not 1 <= len(records) <= 64:
        raise ValueError("Path source sidecar requires 1..64 records")
    rows = {row["id"]: row for row in drawables}
    text_records = (text_sources or {}).get("records") or ()
    seen = {record["drawable_id"] for record in cast("Sequence[JsonObject]", text_records)}
    fields = set(_SOURCE_GEOMETRY) | {
        "drawable_id",
        "profile",
        "registration",
        "renderer",
        "asset",
        "coverage_sha256",
    }
    for record in records:
        if type(record) is not dict or set(record) != fields:
            raise ValueError("Path source record fields are invalid")
        draw_id = record["drawable_id"]
        if type(draw_id) is not str or draw_id in seen or draw_id not in rows:
            raise ValueError("Path source record requires a unique image drawable")
        seen.add(draw_id)
        row = rows[draw_id]
        if (
            row["kind"] != "image"
            or _canonical(record["asset"]) != _canonical(row["asset"])
            or any(record[key] != row[key] for key in ("width", "height"))
        ):
            raise ValueError("Path source record differs from drawable image geometry")
        geometry = path_geometry(record)
        normalized = normalize_path(
            record["width"], record["height"], record["path_commands"], record["stroke_width"]
        )
        if _canonical(geometry) != _canonical(normalized):
            raise ValueError("Path source geometry is not canonical or uses more than one ink")
        path_capture_pixels(normalized)
        asset = record["asset"]
        if (asset["pixel_width"], asset["pixel_height"]) != path_raster_dimensions(
            normalized
        ) or asset["source_ref"] != f"sha256:{asset['capture_sha256']}":
            raise ValueError("Path source PNG differs from the nominal centered raster")
        if (
            record["profile"] != PROFILE
            or record["registration"] != REGISTRATION
            or record["renderer"] != renderer_signature()
            or type(record["coverage_sha256"]) is not str
            or re.fullmatch(r"[0-9a-f]{64}", record["coverage_sha256"]) is None
        ):
            raise ValueError("Path source producer identity is invalid")
    return records


def path_geometry(record: JsonObject) -> PathGeometry:
    """Extract the geometry fields used to reproduce a path capture."""
    return cast("PathGeometry", {key: record[key] for key in _SOURCE_GEOMETRY})


def reproduce_path_sources(directory: Path, scene: JsonObject, cache: dict[str, str]) -> None:
    """Reproduce prepared path geometry and compare it with the captured assets."""
    from beatwright.render.scene import _canonical

    for record in validate_path_sources(
        scene["path_sources"], scene["drawables"], scene.get("text_sources")
    ):
        element = path_geometry(record)
        key = _canonical(element)
        if key not in cache:
            cache[key] = prepare_path(directory, element, publish=False)
        actual = {key: value for key, value in record.items() if key != "drawable_id"}
        if cache[key] != _canonical(actual):
            raise ValueError("Path source differs from reproduced geometry, producer or coverage")


def admit_path_geometries(
    geometries: Iterable[PathGeometry], budget: ReferencePreparationBudget
) -> None:
    """Charge distinct path geometries against the build's capture budget."""
    from beatwright.render.scene import _canonical

    unique = set()
    for index, element in enumerate(geometries, 1):
        if index > 256:
            raise ValueError("Path preparation set exceeds 256 authored captures")
        key = _canonical(element)
        if key not in unique:
            unique.add(key)
            # Count the full raster area for rasterization, decode, Alpha8
            # extraction, and fallback PNG assembly.
            budget.admit_path_capture(key, 4 * path_capture_pixels(element))
