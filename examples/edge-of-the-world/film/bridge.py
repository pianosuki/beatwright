"""The coast, suspension bridge, and drifting lights.

Times are in song milliseconds. Geometry is in the city's world units and
stroke sizes use the film's nominal pixel scale. The caller owns each pass's
alpha, depth mode and flushes.
"""

from __future__ import annotations

from bisect import bisect_right
from functools import cache, lru_cache
from itertools import pairwise
from math import ceil, cos, exp, fmod, pi, sin, tau
from typing import TYPE_CHECKING

from .brush import noise
from .cityview import (
    BASE_Y,
    DECK_Y,
    SEA_Y,
    fog,
    in_view,
    land_left,
    land_right,
    shore_z,
    view_point,
)
from .space import add, dot, ease, mix, polar

if TYPE_CHECKING:
    from geomotif.spatial import CameraPose, Point3

    from .brush import FigurePen
    from .citypen import CityPen
    from .cityview import Terrain
    from .first import FirstPeak

_SPAN = 66
_BRIDGE_START = -30
_BRIDGE_END = 250
_TIE_SPACING = 2.5
_CHARGE_ORIGIN = 108877
_CHARGE_END = 127500


def _depth(camera: CameraPose, point: Point3) -> float:
    return dot(add(point, camera.eye, -1), camera.forward)


@cache
def _water_marks() -> tuple[tuple[Point3, Point3, float], ...]:
    marks = []
    for i in range(106):
        z = 128 + 677 * noise(113 * i + 30)
        side = -1 if i % 4 else 1
        edge = land_left(z) if side < 0 else land_right(z)
        x = edge + side * (8 + 245 * noise(79 * i + 44) ** 1.9)
        marks.append(
            (
                (x, SEA_Y, z),
                (3 + 18 * noise(17 * i + 7), 0, 1.8 * sin(i)),
                0.17 + 0.24 * noise(93 * i + 2),
            )
        )
    return tuple(marks)


def _ledge(p: CityPen, name: str, a: Point3, b: Point3, inland_a: Point3, inland_b: Point3) -> None:
    mist = fog(_depth(p.view, mix(a, b, 0.5)), 320)
    # The foot of the ledge stays at sea level even while the city starts to bend.
    c = (a[0], SEA_Y + 0.23, a[2])
    d = (b[0], SEA_Y + 0.23, b[2])
    p.face(f"{name}/wall", (a, b, d, c), 0.047 + 0.072 * mist)
    p.line(f"{name}/rim", a, b, 3.45, 0.91 * mist)
    for label, drop, width, ink in (("upper", -3.8, 2.25, 0.47), ("lower", -6.8, 1.53, 0.31)):
        shift = (0, drop, 0)
        p.line(f"{name}/{label}", add(a, shift), add(b, shift), width, ink * mist)
    p.line(f"{name}/foot", c, d, 3.1, 0.77 * mist)
    p.line(f"{name}/inland", inland_a, inland_b, 1.65, 0.38 * mist)


