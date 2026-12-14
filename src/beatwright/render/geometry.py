"""Bounded vector paths with one deterministic raster adapter for textured targets."""

from __future__ import annotations

import hashlib
import importlib.metadata
import json
import math
import os
import tempfile
from collections.abc import Mapping, Sequence
from functools import lru_cache
from pathlib import Path
from typing import cast

import resvg_py

from beatwright.model import JsonObject
from beatwright.model.geometry import PathCommand as PathCommand
from beatwright.model.geometry import PathGeometry as PathGeometry
from beatwright.model.geometry import PathPoints as PathPoints
from beatwright.model.geometry import validate_path as validate_path


def path_topology(commands: Sequence[JsonObject]) -> tuple[object, ...]:
    """Return the command shape that must stay fixed while a path morphs."""

    def get(command: JsonObject, name: str) -> str | PathPoints:
        value = command[name] if isinstance(command, dict) else getattr(command, name)
        return cast("str | PathPoints", value)

    return tuple(
        (
            get(command, "op"),
            len(get(command, "points")),
            tuple(get(command, "points")[3:5]) if get(command, "op") == "A" else (),
        )
        for command in commands
    )


def interpolate_path(
    first: Sequence[JsonObject], second: Sequence[JsonObject], fraction: float
) -> list[JsonObject]:
    """Interpolate matching path commands while preserving discrete arc flags."""
    if path_topology(first) != path_topology(second):
        raise ValueError("Animated paths must keep the same command and arc-flag topology")
    return [
        {
            "op": left["op"],
            "points": [
                a if left["op"] == "A" and index in (3, 4) else a + (b - a) * fraction
                for index, (a, b) in enumerate(zip(left["points"], right["points"], strict=True))
            ],
        }
        for left, right in zip(first, second, strict=True)
    ]


def mask_topology(mask: JsonObject) -> tuple[object, ...]:
    """Return the discrete mask shape contract for animated mask keyframes."""
    return mask["kind"], path_topology(mask.get("path_commands", [])) if mask[
        "kind"
    ] == "path" else ()


def interpolate_mask(first: JsonObject, second: JsonObject, fraction: float) -> JsonObject:
    """Interpolate mask geometry while preserving its shape kind and path topology."""
    validate_mask(first)
    validate_mask(second)
    if mask_topology(first) != mask_topology(second):
        raise ValueError("Animated masks must keep the same shape and path topology")
    result = {
        "kind": first["kind"],
        **{
            name: first[name] + (second[name] - first[name]) * fraction
            for name in ("width", "height", "x", "y")
        },
    }
    if first["kind"] == "path":
        result["path_commands"] = interpolate_path(
            first["path_commands"], second["path_commands"], fraction
        )
    else:
        result["path_commands"] = []
    return result


def path_data(commands: Sequence[JsonObject]) -> str:
    """Format validated commands as SVG path data at capture precision."""
    return " ".join(
        command["op"] + " " + " ".join(format(point, ".9g") for point in command["points"])
        for command in commands
    )


def path_svg(element: JsonObject, color: str = "white") -> str:
    """Center the viewport. Every consumer clips paint to the authored dimensions."""
    width, height = element["width"], element["height"]
    fill = color if element.get("path_fill", True) else "none"
    stroke = element.get("stroke_color") or color
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" x="{-width / 2}" y="{-height / 2}" '
        f'width="{width}" height="{height}" viewBox="{-width / 2} {-height / 2} {width} {height}" overflow="hidden">'
        f'<path d="{path_data(element["path_commands"])}" fill="{fill}" stroke="{stroke}" '
        f'stroke-width="{element.get("stroke_width", 0)}" stroke-linecap="round" stroke-linejoin="round" fill-rule="evenodd"/>'
        "</svg>"
    )


def renderer_signature() -> JsonObject:
    """Return the installed SVG renderer version used in cache identities."""
    return {"resvg_py": importlib.metadata.version("resvg-py")}


def path_raster_dimensions(element: Mapping[str, object]) -> tuple[int, int]:
    """Return the nominal 2x dimensions before calling resvg."""
    width, height = element["width"], element["height"]
    return (
        min(4096, max(1, math.ceil(cast("float", width) * 2))),
        min(4096, max(1, math.ceil(cast("float", height) * 2))),
    )


@lru_cache(maxsize=128)
def _raster(source: str) -> tuple[bytes, int, int]:
    element = json.loads(source)
    width, height = path_raster_dimensions(element)
    data = resvg_py.svg_to_bytes(svg_string=path_svg(element), width=width, height=height)
    return data, width, height


def path_pixels(element: Mapping[str, object], *, cache: bool = True) -> tuple[bytes, int, int]:
    """Rasterize path geometry to PNG bytes with its pixel dimensions."""
    validate_path(element)
    source = {key: element[key] for key in ("width", "height", "path_commands")}
    source.update(
        stroke_width=element.get("stroke_width", 0), path_fill=element.get("path_fill", True)
    )
    raster = _raster if cache else _raster.__wrapped__
    return raster(json.dumps(source, sort_keys=True, separators=(",", ":")))


