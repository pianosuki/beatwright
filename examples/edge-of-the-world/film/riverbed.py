"""Unroll windings into rails using the river-local clock and coordinates."""

from __future__ import annotations

from math import cos, sin, tau
from typing import TYPE_CHECKING, NamedTuple

from geomotif.spatial import Point3

from . import basin, wake
from .space import ease, mix

if TYPE_CHECKING:
    from collections.abc import Iterator

START, INLET, UNFURLED, OPEN = (
    wake.START,
    wake.INLET,
    65750,
    wake.OPEN,
)
WINDING_RAILS = tuple(17 - (((winding + 13) % 20) * 34 + 9) // 19 for winding in range(20))
FILL_RAILS = tuple(rail for rail in range(-17, 18) if rail not in WINDING_RAILS)
_POOL_GRID = tuple(k for k in range(105) if (k + 1) * 42 // 105 > k * 42 // 105)


class Segment(NamedTuple):
    """One edge of a winding as it unrolls into a rail."""

    rail: int
    k: int
    a: Point3
    b: Point3
    width: float
    opacity: float


def _winding(winding: int, u: float, seconds: float, dive: float) -> Point3:
    phase = winding * tau / 20
    angle = phase + u * 4 + dive * 2 + seconds * 0.04
    radius = (1 - u) * 8.1 + u * 0.47
    height = -0.25 - 0.46 * cos(5 * phase + 8 * u + seconds * 0.6) + u * u * 3 * dive
    return radius * cos(angle), height, radius * sin(angle) - wake.MOUTH[2]


def _strand(rail: float, z: float, seconds: float) -> Point3:
    u = rail / 17
    a = sin(0.52 * z - seconds * 1.67 + u * 3.1)
    b = sin(0.27 * z + seconds * 0.81 + u * 4.5)
    return (
        wake.axis(z) + u * (6.5 + 1.8 * b),
        -0.68 + 0.49 * a + 0.27 * b + u**4 * (2.1 + 3 * a + 1.6 * b),
        z,
    )


def _width(rail: int) -> float:
    return 2.2 if rail % 8 == 0 else 0.96


def _light(rail: int, k: float, z: float, seconds: float) -> float:
    at = z + k * 0.5
    shine = 0.31 + 0.3 * sin(at * 0.41 - seconds + rail / 17 * 4)
    return (0.88 if rail % 8 == 0 else 0.28 + shine * 0.6) * ease(53, 20, at - z)


def segments(t: float) -> Iterator[Segment]:
    """Unroll twenty 42-edge windings across the 105 intervals of each rail."""
    if not START <= t < OPEN:
        return
    seconds, _, z = wake.current(t)
    pool_seconds, drift, dive = basin.pool_motion(t)
    opacity = drift * 0.46
    if t < INLET:
        for winding, rail in enumerate(WINDING_RAILS):
            previous = _winding(winding, 0, pool_seconds, dive)
            for step, k in enumerate(reversed(_POOL_GRID), 1):
                point = _winding(winding, step / 42, pool_seconds, dive)
                yield Segment(rail, k, previous, point, 1.45, opacity)
                previous = point
        return

    unfurl = ease(INLET, UNFURLED, t)
    for winding, rail in enumerate(WINDING_RAILS):
        width = 1.45 + (_width(rail) - 1.45) * unfurl
        previous = mix(_winding(winding, 1, pool_seconds, dive), _strand(rail, z, seconds), unfurl)
        prev_u = 0.0
        for k in range(105):
            coarse = ((k + 1) * 42 // 105) / 42
            u = coarse + ((k + 1) / 105 - coarse) * unfurl
            if u <= prev_u:
                continue
            point = mix(
                _winding(winding, 1 - u, pool_seconds, dive),
                _strand(rail, z + 52.5 * u, seconds),
                unfurl,
            )
            light = opacity + (_light(rail, k, z, seconds) - opacity) * unfurl
            yield Segment(rail, k, previous, point, width, light)
            previous, prev_u = point, u