def coast(p: CityPen, t: float, terrain: Terrain) -> None:
    """Paint the coastal backdrop with the caller's depth-disabled pen and faded alpha."""
    cam = p.view
    fx, _, fz = cam.forward
    _, y, z = view_point(cam, add(cam.eye, (fx, 0, fz), 500))
    if z > 1:
        p.frame.glow("coast/horizon", 640, 360 - y * cam.focal / z, 620, opacity=0.074 * p.alpha)

    land = terrain.land
    for i, ((x, y, z), drift, light) in enumerate(_water_marks()):
        a = land(x, y, z)
        p.line(f"coast/water/{i}", a, add(a, drift), 1.7, light * fog(_depth(cam, a), 290))

    rows = tuple((z, land_left(z), land_right(z)) for z in range(757, 210, -7))
    for (z, left, right), (next_z, next_left, next_right) in pairwise(rows):
        a, b = land(left, BASE_Y, z), land(right, BASE_Y, z)
        c, d = land(next_right, BASE_Y, next_z), land(next_left, BASE_Y, next_z)
        tone = 0.084 + 0.058 * fog(_depth(cam, mix(a, b, 0.5)), 310)
        p.face(f"coast/shelf/{z}", (a, b, c, d), tone)

    for side, label, column in ((-1, "left", 1), (1, "right", 2)):
        bank = abs(rows[-1][column])
        for row, next_row in pairwise(rows):
            z, x = row[0], row[column]
            next_z, next_x = next_row[0], next_row[column]
            _ledge(
                p,
                f"coast/{label}/{z}",
                land(x, BASE_Y, z),
                land(next_x, BASE_Y, next_z),
                land(x - side * 4.8, BASE_Y + 0.15, z),
                land(next_x - side * 4.8, BASE_Y + 0.15, next_z),
            )

        for x in range(0, ceil(bank), 7):
            # The last step ends at the side shore's x at z = 211.
            front_x, back_x = side * x, side * min(bank, x + 7)
            az, bz = shore_z(front_x), shore_z(back_x)
            az += (211 - az) * ease(bank - 27, bank, x)
            bz += (211 - bz) * ease(bank - 27, bank, abs(back_x))
            start, end = land(front_x, BASE_Y, az), land(back_x, BASE_Y, bz)
            name = f"coast/front/{label}/{x}"
            if (az + bz) * 0.5 < 211:
                p.face(
                    f"{name}/shelf",
                    (start, end, land(back_x, BASE_Y, 211), land(front_x, BASE_Y, 211)),
                    0.116,
                )
            _ledge(
                p,
                name,
                start,
                end,
                land(front_x, BASE_Y + 0.10, az + 4),
                land(back_x, BASE_Y + 0.10, bz + 4),
            )


def _height(z: float) -> float:
    return DECK_Y + (BASE_Y - DECK_Y) * ease(223, 250, z)


def _cable(z: float, u: float, side: int) -> Point3:
    sag = 2 * u - 1
    return side * 5.72, DECK_Y + (1.9 + 15.6 * sag * sag), z


def _charges(
    t: float, hits: tuple[int, ...]
) -> tuple[tuple[float, float, float, float, float], ...]:
    if t >= _CHARGE_END:
        return ()
    pulses = []
    recent = bisect_right(hits, t)
    for note in reversed(hits[:recent]):
        age = t - note
        if age > 3450:
            break
        offset = note - _CHARGE_ORIGIN
        downbeat = offset % 1875 == 0
        if not downbeat and age > 1400:
            continue
        peak = max(-19.0, offset * 0.016 + 3) + age * (0.088 if downbeat else 0.046)
        decay = exp(-age / (1300 if downbeat else 670))
        pulses.append((peak, 2.6 + age * 0.003, decay, ease(0, 54, age), fmod(offset * 0.004, 1.0)))
    return tuple(pulses)


