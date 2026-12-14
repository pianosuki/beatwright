"""World-space stonework and pendant for the Edge of the World basilica.

The nave, transepts and apse meet at the base of the drum. Each edge
carries a width, a light level and the strength of its reflection.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from itertools import pairwise
from math import acos, cos, pi, sin, sqrt, tan, tau
from typing import TYPE_CHECKING, Self

from .basin import CROWN, LAMP, MOULDING
from .space import add, mix, scale, xz

if TYPE_CHECKING:
    from .space import Point3

type Curve = Callable[[float], Point3]

ZERO: Point3 = (0.0, 0.0, 0.0)
OCULUS_RADIUS = 3.25

DRUM_BAYS = 12
DRUM_HALF_BAY = pi / DRUM_BAYS
DRUM_FACE = 7.16
WINDOW_SILL = 11.37
WINDOW_SPRING = 0.64
WINDOW_RADIUS = 0.49
WINDOW_ARC = 12

NAVE_BAY = 6.35
CROSSING = 7.65
CORNICE = 7.42
NAVE_END = CROSSING + 3 * NAVE_BAY

# Radius and elevation relative to the pendant's center.
PENDANT_PROFILE = (
    (0.10, -1.14),
    (0.16, -0.97),
    (0.30, -0.83),
    (0.54, -0.62),
    (0.66, -0.40),
    (0.65, 0.43),
    (0.74, 0.54),
    (0.61, 0.66),
    (0.42, 0.83),
    (0.24, 1.05),
    (0.11, 1.15),
)


def _subtract(a: Point3, b: Point3) -> Point3:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _unit(point: Point3) -> Point3:
    x, y, z = point
    return scale(point, 1 / max(1e-12, sqrt(x * x + y * y + z * z)))


def _lerp(a: float, b: float, u: float) -> float:
    return a + (b - a) * u


@dataclass(frozen=True, slots=True)
class Edge:
    """An ordered segment with nominal width, light, and reflection weights.

    A zero normal leaves the edge two-sided. A nonnegative window bay marks
    an edge in the reveal of that clerestory window. Bay -1 is unrestricted.
    """

    a: Point3
    b: Point3
    width: float
    light: float
    reflection: float
    normal: Point3 = ZERO
    window_bay: int = -1


@dataclass(slots=True)
class Stone:
    """Accumulate ordered edges and record the half-open range of rim courses."""

    edges: list[Edge] = field(default_factory=list)
    rim_begin: int = 0
    rim_end: int = 0

    def line(
        self: Self,
        a: Point3,
        b: Point3,
        width: float,
        light: float,
        reflection: float = 0.3,
        normal: Point3 = ZERO,
        *,
        window_bay: int = -1,
    ) -> None:
        """Append a single edge in the given direction."""
        self.edges.append(Edge(a, b, width, light, reflection, normal, window_bay))

    def trace(
        self: Self,
        count: int,
        at: Curve,
        width: float,
        light: float,
        reflection: float = 0.3,
        normal: Point3 = ZERO,
        *,
        window_bay: int = -1,
    ) -> None:
        """Append count edges at uniform parameter steps, from 0 through 1."""
        start = at(0.0)
        for step in range(1, count + 1):
            end = at(step / count)
            self.line(start, end, width, light, reflection, normal, window_bay=window_bay)
            start = end

    def loop(
        self: Self,
        center: Point3,
        radius: float,
        count: int,
        width: float,
        light: float,
        reflection: float = 0.3,
    ) -> None:
        """Trace a horizontal circle from angle zero through a full turn."""
        self.trace(count, lambda u: add(center, xz(radius, tau * u)), width, light, reflection)

    def box(
        self: Self,
        center: Point3,
        half_x: float,
        half_z: float,
        width: float,
        light: float,
        reflection: float = 0.3,
    ) -> None:
        """Trace a horizontal rectangle starting at the positive x and z corner."""
        a = (half_x, 0.0, half_z)
        b = (half_x, 0.0, -half_z)
        first = add(center, a)
        corners = (first, add(center, b), _subtract(center, a), _subtract(center, b), first)
        for start, end in pairwise(corners):
            self.line(start, end, width, light, reflection)


def leaf(
    stone: Stone,
    base: Point3,
    along: Point3,
    across: Point3,
    light: float,
    reflection: float = 0.26,
) -> None:
    """Carve the two lobes and center vein of a leaf."""
    tip = add(base, along)
    for side in (-1, 1):
        lower = add(add(base, scale(along, 0.34)), scale(across, 0.72 * side))
        upper = add(add(base, scale(along, 0.68)), scale(across, 0.63 * side))
        stone.line(base, lower, 0.72, light, reflection)
        stone.line(lower, upper, 0.79, light, reflection)
        stone.line(upper, tip, 0.74, light, reflection)
    stone.line(base, tip, 0.65, light * 0.61, reflection)


def _column_flute(stone: Stone, base: Point3, height: float, radius: float, index: int) -> None:
    normal = xz(1, index * tau / 12)

    def at(u: float) -> Point3:
        flare = radius * (1.01 + 0.053 * sin(pi * u) - 0.19 * u)
        return add(add(base, scale(normal, flare)), (0.0, 0.39 + (height - 0.99) * u, 0.0))

    width, light = (1.66, 0.47) if index % 3 == 0 else (0.94, 0.32)
    stone.trace(3, at, width, light, 0.46, normal)


def _capital_scroll(stone: Stone, base: Point3, height: float, radius: float, angle: float) -> None:
    normal = xz(1, angle)
    tangent = xz(1, angle + pi / 2)
    center = add(add(base, scale(normal, 0.99 * radius)), (0.0, height - 0.39, 0.0))

    def at(u: float) -> Point3:
        phase = 4 * pi * u
        direction = add(scale(tangent, cos(phase)), (0.0, sin(phase), 0.0))
        return add(center, scale(direction, 0.29 * radius * (1 - u)))

    stone.trace(8, at, 0.95, 0.42, 0.16, normal)


def column(
    stone: Stone, base: Point3, height: float, radius: float, *, grand: bool = False
) -> None:
    """Build a plinth, tapered fluted shaft, and capital, with optional scrolls."""
    stone.box(base, 1.5 * radius, 1.46 * radius, 1.8, 0.42)
    stone.box(add(base, (0.0, 0.15, 0.0)), 1.5 * radius, 1.46 * radius, 1.25, 0.34, 0.15)
    stone.loop(add(base, (0.0, 0.23, 0.0)), 1.14 * radius, 12, 1.4, 0.48)
    stone.loop(add(base, (0.0, 0.39, 0.0)), 1.02 * radius, 12, 1.0, 0.32, 0.12)
    for flute in range(12):
        _column_flute(stone, base, height, radius, flute)
    stone.loop(add(base, (0.0, height - 0.59, 0.0)), 0.83 * radius, 12, 1.2, 0.48)
    stone.loop(add(base, (0.0, height - 0.46, 0.0)), 0.92 * radius, 12, 1.15, 0.44, 0.21)
    stone.box(add(base, (0.0, height - 0.13, 0.0)), 1.34 * radius, 1.34 * radius, 1.75, 0.46, 0.40)
    stone.box(add(base, (0.0, height, 0.0)), 1.44 * radius, 1.44 * radius, 1.7, 0.56, 0.43)
    if grand:
        for scroll in range(4):
            _capital_scroll(stone, base, height, radius, tau * scroll / 4 + pi / 4)


def dome(azimuth: float, elevation: float) -> Point3:
    """Sample the cupola shell from the springing toward the oculus."""
    return xz(7.2 * cos(elevation), azimuth, 13.28 + 10.11 * sin(elevation))


def window_point(u: float) -> Point3:
    """Sample the inner arch in local drum coordinates, from right to left."""
    angle = pi * u
    return (
        WINDOW_RADIUS * cos(angle),
        WINDOW_SILL + WINDOW_SPRING + WINDOW_RADIUS * sin(angle),
        0.0,
    )


def _clerestory_bay(stone: Stone, bay: int) -> None:
    half = DRUM_HALF_BAY
    angle = (2 * bay + 1) * half
    normal = xz(1, angle)
    inward = scale(normal, -1)
    tangent = xz(1, angle + pi / 2)
    half_width = DRUM_FACE * tan(half)
    sill = WINDOW_SILL
    spring = WINDOW_SPRING
    reveal = 0.26

    def at(x: float, y: float, depth: float = 0.0) -> Point3:
        return add(add(scale(normal, DRUM_FACE + depth), scale(tangent, x)), (0.0, y, 0.0))

    def corner(azimuth: float, radius: float, y: float) -> Point3:
        return xz(radius / cos(half), azimuth, y)

    def arch(radius: float, depth: float, light: float, window_bay: int = -1) -> None:
        stone.trace(
            WINDOW_ARC,
            lambda u: at(radius * cos(pi * u), sill + spring + radius * sin(pi * u), depth),
            1.35,
            light,
            0.28,
            inward,
            window_bay=window_bay,
        )
        for side in (-1, 1):
            x = side * radius
            stone.line(
                at(x, sill, depth),
                at(x, sill + spring, depth),
                1.25,
                light,
                0.26,
                inward,
                window_bay=window_bay,
            )

    # Mitre the sill courses and abacus at the panel joints.
    for y, depth, light in ((11.13, -0.09, 0.27), (11.27, -0.03, 0.43), (12.91, -0.11, 0.32)):
        radius = DRUM_FACE + depth
        left = corner(angle - half, radius, y)
        right = corner(angle + half, radius, y)
        stone.line(left, right, 1.55, light, 0.31, inward)
    for side in (-1, 1):
        x = side * (half_width - 0.20)
        stone.line(at(x, 11.27, -0.03), at(x, 12.87, -0.11), 1.27, 0.31, 0.27, inward)
        stone.line(
            at(x, 12.87, -0.11), at(side * half_width, 12.91, -0.11), 1.04, 0.30, 0.25, inward
        )

    arch(0.63, 0, 0.41)
    arch(WINDOW_RADIUS, 0, 0.41)
    stone.line(at(-0.70, sill, -0.05), at(0.70, sill, -0.05), 1.65, 0.43, 0.31, inward)

    # The recessed arch, sill, and splayed returns are seen through this bay.
    arch(0.43, reveal, 0.29, bay)
    stone.line(
        at(-0.43, sill, reveal),
        at(0.43, sill, reveal),
        1.2,
        0.30,
        0.25,
        inward,
        window_bay=bay,
    )
    for side in (-1, 1):
        x, back_x = side * WINDOW_RADIUS, side * 0.43
        stone.line(at(x, sill), at(back_x, sill, reveal), 1.15, 0.32, 0.25, window_bay=bay)
        stone.line(
            at(x, sill + spring), at(back_x, sill + spring, reveal), 1.0, 0.27, 0.23, window_bay=bay
        )
        t = pi / 4 if side > 0 else 3 * pi / 4
        lip_x, lip_y, _ = window_point(t / pi)
        back = at(0.43 * cos(t), sill + spring + 0.43 * sin(t), reveal)
        stone.line(at(lip_x, lip_y), back, 1.02, 0.29, 0.24, window_bay=bay)


def clerestory(stone: Stone) -> None:
    """Build the drum in bay order, tagging each recessed window and its returns."""
    for bay in range(DRUM_BAYS):
        _clerestory_bay(stone, bay)


def _dome_coffer(
    stone: Stone, angle: float, sector: float, lower: float, upper: float, *, carved: bool
) -> None:
    # Two bevels in each recessed coffer follow the curvature of the shell.
    for inset in range(2):
        gap = 0.055 + 0.045 * inset
        left = angle + sector * gap
        right = angle + sector * (1 - gap)
        bottom = _lerp(lower, upper, 0.067 + 0.093 * inset)
        top = _lerp(lower, upper, 0.931 - 0.093 * inset)
        width, light, reflection = (0.94, 0.27, 0.0) if inset else (1.39, 0.42, 0.29)
        for elevation in (bottom, top):

            def at(
                u: float, a: float = left, b: float = right, height: float = elevation
            ) -> Point3:
                return dome(_lerp(a, b, u), height)

            stone.trace(3, at, width, light, reflection)
        stone.line(dome(left, bottom), dome(left, top), 1.2, light, reflection)
        stone.line(dome(right, bottom), dome(right, top), 1.2, light, reflection)
    if carved:
        azimuth = angle + 0.5 * sector
        elevation = (lower + upper) * 0.5
        center = dome(azimuth, elevation)
        along = _unit(_subtract(dome(azimuth, elevation + 0.025), center))
        across = xz(1, azimuth + pi / 2)
        leaf(
            stone,
            _subtract(center, scale(along, 0.16)),
            scale(along, 0.35),
            scale(across, 0.15),
            0.32,
            0,
        )


def cupola(stone: Stone) -> None:
    """Build the ribbed dome, oculus mouldings, coffers, and clerestory."""
    sectors = 16
    sector = tau / sectors
    top = acos(OCULUS_RADIUS / 7.2)
    courses = (0.0, 0.25, 0.51, 0.77, top)
    for y in (12.74, 12.86, 13.10, 13.29):
        stone.loop((0.0, y, 0.0), 7.34 if y == 13.10 else 7.21, 80, 1.63, 0.49, 0.42)
    for y in (CROWN - 0.15, CROWN, CROWN + 0.23, CROWN + 0.54, CROWN + 0.65):
        radius = OCULUS_RADIUS + (-0.03 if y > CROWN else 0.08)
        width, light = (2.8, 0.76) if y == CROWN else (1.3, 0.51)
        stone.loop((0.0, y, 0.0), radius, 80, width, light, 0.64)

    for index in range(sectors):
        angle = sector * index
        for offset in (-0.019, 0.019):

            def rib(u: float, azimuth: float = angle + offset) -> Point3:
                return dome(azimuth, top * u)

            stone.trace(13, rib, 1.55, 0.55, 0.45)
        for course, (lower, upper) in enumerate(pairwise(courses)):
            _dome_coffer(stone, angle, sector, lower, upper, carved=course < 3)

        middle = angle + sector * 0.5
        center = xz(OCULUS_RADIUS + 0.21, middle, CROWN - 0.18)
        leaf(stone, center, xz(0.43, middle, -0.24), xz(0.19, middle + pi / 2), 0.60, 0.18)
        stone.line(
            xz(OCULUS_RADIUS - 0.03, angle, CROWN + 0.23),
            xz(OCULUS_RADIUS - 0.03, angle, CROWN + 0.54),
            1.1,
            0.39,
            0.18,
        )
    clerestory(stone)


def barrel(angle: float, z: float, inset: float = 0.0) -> Point3:
    """Sample the nave's elliptical vault at one longitudinal position."""
    return ((7.40 - inset) * cos(angle), CORNICE + (5.38 - inset) * sin(angle), z)


