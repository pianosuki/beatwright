"""City street edges and the independent kick pass."""

from __future__ import annotations

from dataclasses import dataclass
from functools import cache
from typing import TYPE_CHECKING

from .cityview import (
    BASE_Y,
    BLOCK,
    FIRST_ROW,
    FULL_CURVATURE,
    Terrain,
    fog,
    in_view,
    land_left,
    land_right,
)
from .illumination import DrumPhase
from .space import add, dot, ease

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from geomotif.spatial import Point3

    from .citypen import CityPen

_KERB_Y = BASE_Y + 0.055
type _KerbMap = Callable[[float, float], Point3]


@dataclass(frozen=True, slots=True)
class _Cell:
    name: str
    x: float
    z: float
    median: bool


def _street_plan() -> tuple[_Cell, ...]:
    cells = []
    for col in range(-11, 12):
        x = BLOCK * col
        for row in range(22):
            z = FIRST_ROW + BLOCK * row
            if land_left(z) + 9 <= x <= land_right(z) - 9:
                cells.append(_Cell(f"district_street_{col}_{row}", x, z, col == 0))
    return tuple(cells)


_CELLS = _street_plan()


def _kerb_map(terrain: Terrain) -> _KerbMap:
    def kerb(x: float, z: float) -> Point3:
        return terrain.land(x, _KERB_Y, z)

    return cache(kerb) if type(terrain) is Terrain else kerb


# Only these two maps survive the draw pass. The street chart supplies a finite set of sites.
_FLAT_KERBS = _kerb_map(Terrain(0.0))
_CURLED_KERBS = _kerb_map(Terrain(FULL_CURVATURE))


def _kerbs(terrain: Terrain) -> _KerbMap:
    """Share fixed kerbs across passes and reuse moving kerbs within each pass."""
    if type(terrain) is Terrain:
        if terrain.curvature == 0:
            return _FLAT_KERBS
        if terrain.curvature == FULL_CURVATURE:
            return _CURLED_KERBS
    return _kerb_map(terrain)


def _visible(p: CityPen, kerb: _KerbMap) -> Iterator[tuple[_Cell, float]]:
    view = p.view
    for cell in _CELLS:
        ground = kerb(cell.x, cell.z)
        if in_view(view, ground, 17):
            yield cell, dot(add(ground, view.eye, -1), view.forward)


def streets(p: CityPen, terrain: Terrain) -> None:
    """Queue the unlit kerbs and median markings in street-address order."""
    kerb = _kerbs(terrain)
    for cell, depth in _visible(p, kerb):
        name, x, z = cell.name, cell.x, cell.z
        mist = fog(depth, 260)
        corner = kerb(x - 9.35, z - 9.35)
        p.line(f"{name}_west", corner, kerb(x - 9.35, z + 12.65), 1.85, 0.48 * mist)
        p.line(f"{name}_near", corner, kerb(x + 12.65, z - 9.35), 1.85, 0.48 * mist)
        if depth < 150 or cell.median:
            far = kerb(x + 9.35, z + 9.35)
            p.line(f"{name}_east", kerb(x + 9.35, z - 9.35), far, 1.85, 0.43 * mist)
            p.line(f"{name}_far", kerb(x - 9.35, z + 9.35), far, 1.85, 0.43 * mist)
        if cell.median:
            p.line(f"{name}_crosswalk", kerb(x - 7, z), kerb(x + 7, z), 2.7, 0.28 * mist)
            p.line(f"{name}_median", kerb(x, z - 9.1), kerb(x, z + 9.1), 1.48, 0.36 * mist)


def _kick_cell(p: CityPen, place: _KerbMap, cell: _Cell, depth: float, kick: float) -> None:
    name = f"{cell.name}_kick"
    mist = fog(depth, 260)
    light = kick * (0.39 + 0.65 * mist)

    def kerb(x: float, z: float) -> Point3:
        return place(cell.x + x, cell.z + z)

    def seam(mark: str, a: float, b: float, c: float, d: float, width: float, ink: float) -> None:
        # Follow the street's curve with both halves to avoid a chord across it.
        mid = kerb((a + c) * 0.5, (b + d) * 0.5)
        p.line(f"{name}_{mark}", kerb(a, b), mid, width, ink)
        p.line(f"{name}_{mark}_2", mid, kerb(c, d), width, ink)

    seam("west", -9.35, -9.35, -9.35, 12.65, 6.4, light)
    seam("near", -9.35, -9.35, 12.65, -9.35, 5.6, light)
    p.point(f"{name}_corner", kerb(-9.35, -9.35), 4.4, light, 16)
    detail = 1 - ease(86, 205, depth)
    if detail <= 0.01:
        return

    fine = light * detail
    seam("east", 9.35, -9.35, 9.35, 9.35, 3.25, 0.57 * fine)
    seam("far", -9.35, 9.35, 9.35, 9.35, 3.25, 0.57 * fine)
    seam("east_lane", 11, -8.15, 11, 8.15, 1.85, 0.37 * fine)
    seam("far_lane", -8.15, 11, 8.15, 11, 1.85, 0.37 * fine)
    for i, joint in enumerate((-5.5, 0, 5.5)):
        seam(f"east_joint_{i}", 9.35, joint, 12.65, joint, 1.55, 0.31 * fine)
        seam(f"far_joint_{i}", joint, 9.35, joint, 12.65, 1.55, 0.31 * fine)
    if cell.median:
        seam("crosswalk_near", -7, -5.5, 7, -5.5, 1.9, 0.42 * fine)
        seam("crosswalk_far", -7, 5.5, 7, 5.5, 1.9, 0.42 * fine)
        seam("median", 0, -9.1, 0, 9.1, 2.3, 0.46 * fine)


def kicks(p: CityPen, t: float, terrain: Terrain) -> None:
    """Queue only the kick-lit kerbs, for a separate flush after snare bloom."""
    phase = DrumPhase.at(t)
    if phase.master == 0:
        return
    kerb = _kerbs(terrain)
    for cell, depth in _visible(p, kerb):
        kick = phase.foot(cell.x, cell.z, 0.75)
        if kick > 0.005:
            _kick_cell(p, kerb, cell, depth, kick)
