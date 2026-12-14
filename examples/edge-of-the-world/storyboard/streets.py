"""Draw the city and its credits as scene 5 delivery sprites."""

from __future__ import annotations

from math import pi, sin
from typing import TYPE_CHECKING

from film import metropolis
from film.cityview import (
    BASE_Y,
    BLOCK,
    FIRST_ROW,
    SEA_Y,
    Terrain,
    fog,
    in_view,
    land_left,
    land_right,
    shore_z,
)
from film.illumination import DrumPhase
from film.space import add, ease, scale

from ._street_bridge import bridge
from ._street_credits import credits
from ._street_features import StreetPlot
from ._street_terraces import terraces
from .project import Plot

if TYPE_CHECKING:
    from film.space import Point3

    from .project import Emit


def _coast(p: StreetPlot, terrain: Terrain, fade: float) -> None:
    def shore(x: float, y: float, extent: float) -> Point3:
        z = shore_z(x)
        return terrain.land(x, y, z + (211 - z) * ease(0.8, 1, x / extent))

    for bank, edge in enumerate((land_left, land_right)):
        extent = edge(211)
        for i in range(9):
            a, b = extent * i / 9, extent * (i + 1) / 9
            light = fade * fog(p.depth(shore((a + b) * 0.5, BASE_Y, extent)), 330)
            feature = 4000 + bank * 100 + i * 4
            for offset, (height, width, ink) in enumerate(
                ((BASE_Y, 2.6, 0.89), (SEA_Y + 0.23, 2.0, 0.51), (BASE_Y - 3.5, 1.55, 0.52))
            ):
                p.stroke(
                    feature + offset,
                    shore(a, height, extent),
                    shore(b, height, extent),
                    width,
                    ink * light,
                )


def _ground(p: StreetPlot, t: float, terrain: Terrain, curl: float, drums: DrumPhase) -> None:
    coast_fade = 1 - ease(0, 0.34, curl)
    if coast_fade > 0.005:
        _coast(p, terrain, coast_fade)

    city_open = ease(119800, 127300, t)
    contract = ease(154500, 151500, t)
    for row in range(16):
        z = FIRST_ROW - 9.35 + BLOCK * row
        left, right = land_left(z), land_right(z)
        for col in range(-7, 9):
            x = BLOCK * col - 9.35
            if x < left or x + BLOCK > right:
                continue
            a = terrain.land(x, BASE_Y + 0.08, z)
            b = terrain.land(x + BLOCK, BASE_Y + 0.08, z)
            mid = scale(add(a, b), 0.5)
            depth = p.depth(mid)
            if depth < -12 or not in_view(p.cam, mid, 21):
                continue
            beat = drums.foot(x + 9.35, z + 9.35, 0.75)
            mist = fog(depth, 245)
            feature = 5000 + row * 100 + (col + 7) * 4
            base = (0.15 + 0.21 * (abs(col) < 2)) * mist * city_open * contract
            kick = beat * (0.52 + 0.46 * mist)
            c = terrain.land(x, BASE_Y + 0.08, z + BLOCK)
            p.stroke(feature, a, b, 1.65 + (2.6 - 1.65) * kick, base + 0.82 * kick)
            p.stroke(feature + 1, a, c, 1.55 + (2.6 - 1.55) * kick, base + kick)

    if curl > 0.005:
        for rib in range(9):
            z = 222 + 54 * rib
            extent = 148 + (211 - 148) * sin(rib * pi / 8)
            a = terrain.land(-extent, BASE_Y, z)
            for k in range(16):
                b = terrain.land(((k + 1) / 8 - 1) * extent, BASE_Y, z)
                p.stroke(
                    7000 + rib * 20 + k, a, b, 1.85, 0.46 * curl * contract * fog(p.depth(a), 290)
                )
                a = b


def draw(emit: Emit, t: int) -> None:
    """Emit scene 5 at song time t in milliseconds."""
    if not 108000 <= t < 160823:
        return
    shift = t >= 147314
    curl = ease(125752, 141627, t)
    terrain = Terrain(curl / 71)
    city = metropolis.camera(min(t, 154499))
    fade = ease(108758, 109022, t) * ease(154500, 152400, t)
    p = StreetPlot(Plot(emit, 5, city, fade), [])
    if fade > 0.004:
        drums = DrumPhase.at(t)
        bridge(p, t)
        _ground(p, t, terrain, curl, drums)
        terraces(p.world, t, terrain, drums)
    if shift:
        credits(p, t, terrain)
    p.flush()