def _bridge_deck(p: CityPen, t: float, score: FirstPeak) -> None:
    z: float
    next_z: float
    for z in range(_BRIDGE_END, _BRIDGE_START, -5):
        y = _height(z)
        depth = _depth(p.view, (0, y, z))
        if depth < -12:
            continue
        next_z = z - 5
        next_y = _height(next_z)
        grade = 0.075 + 0.062 * fog(depth, 177)
        name = f"bridge/deck/{z}"
        p.face(name, ((-5, y, z), (5, y, z), (5, next_y, next_z), (-5, next_y, next_z)), grade)
        # The paint shares the road plane and wins by a small depth bias.
        for side, label in ((-1, "left"), (1, "right")):
            outer, inner = side * 5, side * 4.3
            p.face(
                f"{name}/{label}",
                ((outer, y, z), (inner, y, z), (inner, next_y, next_z), (outer, next_y, next_z)),
                grade + 0.079,
                depth_bias=0.008,
            )

    pulses = _charges(t, score.charges)
    for i in range(int((_BRIDGE_END - _BRIDGE_START) / _TIE_SPACING)):
        z = _BRIDGE_START + _TIE_SPACING * i
        y = _height(z)
        depth = _depth(p.view, (0, y, z))
        if depth < -11:
            continue
        next_z = z + _TIE_SPACING
        next_y = _height(next_z)
        mist = fog(depth, 170)
        charge, phase = 0.0, 0.0
        for peak, spread, decay, onset, side_phase in pulses:
            front = exp(-abs(z - peak) / spread) * decay * onset
            if front > charge:
                charge, phase = front, side_phase

        name = f"bridge/tie/{i}"
        if charge > 0.18:
            end_z = z + 0.15 + 0.48 * charge
            end_y = _height(end_z)
            p.face(
                f"{name}/charge",
                ((-4.71, y, z), (4.71, y, z), (4.71, end_y, end_z), (-4.71, end_y, end_z)),
                0.125 + 0.66 * charge * mist,
                depth_bias=0.016,
            )
        p.line(name, (-4.72, y, z), (4.72, y, z), 2.25, (0.39 + 0.61 * charge) * mist)
        if charge > 0.16:
            x = 7.8 * phase - 3.9
            p.line(
                f"{name}/flash",
                (x - 1.25, y + 0.025, z),
                (x + 1.25, y + 0.025, z),
                5.1,
                0.97 * charge * mist,
            )

        for side, label in ((-1, "left"), (1, "right")):
            edge = f"{name}/{label}"
            x, inner = side * 5, side * 4.33
            p.line(
                f"{edge}/edge", (x, y, z), (x, next_y, next_z), 3.8, (0.81 + 0.19 * charge) * mist
            )
            p.line(
                f"{edge}/rail",
                (x, y + 0.79, z),
                (x, next_y + 0.79, next_z),
                2.32,
                (0.64 + 0.36 * charge) * mist,
            )
            p.line(
                f"{edge}/paint",
                (inner, y + 0.035, z),
                (inner, next_y + 0.035, next_z),
                1.75,
                0.49 * mist,
            )
            if i % 2 == 0:
                p.line(f"{edge}/post", (x, y, z), (x, y + 0.79, z), 2.1, 0.56 * mist)
                p.line(
                    f"{edge}/beam", (x, y - 0.88, z), (x, next_y - 0.88, next_z), 2.06, 0.42 * mist
                )
                p.line(f"{edge}/brace", (x, y - 0.88, z), (x, next_y, next_z), 1.45, 0.33 * mist)


def _polyline(
    p: CityPen, name: str, points: tuple[Point3, ...], width: float, opacity: float
) -> None:
    for i, (a, b) in enumerate(pairwise(points)):
        p.line(f"{name}/{i}", a, b, width, opacity)


def _bridge_towers(p: CityPen) -> None:
    for k in range(5):
        z = -43 + _SPAN * k
        depth = _depth(p.view, (0, 0, z))
        if depth < -24:
            continue
        mist = fog(depth, 185)
        back = z + 2.15
        name = f"bridge/tower/{k}"
        for side, label in ((-1, "left"), (1, "right")):
            leg = f"{name}/{label}"
            crown = _cable(z, 0, side)
            x, crown_y, _ = crown
            outer = side * 7.25
            foot, shoulder = (outer, SEA_Y, z), (outer, 11.9, z)
            back_foot, back_shoulder = (outer, SEA_Y, back), (outer, 11.9, back)
            p.face(f"{leg}/front", (foot, (x, SEA_Y, z), crown, shoulder), 0.19 * mist + 0.055)
            p.face(f"{leg}/side", (foot, back_foot, back_shoulder, shoulder), 0.095 * mist + 0.04)
            _polyline(
                p, f"{leg}/front", (foot, shoulder, crown, (x, DECK_Y - 6, z)), 4.75, 0.91 * mist
            )
            _polyline(
                p,
                f"{leg}/back",
                (back_foot, back_shoulder, (x, crown_y, back), (x, DECK_Y - 6, back)),
                3.12,
                0.63 * mist,
            )
            for j, y in enumerate((DECK_Y - 6, DECK_Y, 3.8, 11.9, crown_y)):
                across = x if y == crown_y else outer
                p.line(f"{leg}/crossbar/{j}", (across, y, z), (across, y, back), 2, 0.38 * mist)
            p.line(f"{leg}/deck", (side * 5, DECK_Y, z), (outer, DECK_Y, z), 3.15, 0.71 * mist)
            p.line(
                f"{leg}/foot",
                (outer, SEA_Y + 0.35, z),
                (side * 10, SEA_Y + 0.35, z),
                4,
                0.61 * mist,
            )

        for label, at in (("front", z), ("back", back)):
            _polyline(
                p,
                f"{name}/arch/{label}",
                ((-7.25, 9.7, at), (-4.8, 13.1, at), (4.8, 13.1, at), (7.25, 9.7, at)),
                4.15,
                0.77 * mist,
            )
            p.line(f"{name}/beam/{label}", (-6.2, 11.1, at), (6.2, 11.1, at), 2.25, 0.55 * mist)


