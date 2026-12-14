"""Ordered stone geometry for the choir sprites.

The position of each edge in its group is part of its feature ID.
"""

from __future__ import annotations

from functools import cache, partial
from itertools import pairwise
from math import acos, cos, pi, sin, sqrt, tau
from typing import TYPE_CHECKING, NamedTuple

from film.basin import CROWN
from film.space import add, dot, scale, xz
from film.stone import (
    CORNICE,
    CROSSING,
    NAVE_BAY,
    NAVE_END,
    OCULUS_RADIUS,
    Stone,
    arcade,
    barrel,
    clerestory,
    column,
    dome,
    leaf,
    pavement,
    pendant,
)

if TYPE_CHECKING:
    from film.space import Point3

RIB_REFLECTION = 0.75


class Church(NamedTuple):
    """Stone groups in the direct and reflected views."""

    dome_ribs: Stone
    carving: Stone
    drum: Stone
    nave_shell: Stone
    nave_carving: Stone
    floor: Stone
    lantern: Stone
    reflection: Stone
    recess: Stone
    dome_reflection_edges: int


def _dome_rib(u: float, *, azimuth: float, top: float) -> Point3:
    return dome(azimuth, top * u)


def _coffer_arc(u: float, *, start: float, end: float, elevation: float) -> Point3:
    return dome(start + (end - start) * u, elevation)


def _cupola(ribs: Stone, carving: Stone, reflection: Stone) -> None:
    top = acos(OCULUS_RADIUS / 7.2)
    courses = (0.0, 0.25, 0.51, 0.77, top)
    sector = tau / 16
    for i in range(16):
        a = i * sector
        for offset in (-0.019, 0.019):
            ribs.trace(13, partial(_dome_rib, azimuth=a + offset, top=top), 1.55, 0.55)
        reflection.trace(7, partial(_dome_rib, azimuth=a, top=top), 2.15, 0.61, RIB_REFLECTION)

        mid = a + sector * 0.5
        for j, (lo, hi) in enumerate(pairwise(courses)):
            for bevel in (0, 1):
                gap = 0.055 + 0.045 * bevel
                a0, a1 = a + sector * gap, a + sector * (1 - gap)
                b0 = lo + (hi - lo) * (0.067 + 0.093 * bevel)
                b1 = lo + (hi - lo) * (0.931 - 0.093 * bevel)
                group = carving if bevel else ribs
                for b in (b0, b1):
                    group.trace(
                        1 if bevel else 2,
                        partial(_coffer_arc, start=a0, end=a1, elevation=b),
                        0.94 if bevel else 1.39,
                        0.29 if bevel else 0.42,
                    )
                for x in (a0, a1):
                    group.line(dome(x, b0), dome(x, b1), 1.20, 0.28 if bevel else 0.42)
                if bevel == 0 and j >= 1:
                    reflection.line(dome(a0, b0), dome(a1, b0), 1.35, 0.42, 0.45)
                    reflection.line(dome(a0, b0), dome(a0, b1), 1.2, 0.38, 0.43)
                    reflection.line(dome(a1, b0), dome(a1, b1), 1.2, 0.38, 0.43)
            if j < 3:
                b = (lo + hi) * 0.5
                center = dome(mid, b)
                tangent = add(dome(mid, b + 0.025), center, -1)
                along = scale(tangent, 1 / sqrt(dot(tangent, tangent)))
                leaf(
                    carving,
                    add(center, along, -0.16),
                    scale(along, 0.35),
                    xz(0.15, mid + pi / 2),
                    0.34,
                )

        leaf(
            carving,
            xz(OCULUS_RADIUS + 0.21, mid, CROWN - 0.18),
            xz(0.43, mid, -0.24),
            xz(0.19, mid + pi / 2),
            0.60,
        )
        ribs.line(
            xz(OCULUS_RADIUS - 0.03, a, CROWN + 0.23),
            xz(OCULUS_RADIUS - 0.03, a, CROWN + 0.54),
            1.1,
            0.39,
        )


def _vault(u: float, *, z: float) -> Point3:
    return barrel(pi * u, z)


def _vault_panel(u: float, *, start: float, end: float, z: float) -> Point3:
    return barrel(start + (end - start) * u, z)


def _apse_recess(u: float, *, radius: float, z: float) -> Point3:
    return radius * cos(pi * u), 4.8 + radius * sin(pi * u), z


def _apse_rib(u: float, *, angle: float, sign: int) -> Point3:
    b = pi * u * 0.5
    return (
        7.4 * cos(angle) * cos(b),
        CORNICE + 5.38 * sin(angle) * cos(b),
        sign * (NAVE_END + 5.1 * sin(b)),
    )


def _transept(u: float, *, x: float, sign: int) -> Point3:
    across, y, depth = barrel(pi * u, x)
    return sign * depth, y, across