def _chapel(stone: Stone, x: float, z: float, side: int) -> None:
    # A small reredos and steps set back behind the arcade.
    for y in (0.22, 0.34, 0.58):
        stone.box((x + side * 1.72, y, z), 0.82, 1.69, 1.4, 0.27, 0.12)
    back_x = x + side * 2.48
    for jamb in (-1, 1):
        jamb_z = z + jamb * 1.56
        stone.line((back_x, 0.58, jamb_z), (back_x, 4.52, jamb_z), 1.37, 0.29, 0.11)
        stone.line((back_x, 4.52, jamb_z), (back_x, 5.26, z), 1.3, 0.28, 0.11)
    stone.line((back_x, 4.52, z - 1.64), (back_x, 4.52, z + 1.64), 1.25, 0.28, 0.12)


def arcade(stone: Stone, x: float, z: float) -> None:
    """Frame a side chapel with a layered arch, jambs, and carved keystone."""
    spring = 4.62
    side = 1 if x > 0 else -1
    for radius in (2.16, 2.45, 2.56):
        arch_x = x - (0 if radius == 2.16 else 0.09) * side
        width, light = (1.91, 0.50) if radius == 2.45 else (1.14, 0.34)

        def arch(u: float, x: float = arch_x, r: float = radius) -> Point3:
            angle = pi * u
            return (x, spring + r * sin(angle), z + r * cos(angle))

        stone.trace(15, arch, width, light, 0.25)
        for jamb in (-1, 1):
            jamb_z = z + jamb * radius
            stone.line((arch_x, 0.33, jamb_z), (arch_x, spring, jamb_z), 1.25, 0.35, 0.26)
            stone.line((arch_x, spring, jamb_z), (arch_x - 0.43 * side, spring, jamb_z), 1.23, 0.39)
    for index in range(1, 10):
        angle = pi * index / 10.0
        inner = (x, spring + 2.16 * sin(angle), z + 2.16 * cos(angle))
        outer = (x - 0.09 * side, spring + 2.56 * sin(angle), z + 2.56 * cos(angle))
        stone.line(inner, outer, 0.86, 0.31, 0.15)

    leaf(stone, (x - 0.17 * side, 7.0, z), (0, 0.33, 0), (0, 0, 0.16), 0.54, 0.36)
    _chapel(stone, x, z, side)