def _bridge_cables(p: CityPen) -> None:
    for k in range(4):
        base = -43 + _SPAN * k
        if _depth(p.view, (0, 0, base + _SPAN)) < -16:
            continue
        for side, label in ((-1, "left"), (1, "right")):
            a = _cable(base, 0, side)
            for j in range(1, 25):
                u = j / 24
                z = base + _SPAN * u
                b = _cable(z, u, side)
                mist = fog(_depth(p.view, b), 185)
                name = f"bridge/cable/{k}/{label}/{j}"
                p.line(name, a, b, 3.6, 0.86 * mist)
                if j % 2 == 0 and j < 24:
                    x, y = side * 5, _height(z)
                    p.line(f"{name}/hanger", b, (x, y, z), 1.95, 0.62 * mist)
                    p.line(f"{name}/slant", b, (x, y, z + 0.64), 0.82, 0.15 * mist)
                    if mist > 0.53:
                        p.point(f"{name}/anchor", (x, y + 0.11, z), 0.87, 0.26 * mist)
                a = b


def bridge(p: CityPen, t: float, score: FirstPeak) -> None:
    """Draw the depth-tested deck, charged ties, towers and suspension cables."""
    _bridge_deck(p, t, score)
    _bridge_towers(p)
    _bridge_cables(p)


def _figure(
    p: FigurePen,
    t: float,
    name: str,
    center: Point3,
    radius: float,
    phase: float,
    times: tuple[int, ...],
    order: tuple[int, ...],
    reach: tuple[float, ...],
) -> None:
    life = 1 - ease(times[-1] + 245, times[-1] + 460, t)
    if t < times[0] or life <= 0:
        return
    angles = tuple(tau * step / len(times) for step in order)
    nodes = tuple(
        add(center, polar(radius * r, phase - angle, 0.6 * sin(angle)))
        for r, angle in zip(reach, angles, strict=True)
    )
    for j in range(bisect_right(times, t)):
        age = t - times[j]
        a, b = nodes[j], nodes[(j + 1) % len(nodes)]
        tip = mix(a, b, ease(0, 245, age))
        light = life * (0.70 + 0.3 * exp(-age / 310))
        edge = f"{name}/{j}"
        p.line(f"{edge}/wash", a, tip, 9.1, 0.24 * light)
        p.line(f"{edge}/core", a, tip, 4.1, 0.96 * light)
        p.star(f"{edge}/node", a, 4.8, light)
        if age < 245:
            p.point(f"{edge}/tip", tip, 2.4, 0.95 * light, halo=17)


