"""Canonical logical canvas dimensions, independent of delivery resolution."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TypedDict, cast


class CanvasDimensions(TypedDict):
    """Width and height in logical pixels."""

    width: int
    height: int


DEFAULT_CANVAS: CanvasDimensions = {"width": 960, "height": 540}
MIN_DIMENSION = 64
MAX_DIMENSION = 4096


def validate_canvas(value: object) -> CanvasDimensions:
    """Copy the dimensions of a project canvas after checking its bounds.

    Raises:
        ValueError: The canvas does not contain exactly two bounded dimensions.
    """
    if not isinstance(value, dict) or set(value) != {"width", "height"}:
        raise ValueError("Canvas must contain width and height")
    if any(
        type(value[key]) is not int or not MIN_DIMENSION <= value[key] <= MAX_DIMENSION
        for key in DEFAULT_CANVAS
    ):
        raise ValueError(
            f"Canvas width and height must be integers in {MIN_DIMENSION}..{MAX_DIMENSION}"
        )
    return cast(CanvasDimensions, dict(value))


def canvas_size(project: Mapping[str, object]) -> tuple[int, int]:
    """Return the logical width and height, using the default for an unset canvas."""
    value = validate_canvas(project.get("canvas", DEFAULT_CANVAS))
    return value["width"], value["height"]


def video_dimensions(project: Mapping[str, object]) -> CanvasDimensions:
    """Round each logical dimension up to an even pixel count for H.264."""
    width, height = canvas_size(project)
    return {"width": width + width % 2, "height": height + height % 2}