def path_mask(directory: Path, element: JsonObject) -> JsonObject:
    """Store the rasterized path as a content-addressed PNG."""
    return _store_png(directory, *path_pixels(element))


def _store_png(directory: Path, data: bytes, width: int, height: int) -> JsonObject:
    digest = hashlib.sha256(data).hexdigest()
    path = directory / ".cache" / "assets" / f"{digest}.png"
    path.parent.mkdir(parents=True, exist_ok=True)
    if (
        not path.is_file()
        or path.stat().st_size != len(data)
        or hashlib.sha256(path.read_bytes()).hexdigest() != digest
    ):
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temporary:
            temporary.write(data)
            staged = Path(temporary.name)
        try:
            os.replace(staged, path)
        finally:
            staged.unlink(missing_ok=True)
    return {
        "ref": f"sha256:{digest}",
        "hash": digest,
        "width": width,
        "height": height,
        "path": str(path),
    }


def validate_mask(mask: Mapping[str, object]) -> None:
    """Check the geometry and bounds of a supported mask."""
    if not isinstance(mask, dict) or mask.get("kind") not in {"rect", "ellipse", "path"}:
        raise ValueError("Mask kind must be rect, ellipse, or path")
    for name in ("width", "height"):
        value = mask.get(name)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("Mask width and height must be greater than zero and at most 4096")
        if not math.isfinite(value) or not 0 < value <= 4096:
            raise ValueError("Mask width and height must be greater than zero and at most 4096")
    for name in ("x", "y"):
        value = mask.get(name, 0)
        if type(value) not in {int, float} or not math.isfinite(value) or abs(value) > 8192:
            raise ValueError("Mask offsets must be finite numbers in -8192..8192")
    if mask["kind"] == "path":
        validate_path({**mask, "path_fill": True, "stroke_width": 0})


def mask_svg(mask: JsonObject) -> str:
    """A white vector silhouette centered in its own viewport and placed externally."""
    width, height = mask["width"], mask["height"]
    if mask["kind"] == "path":
        return path_svg({**mask, "path_fill": True, "stroke_width": 0})
    shape = (
        f'<rect x="{-width / 2}" y="{-height / 2}" width="{width}" height="{height}" fill="white"/>'
        if mask["kind"] == "rect"
        else f'<ellipse cx="0" cy="0" rx="{width / 2}" ry="{height / 2}" fill="white"/>'
    )
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" x="{-width / 2}" y="{-height / 2}" '
        f'width="{width}" height="{height}" viewBox="{-width / 2} {-height / 2} {width} {height}" overflow="hidden">'
        f"{shape}</svg>"
    )


def mask_definition(mask: JsonObject, identity: str, transform: JsonObject | None = None) -> str:
    """Emit an SVG mask positioned in user coordinates."""
    width, height = mask["width"], mask["height"]
    x, y = mask.get("x", 0), mask.get("y", 0)
    if transform is not None:
        placement = (
            f'transform="translate({transform["x"]} {transform["y"]}) '
            f'rotate({transform["rotation"]}) scale({transform["scale"]})"'
        )
        return (
            f'<mask id="{identity}" maskUnits="userSpaceOnUse" x="-16384" y="-16384" width="32768" height="32768">'
            f'<g {placement}><g transform="translate({x} {y})">{mask_svg(mask)}</g></g></mask>'
        )
    return (
        f'<mask id="{identity}" maskUnits="userSpaceOnUse" x="{x - width / 2}" y="{y - height / 2}" width="{width}" height="{height}">'
        f'<g transform="translate({x} {y})">{mask_svg(mask)}</g></mask>'
    )


@lru_cache(maxsize=128)
def _mask_raster(source: str) -> tuple[bytes, int, int]:
    mask = json.loads(source)
    width = min(4096, max(1, math.ceil(mask["width"] * 2)))
    height = min(4096, max(1, math.ceil(mask["height"] * 2)))
    return (
        resvg_py.svg_to_bytes(svg_string=mask_svg(mask), width=width, height=height),
        width,
        height,
    )


def mask_pixels(mask: Mapping[str, object], *, cache: bool = True) -> tuple[bytes, int, int]:
    """Render the mask silhouette as an alpha PNG."""
    validate_mask(mask)
    source = {key: mask[key] for key in ("kind", "width", "height")}
    if mask["kind"] == "path":
        source["path_commands"] = mask["path_commands"]
    raster = _mask_raster if cache else _mask_raster.__wrapped__
    return raster(json.dumps(source, sort_keys=True, separators=(",", ":")))


def mask_texture(directory: Path, mask: JsonObject) -> JsonObject:
    """Store the rasterized mask as a content-addressed texture."""
    return _store_png(directory, *mask_pixels(mask))
