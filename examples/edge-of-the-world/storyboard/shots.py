"""Sample the sprite cut at song cues and on a regular clock in between."""

from __future__ import annotations

import hashlib
from bisect import bisect_left
from struct import pack
from typing import TYPE_CHECKING

from film.accent import FLIPS

from . import (
    choir,
    crossing_bottle,
    crossing_knot,
    crossing_sky,
    current,
    figures,
    fire,
    meridian,
    seam,
    streets,
)
from .emitter import SOURCES as SOURCES
from .emitter import Emit
from .emitter import identity as identity

if TYPE_CHECKING:
    from beatwright.imports.rhythm import Rhythm

END = 311200
_ATTACKS = "aa349c747b159ab822caa1abac1173621459b8974b9a4ca4d1feab3194669d8e"


def times(rhythm: Rhythm, step: int = 16) -> tuple[int, ...]:
    """Keep the original active rhythm and both drum crests exactly on the sample grid."""
    if not 1 <= step <= 30:
        raise ValueError("The sprite interval must be between 1 and 30 ms")
    heads = tuple(n.time for n in rhythm.active(0, END + 1))
    if len(heads) != 627 or hashlib.sha256(pack("<627i", *heads)).hexdigest() != _ATTACKS:
        raise ValueError("Supply Duality with the original 627 active attacks")
    cues = {0, END, *heads, *FLIPS}
    for start, count in ((108877, 96), (187627, 128)):
        for i in range(count):
            beat = start + (1875 * i + 2) // 4
            cues.update((beat, beat + 52))
    anchors = sorted(cues)
    for ms in range(step, END, step):
        i = bisect_left(anchors, ms)
        if min(anchors[i] - ms, ms - anchors[i - 1]) > step * 0.40:
            cues.add(ms)
    return tuple(sorted(cues))


def order(scene: int, feature: int, texture: str, start: int) -> int:
    """Sort the skyline by block and depth. Ties keep their order of appearance."""
    if scene == 1 or start < 108000:
        return 0
    if scene == 15:
        return 11000000 + int(texture != "sbar")
    if scene == 13 and 85000 <= feature < 88000:
        return 10000001
    if scene != 5:
        return 10000000
    if not 10000 <= feature < 900000:
        return 1
    if 30000 <= feature < 100000:
        return 9000000
    building = (feature - 10000) // 16 if feature < 30000 else (feature - 100000) // 1000
    row, column = divmod(building, 29)
    depth = (21 - row) * 20 + (10 - abs(column - 13))
    part = 0
    if feature >= 100000:
        part = (
            1 + 4 * (feature % 1000 // 100) + (2 if texture == "beam" else int(feature % 100 >= 80))
        )
    return 100 + 20 * depth + part


def frame(t: int, *, reed_height: float = 1.0) -> bytes:
    """Return visible samples before joining visits and choosing tapered textures."""
    emit = Emit(t)
    crossing_sky.draw(emit, t)
    if t < 51000 or t >= 286000:
        choir.draw(emit, t)
    if 47800 <= t <= 105127:
        current.draw(emit, t, reed_height=reed_height)
    if t < 110000:
        fire.draw(emit, t)
    streets.draw(emit, t)
    figures.draw(emit, t)
    if t >= 110000:
        fire.draw(emit, t)
    crossing_knot.draw(emit, t)
    crossing_bottle.draw(emit, t)
    meridian.draw(emit, t)
    seam.draw(emit, t)
    return emit.finish()