def _nave_bay(shell: Stone, carving: Stone, reflection: Stone, sign: int, bay: int) -> None:
    z = sign * (CROSSING + bay * NAVE_BAY)
    shell.trace(15, partial(_vault, z=z - 0.19), 1.22, 0.40)
    shell.trace(15, partial(_vault, z=z + 0.12), 2.05, 0.62)
    if bay < 2:
        reflection.trace(10, partial(_vault, z=z), 1.6, 0.52, 0.43)
    for side in (-1, 1):
        column(shell, (side * 7.27, 0, z), 7.28, 0.69 if bay == 0 else 0.55, grand=bay == 0)
        if bay == 0:
            column(shell, (side * 7.62, 0, z - sign * 0.87), 10.84, 0.54, grand=True)
        if bay < 3:
            arcade(carving, side * 7.68, z + sign * NAVE_BAY * 0.5)
    if bay == 3:
        return
    near, far = z + sign * NAVE_BAY * 0.09, z + sign * NAVE_BAY * 0.91
    for j in range(9):
        a, b = pi * (j + 0.055) / 9, pi * (j + 0.945) / 9
        for depth in (near, far):
            carving.trace(2, partial(_vault_panel, start=a, end=b, z=depth), 1.09, 0.40)
        for angle in (a, b):
            carving.line(barrel(angle, near), barrel(angle, far), 1.22, 0.40)


def _nave(shell: Stone, carving: Stone, reflection: Stone, recess: Stone) -> None:
    for sign in (-1, 1):
        for bay in range(4):
            _nave_bay(shell, carving, reflection, sign, bay)
        z = sign * (NAVE_END + 4.8)
        for radius in (1.48, 1.63, 2.07):
            recess.trace(14, partial(_apse_recess, radius=radius, z=z), 1.65, 0.49)
            for side in (-1, 1):
                recess.line((side * radius, 0.52, z), (side * radius, 4.8, z), 1.65, 0.46)
        for j in range(7):
            shell.trace(8, partial(_apse_rib, angle=pi * j / 6, sign=sign), 1.38, 0.41)
        for side in (-1, 1):
            for y in (0.18, 0.39, 7.30, 7.43, 7.62):
                shell.line(
                    (side * 7.4, y, sign * CROSSING), (side * 7.4, y, sign * NAVE_END), 1.55, 0.44
                )
            column(shell, (sign * 13.8, 0, side * 7.10), 7.22, 0.62)
        for x in (7.68, 8.0, 11.27, 14.06):
            arch = partial(_transept, x=x, sign=sign)
            shell.trace(15, arch, 1.6, 0.48)
            if x == 7.68:
                reflection.trace(10, arch, 1.6, 0.48, 0.37)
        for j in range(10):
            across, y, _ = barrel(pi * j / 9, 0.0)
            carving.line((sign * 8.0, y, across), (sign * 14.2, y, across), 1.15, 0.36)


@cache
def church() -> Church:
    """Build the choir's static edge groups once."""
    ribs, carving, drum, shell, nave_carving, floor, reflection, recess = (
        Stone() for _ in range(8)
    )
    _cupola(ribs, carving, reflection)
    dome_edges = len(reflection.edges)
    clerestory(drum)
    _nave(shell, nave_carving, reflection, recess)
    pavement(floor)
    del floor.edges[floor.rim_begin : floor.rim_end]
    floor.rim_end = floor.rim_begin
    return Church(
        ribs, carving, drum, shell, nave_carving, floor, pendant(), reflection, recess, dome_edges
    )


@cache
def pool_ceiling() -> Stone:
    """Build the partial courses and piers added to the polished reflection."""
    ceiling = Stone()
    ceiling.loop((0, 13.10, 0), 7.34, 36, 2.30, 0.53, 0.55)
    ceiling.loop((0, 12.86, 0), 7.21, 36, 1.55, 0.37, 0.55)
    ceiling.loop((0, CROWN, 0), 3.33, 28, 2.30, 0.60, 0.64)
    ceiling.loop((0, CROWN + 0.54, 0), 3.22, 28, 1.40, 0.43, 0.60)
    ceiling.trace(14, partial(_vault, z=CROSSING + 2 * NAVE_BAY), 1.7, 0.54, 0.47)
    for side in (-1, 1):
        for x, h, setback in ((7.27, 7.28, 0.0), (7.62, 10.84, 0.87)):
            cap = (side * x, h, CROSSING - setback)
            ceiling.box(cap, 0.87, 0.85, 1.50, 0.52, 0.42)
            for offset in (-0.46, 0.46):
                ceiling.line(
                    (cap[0] + offset, 0.24, cap[2] - 0.38),
                    add(cap, (offset, 0, -0.38)),
                    1.25,
                    0.44,
                    0.42,
                )
    return ceiling
