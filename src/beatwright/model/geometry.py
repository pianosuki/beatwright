"""Bounded vector path records and their command validation."""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import TypedDict

PROFILE = "host-resvg-path-v1"
REGISTRATION = "centered_viewport_v1"

_ARITY = {"M": 2, "L": 2, "Q": 4, "C": 6, "A": 7, "Z": 0}


type PathPoints = tuple[float, ...] | list[float]


class PathCommand(TypedDict):
    """A path opcode and its coordinates in the logical viewport."""

    op: str
    points: PathPoints


class PathGeometry(TypedDict):
    """Centered viewport, normalized commands, and fill or stroke geometry."""

    width: float
    height: float
    path_commands: list[PathCommand]
    path_fill: bool
    stroke_width: float


def validate_path(element: Mapping[str, object]) -> None:
    """Check viewport bounds, command arity, and whether the path paints anything."""
    commands = element.get("path_commands", [])
    if not isinstance(commands, list) or not 2 <= len(commands) <= 256:
        raise ValueError("Paths need 2..256 commands")
    if not isinstance(commands[0], dict) or commands[0].get("op") != "M":
        raise ValueError("Paths must start with M (move)")
    for command in commands:
        if not isinstance(command, dict) or command.get("op") not in _ARITY:
            raise ValueError("Path commands support M, L, Q, C, A, and Z")
        points = command.get("points")
        if not isinstance(points, (list, tuple)) or len(points) != _ARITY[command["op"]]:
            raise ValueError("Path command has the wrong number of coordinates")
        if any(
            type(point) not in {int, float} or not math.isfinite(point) or abs(point) > 8192
            for point in points
        ):
            raise ValueError("Path coordinates must be finite numbers in -8192..8192")
        if command["op"] == "A":
            rx, ry, rotation, large_arc, sweep, _, _ = points
            if rx < 0 or ry < 0:
                raise ValueError("Arc radii cannot be negative")
            if abs(rotation) > 360:
                raise ValueError("Arc rotation must be in -360..360 degrees")
            if large_arc not in (0, 1) or sweep not in (0, 1):
                raise ValueError("Arc large-arc and sweep flags must be 0 or 1")
    for name in ("width", "height"):
        value = element.get(name)
        if (
            (type(value) is not int and type(value) is not float)
            or not math.isfinite(value)
            or not 0 < value <= 4096
        ):
            raise ValueError("Path width and height must be in 0..4096, excluding zero")
    stroke = element.get("stroke_width", 0)
    if (
        (type(stroke) is not int and type(stroke) is not float)
        or not math.isfinite(stroke)
        or not 0 <= stroke <= 256
    ):
        raise ValueError("Path stroke width must be in 0..256")
    if type(element.get("path_fill", True)) is not bool:
        raise ValueError("Path fill must be a boolean")
    if not element.get("path_fill", True) and not stroke:
        raise ValueError("A path needs a fill or a visible stroke")


def normalize_path(
    width: float,
    height: float,
    commands: list[PathCommand] | tuple[PathCommand, ...],
    stroke_width: float,
) -> PathGeometry:
    """Freeze a validated authored path with the producer's command precision."""
    if type(commands) not in (list, tuple) or not 2 <= len(commands) <= 256:
        raise ValueError("Paths need 2..256 commands")
    element: PathGeometry = {
        "width": width,
        "height": height,
        "path_commands": list(commands),
        "path_fill": stroke_width == 0,
        "stroke_width": stroke_width,
    }
    validate_path(element)
    element["path_commands"] = [
        {
            "op": command["op"],
            "points": [
                float(format(point, ".9g")) if point != 0 else 0.0 for point in command["points"]
            ],
        }
        for command in commands
    ]
    element["width"] = float(width)
    element["height"] = float(height)
    element["stroke_width"] = float(stroke_width)
    return element
