"""Fit logical scenes into the adapter's widescreen reference without changing source."""

from __future__ import annotations

from beatwright.model import JsonObject
from beatwright.project.canvas import canvas_size

REFERENCE_SIZE = (960, 540)


def canvas_projection(project: JsonObject) -> JsonObject:
    """Center the logical canvas in the osu! reference viewport with a uniform scale."""
    width, height = canvas_size(project)
    scale = min(REFERENCE_SIZE[0] / width, REFERENCE_SIZE[1] / height)
    return {
        "source_width": width,
        "source_height": height,
        "reference_width": REFERENCE_SIZE[0],
        "reference_height": REFERENCE_SIZE[1],
        "scale": scale,
        "offset_x": (REFERENCE_SIZE[0] - width * scale) / 2,
        "offset_y": (REFERENCE_SIZE[1] - height * scale) / 2,
        "fit": "contain",
        "clip": "foreground_mattes",
    }


def fit_native_svg(svg: str, projection: JsonObject, *, transparent: bool = False) -> str:
    """Fit the native clipped viewport for independent fixed-reference readback."""
    if type(transparent) is not bool:
        raise TypeError("transparent requires bool")
    if projection["scale"] == 1 and not projection["offset_x"] and not projection["offset_y"]:
        return svg
    inside = svg[svg.index(">") + 1 : svg.rindex("</svg>")]
    width, height = REFERENCE_SIZE
    scale = projection["scale"]
    background = "" if transparent else '<rect width="100%" height="100%" fill="#0c1520"/>'
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">'
        f"{background}"
        f'<svg x="{projection["offset_x"]}" y="{projection["offset_y"]}" '
        f'width="{projection["source_width"] * scale}" height="{projection["source_height"] * scale}" '
        f'viewBox="0 0 {projection["source_width"]} {projection["source_height"]}" overflow="hidden">'
        f"{inside}</svg></svg>"
    )