def figures(p: FigurePen, t: float, score: FirstPeak) -> None:
    """Trace the star and triangle over the bridge after the depth-tested details flush.

    Pass a depth-disabled pen so both figures draw over the city depth pass.
    """
    _figure(
        p,
        t,
        "bridge/figure/star",
        (0, 4.2, 106),
        11.4,
        pi / 2,
        score.star.times,
        score.star.order,
        score.star.reach,
    )
    _figure(
        p,
        t,
        "bridge/figure/triangle",
        (0, 3.9, 126),
        10.7,
        -pi / 2,
        score.triangle.times,
        score.triangle.order,
        score.triangle.reach,
    )


@cache
def _high_lights() -> tuple[tuple[Point3, float], ...]:
    return tuple(
        (
            (
                -195 + 405 * noise(i * 31 + 7),
                20 + 103 * noise(i * 71 + 8),
                150 + 500 * noise(i * 23 + 9),
            ),
            1.8 + 1.75 * noise(i * 99 + 8),
        )
        for i in range(37)
    )


@cache
def _low_lights() -> tuple[tuple[Point3, float], ...]:
    lights = []
    for i in range(140):
        z = -20 + 696 * noise(i * 59 + 91)
        coverage = ease(124, 360, z)
        x = (noise(71 * i + 7) - 0.5) * (17 + 165 * coverage)
        y = -5 + noise(31 * i + 1) * (19 + 53 * coverage)
        lights.append(((x, y, z), 0.46 + 0.70 * noise(21 * i + 78)))
    return tuple(lights)


def air(p: CityPen, t: float) -> None:
    """Draw the distant sparks and the drifting lights near the camera."""
    for i, (a, radius) in enumerate(_high_lights()):
        fade = 1 - ease(119500 + 470 * i, 124100 + 530 * i, t)
        if fade > 0 and in_view(p.view, a, 1):
            p.point(f"city/air/high/{i}", a, radius, 0.56 * fade, halo=4.2)

    lift = ease(139000, 147000, t)
    seconds = (t - _CHARGE_ORIGIN) * 0.001
    for i, ((x, y, z), radius) in enumerate(_low_lights()):
        a = (
            x + 0.5 * sin(i + seconds * 0.28),
            y + 0.8 * sin(i * 2 + seconds * 0.31),
            z + 0.75 * cos(i * 0.8 + seconds * 0.18),
        )
        depth = _depth(p.view, a)
        if 1 <= depth <= 136 and in_view(p.view, a, 1.1):
            light = ease(1, 7, depth) * (1 - ease(52, 136, depth)) * (1 - 0.87 * lift)
            p.point(f"city/air/low/{i}", a, radius, light * 0.32, halo=6.1)


@lru_cache(maxsize=1)
def _ground_rows(terrain: Terrain) -> tuple[tuple[tuple[Point3, ...], Point3, Point3], ...]:
    # From 141627 ms onward the chart is fully curled, even as the camera moves.
    # Cache only the most recent terrain to bound memory during the approach.
    land = terrain.land
    rows = []
    for k in range(25):
        z = 222 + 18 * k
        extent = 148 + (211 - 148) * sin(k * pi / 24)
        contour = tuple(land((2 * (i / 80) - 1) * extent, BASE_Y, z) for i in range(81))
        rows.append((contour, land(extent, BASE_Y - 3, z), land(-extent, BASE_Y - 3, z)))
    return tuple(rows)


def ground(p: CityPen, t: float, terrain: Terrain) -> None:
    """Draw the curled city's 25 cross-street contours and their end drops."""
    if terrain.curvature <= 0:
        return
    weight = terrain.curvature * 71
    contour_ink, end_ink = weight * 0.48, 0.65 * weight
    for k, (contour, right_foot, left_foot) in enumerate(_ground_rows(terrain)):
        name = f"city/ground/{k}"
        for i, (a, b) in enumerate(pairwise(contour), 1):
            p.line(f"{name}/{i}", a, b, 2.1, contour_ink)
        p.line(f"{name}/right", contour[-1], right_foot, 3.8, end_ink)
        p.line(f"{name}/left", contour[0], left_foot, 3.8, end_ink)