def _nave_piers(stone: Stone, end: int) -> None:
    for bay in range(4):
        z = end * (CROSSING + bay * NAVE_BAY)
        grand = bay == 0
        for side in (-1, 1):
            column(stone, (side * 7.27, 0, z), 7.28, 0.69 if grand else 0.55, grand=grand)
            if grand:
                column(stone, (side * 7.62, 0, z - end * 0.87), 10.84, 0.54, grand=True)
        for offset in (-0.25, -0.09, 0.10, 0.25):
            width, light = (2.05, 0.62) if abs(offset) < 0.12 else (1.22, 0.38)

            def rib(u: float, depth: float = z + offset) -> Point3:
                return barrel(pi * u, depth)

            stone.trace(23, rib, width, light, 0.44)


def _barrel_coffer(stone: Stone, panel: int, z0: float, z1: float, z: float) -> None:
    for inset in range(2):
        gap = 0.045 + 0.067 * inset
        left = pi * (panel + gap) / 9
        right = pi * (panel + 1 - gap) / 9
        start = _lerp(z0, z1, 0.093 + 0.056 * inset)
        end = _lerp(z0, z1, 0.907 - 0.056 * inset)
        depth, light, reflection = (-0.082, 0.25, 0.0) if inset else (0.0, 0.40, 0.27)
        for face in (start, end):

            def at(
                u: float, a: float = left, b: float = right, z: float = face, inset: float = depth
            ) -> Point3:
                return barrel(_lerp(a, b, u), z, inset)

            stone.trace(3, at, 1.09, light, reflection)
        for angle in (left, right):
            stone.line(barrel(angle, start, depth), barrel(angle, end, depth), 1.22, light, 0.22)
    if panel % 2 == 0:
        center = barrel(pi * (panel + 0.5) / 9, z)
        across = _unit(_subtract(barrel(pi * (panel + 0.53) / 9, z), center))
        leaf(stone, add(center, (0, 0, -0.26)), (0, 0, 0.52), scale(across, 0.21), 0.33, 0)


