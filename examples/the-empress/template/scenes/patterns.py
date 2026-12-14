"""Swappable angular fields for the solo bullet patterns.

Each pattern maps a group's base angle, normalized emission phase and travel
progress to an unwrapped angle. Group depth, size and palette live outside the
registry, so swapping a pattern cannot change its visual chains.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from typing import Any


def spokes(angle: float, phase: float, travel: float, turn: float) -> float:
    """Emit a straight radial spoke per group."""
    del travel
    return angle + turn * phase


def counter_spiral(angle: float, phase: float, travel: float, turn: float) -> float:
    """Wind each group back against its emission direction."""
    return angle + turn * (phase + 0.6 * travel)


def petals(angle: float, phase: float, travel: float, turn: float) -> float:
    """Bow each group into a petal around its spoke."""
    return angle + 0.32 * math.sin(math.tau * phase) + turn * 0.35 * travel


def braid(angle: float, phase: float, travel: float, turn: float) -> float:
    """Interleave neighbouring groups into a braid."""
    return angle + 0.28 * math.sin(math.tau * (phase + travel)) + turn * 0.25 * phase


def rosette(angle: float, phase: float, travel: float, turn: float) -> float:
    """Fold each group into a rosette arc."""
    return angle + 0.44 * math.sin(math.pi * phase) + turn * travel


def pinwheel(angle: float, phase: float, travel: float, turn: float) -> float:
    """Accelerate the turn along the travel."""
    return angle + turn * (0.65 * phase + travel * travel * 0.4)


def flower(angle: float, phase: float, travel: float, turn: float) -> float:
    """Petal the groups with a threefold angular envelope."""
    return angle + 0.4 * math.sin(math.tau * phase) * math.cos(angle * 3) + turn * 0.3 * travel


def double_spiral(angle: float, phase: float, travel: float, turn: float) -> float:
    """Alternate the winding direction between neighbouring groups."""
    direction = 1 if round(angle * 6 / math.pi) % 2 else -1
    return angle + direction * turn * (phase * 0.55 + travel * 0.5)


REGISTRY: dict[str, Callable[[float, float, float, float], float]] = {
    function.__name__: function
    for function in (
        spokes,
        counter_spiral,
        petals,
        braid,
        rosette,
        pinwheel,
        flower,
        double_spiral,
    )
}


def angle(
    spec: Mapping[str, Any], group: int, count: int, emission_phase: float, travel: float
) -> float:
    """Return one group's unwrapped angle for the selected pattern."""
    return REGISTRY[str(spec["name"])](
        math.tau * group / count, emission_phase, travel, float(spec["turn"])
    )