def _nave_vault_bay(stone: Stone, end: int, bay: int) -> None:
    z0 = end * (CROSSING + bay * NAVE_BAY)
    z1 = z0 + end * NAVE_BAY
    middle = (z0 + z1) * 0.5
    for side in (-1, 1):
        arcade(stone, side * 7.68, middle)
    for panel in range(9):
        _barrel_coffer(stone, panel, z0, z1, middle)


def _apse_point(vault_angle: float, apse_angle: float, end: int) -> Point3:
    taper = cos(apse_angle)
    return (
        7.40 * cos(vault_angle) * taper,
        CORNICE + 5.38 * sin(vault_angle) * taper,
        end * (NAVE_END + 5.1 * sin(apse_angle)),
    )


def _apse(stone: Stone, end: int) -> None:
    # The half-dome continues the barrel vault around a raised central niche.
    for rib in range(9):
        angle = pi * rib / 8

        def meridian(u: float, vault_angle: float = angle) -> Point3:
            return _apse_point(vault_angle, pi * u / 2, end)

        stone.trace(12, meridian, 1.38, 0.41, 0.17)
    for course in (0.0, 0.33, 0.63, 0.91, 1.20):

        def latitude(u: float, apse_angle: float = course) -> Point3:
            return _apse_point(pi * u, apse_angle, end)

        stone.trace(22, latitude, 1.26, 0.40, 0.19)

    recess = end * (NAVE_END + 4.8)
    for radius in (1.48, 1.63, 2.07):

        def arch(u: float, r: float = radius) -> Point3:
            angle = pi * u
            return (r * cos(angle), 4.8 + r * sin(angle), recess)

        stone.trace(16, arch, 1.5, 0.44, 0.20)
        for side in (-1, 1):
            x = radius * side
            stone.line((x, 0.52, recess), (x, 4.8, recess), 1.6, 0.39, 0.19)


def _nave_wall_courses(stone: Stone, end: int) -> None:
    for side in (-1, 1):
        for y in (0.18, 0.39, 7.30, 7.43, 7.62):
            x = side * (7.26 if y == 7.43 else 7.40)
            stone.line(
                (x, y, end * CROSSING), (x, y, end * NAVE_END), 1.72 if y > 7 else 1.18, 0.45, 0.30
            )


def _transept_point(angle: float, x: float) -> Point3:
    span, y, depth = barrel(angle, x)
    return (depth, y, span)


def _transept(stone: Stone, side: int) -> None:
    for x in (7.68, 7.96, 11.27, 14.06, 14.24):
        width = 2.1 if x in (7.68, 14.06) else 1.3

        def rib(u: float, depth: float = side * x) -> Point3:
            return _transept_point(pi * u, depth)

        stone.trace(26, rib, width, 0.48, 0.36)
    for span in range(10):
        angle = pi * span / 9
        start = _transept_point(angle, side * 8.0)
        end = _transept_point(angle, side * 14.2)
        stone.line(start, end, 1.15, 0.36, 0.24)
    for jamb in (-1, 1):
        column(stone, (side * 13.8, 0, jamb * 7.10), 7.22, 0.62)


def nave(stone: Stone) -> None:
    """Build both halves of the nave, followed by the two short transepts."""
    for end in (-1, 1):
        _nave_piers(stone, end)
        for bay in range(3):
            _nave_vault_bay(stone, end, bay)
        _apse(stone, end)
        _nave_wall_courses(stone, end)
    for side in (-1, 1):
        _transept(stone, side)


def _side_pavement(stone: Stone, side: int) -> None:
    join, transept_z, transept_end, chapel_end = 7.44, 7.40, 14.24, 10.62

    def floor(x: float, z: float) -> Point3:
        return (side * x, -0.02, z)

    # Continue the nave's transverse joints through the crossing.
    for joint in range(-5, 6):
        z = 1.43 * joint
        stone.line(floor(join, z), floor(transept_end, z), 1.0, 0.27, 0)
    for joint in range(6):
        x = join + 1.13 * joint
        stone.line(
            floor(x, -transept_z), floor(x, transept_z), 0.76 if joint % 2 else 1.17, 0.27, 0
        )
    stone.line(floor(transept_end, -transept_z), floor(transept_end, transept_z), 1.22, 0.33, 0)

    for end in (-1, 1):
        z0, z1 = end * transept_z, end * NAVE_END
        stone.line(floor(join, z0), floor(transept_end, z0), 1.22, 0.33, 0)
        # Side chapel flags reach from the arcade threshold to the back plinth.
        for joint in range(6, 19):
            z = end * 1.43 * joint
            stone.line(floor(join, z), floor(chapel_end, z), 0.94, 0.25, 0)
        for x in (join, join + 1.13, join + 2.26, chapel_end):
            stone.line(floor(x, z0), floor(x, z1), 1.0, 0.26, 0)
        stone.line(floor(join, z1), floor(chapel_end, z1), 1.2, 0.31, 0)


def _pavement_joints(stone: Stone) -> None:
    for joint in range(-5, 6):
        x = 1.13 * joint
        reach = sqrt(max(0.0, 5.69 * 5.69 - x * x))
        width = 0.76 if joint % 2 else 1.17
        for end in (-1, 1):
            stone.line((x, -0.02, end * reach), (x, -0.02, end * 30.8), width, 0.28, 0)
    for joint in range(-22, 23):
        z = 1.43 * joint
        reach = sqrt(max(0.0, 5.69 * 5.69 - z * z))
        for side in (-1, 1):
            stone.line((side * reach, -0.02, z), (side * 7.44, -0.02, z), 1.0, 0.29, 0)
    for x in (-6.76, -6.58, 6.58, 6.76):
        stone.line((x, 0.02, -31), (x, 0.02, 31), 1.05, 0.34, 0)
    for side in (-1, 1):
        _side_pavement(stone, side)


def pavement(stone: Stone) -> None:
    """Lay the floor joints, basin rim courses, and chevrons."""
    _pavement_joints(stone)
    stone.rim_begin = len(stone.edges)
    for r in MOULDING:
        stone.loop((0, r.height, 0), r.radius, 88, r.width, r.opacity, 0)
    stone.rim_end = len(stone.edges)

    for chevron in range(40):
        angle = tau * chevron / 40
        radial = xz(1, angle)
        tangent = xz(1, angle + pi / 2)
        center = add(scale(radial, 5.42), (0, 0.245, 0))
        tip = add(center, scale(radial, 0.125))
        arm = scale(tangent, 0.12)
        stone.line(add(center, arm), tip, 0.78, 0.41, 0)
        stone.line(_subtract(center, arm), tip, 0.78, 0.41, 0)


def architecture() -> Stone:
    """Build the ordered basilica edges, from cupola to nave to pavement."""
    stone = Stone()
    cupola(stone)
    nave(stone)
    pavement(stone)
    return stone


def _pendant_point(angle: float, radius: float, y: float) -> Point3:
    return add(LAMP, xz(radius, angle, y))


def _pendant_scallop(stone: Stone, angle: float, next_angle: float, side: int) -> None:
    y, radius = (0.50, 0.707) if side > 0 else (-0.47, 0.625)
    left = _pendant_point(angle, radius, y)
    right = _pendant_point(next_angle, radius, y)
    lip = (0, 0.076, 0)

    def at(u: float) -> Point3:
        scallop = side * (0.17 * sin(tau * u) + 0.17 * sin(pi * u))
        return add(mix(left, right, u), (0, scallop, 0))

    stone.line(left, right, 1.48, 0.73, 0.79)
    stone.line(add(left, lip), add(right, lip), 1.14, 0.54, 0.78)
    stone.trace(8, at, 1.16, 0.57, 0.65)


def _pendant_rib(stone: Stone, angle: float) -> None:
    for index, (start, end) in enumerate(pairwise(PENDANT_PROFILE), start=1):
        stone.line(_pendant_point(angle, *start), _pendant_point(angle, *end), 2.02, 0.71, 0.85)
        if 4 <= index <= 8:
            start_radius, start_y = start
            end_radius, end_y = end
            offset = angle + 0.073
            stone.line(
                _pendant_point(offset, start_radius * 0.985, start_y),
                _pendant_point(offset, end_radius * 0.985, end_y),
                1.0,
                0.40,
                0.56,
            )
    for side in (-1, 1):
        _pendant_scallop(stone, angle, angle + tau / 6, side)
    leaf(
        stone,
        _pendant_point(angle, 0.67, 0.59),
        xz(0.08, angle, 0.34),
        xz(0.16, angle + pi / 2),
        0.68,
        0.66,
    )
    stone.line(
        _pendant_point(angle, 0.54, -0.62), _pendant_point(angle, 0.27, -0.96), 1.25, 0.62, 0.65
    )


def _finial(u: float) -> Point3:
    angle = tau * u
    ring = (0.135 * cos(angle), 0.135 * sin(angle), 0)
    return add(add(LAMP, ring), (0, 1.31, 0))


def _stay_link(stone: Stone, center: Point3, tangent: Point3) -> None:
    def at(u: float) -> Point3:
        angle = tau * u
        return add(add(center, scale(tangent, cos(angle))), (0, 0.096 * sin(angle), 0))

    stone.trace(8, at, 1.1, 0.49, 0.37)


def _pendant_stay(stone: Stone, angle: float) -> None:
    start = _pendant_point(angle, 0.10, 1.43)
    end = xz(3.29, angle, CROWN - 0.19)

    def at(u: float) -> Point3:
        return add(mix(start, end, u), (0, -0.57 * sin(pi * u), 0))

    stone.trace(9, at, 1.22, 0.26, 0.28)
    tangent = xz(0.067, angle + pi / 2)
    for link in range(5):
        _stay_link(stone, at(0.011 + link * 0.011), tangent)


def pendant() -> Stone:
    """Build the lamp's ribs, scalloped crown, finial, and suspension stays."""
    stone = Stone()
    for rib in range(6):
        _pendant_rib(stone, pi / 6 + rib * tau / 6)
    for y in (-1.05, -0.83, 1.05, 1.15):
        center = add(LAMP, (0, y, 0))
        stone.loop(center, 0.18 if abs(y) == 1.05 else 0.28, 18, 1.4, 0.62, 0.76)
    stone.trace(22, _finial, 1.6, 0.65, 0.70)
    for stay in range(3):
        _pendant_stay(stone, pi / 6 + stay * tau / 3)
    return stone
