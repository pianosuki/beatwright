"""The city district and its descending lights.

The pen receives unscaled world geometry. The scene owns flush timing so the
district can share depth with the bridge, and street kicks can follow bloom.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import cache
from math import cos, dist, exp, pi, sin
from typing import TYPE_CHECKING, Self

from .brush import noise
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
    last_glint,
    view_point,
)
from .illumination import DrumPhase
from .space import add, dot, ease, mix, roll, yaw
from .streets import kicks as kicks
from .streets import streets

if TYPE_CHECKING:
    from geomotif.spatial import Point3

    from .citypen import CityPen

type Quad = tuple[Point3, Point3, Point3, Point3]

_CAP_LEVEL = 0.955
_SEED_GROWTH = 0.14
_BEND_END = 147500
# High voice attack times in song milliseconds.
_HIGH_VOICE = (142627, 142978, 143330, 143681, 144033)


@dataclass(frozen=True, slots=True)
class _Tower:
    id: int
    x: float
    z: float
    width: float
    depth: float
    height: float
    style: float
    seed: float


@cache
def _tower(col: int, row: int) -> _Tower:
    address = (row + 1) * 29 + col + 13
    seed = 17 * address
    x = BLOCK * col + 2.5 * (noise(seed + 9) - 0.5)
    z = FIRST_ROW + BLOCK * row + 2.4 * (noise(seed + 3) - 0.5)
    terrace = ease(0, 8, row)
    height = (11 + 47 * noise(seed + 5) ** 1.55) * (0.77 + 0.34 * terrace)
    if abs(col) == 1:
        height *= 0.85 + 0.38 * terrace
    if (col, row) in ((2, 8), (-2, 10), (1, 13)):
        height += 29
    return _Tower(
        address,
        x,
        z,
        5.4 + 2.6 * noise(seed + 2),
        5.2 + 2.8 * noise(seed + 1),
        height,
        noise(seed + 77),
        noise(seed + 4),
    )


def _tower_plan() -> tuple[_Tower, ...]:
    towers = []
    for row in range(22):
        for col in range(-11, 12):
            if col == 0 or (row == 9 and abs(col) < 3) or (col % 4 == 0 and row % 5 == 2):
                continue
            b = _tower(col, row)
            if b.x - b.width - 4 >= land_left(b.z) and b.x + b.width + 4 <= land_right(b.z):
                towers.append(b)
    return tuple(towers)


_TOWERS = _tower_plan()


@dataclass(frozen=True, slots=True)
class _Canopy:
    anchor: Point3
    drift: Point3
    separation: float
    roll_angle: float
    yaw_angle: float

    def carry_ring(self: Self, ring: Quad) -> Quad:
        a, b, c, d = ring
        return self.carry(a), self.carry(b), self.carry(c), self.carry(d)

    def carry(self: Self, point: Point3) -> Point3:
        return add(
            add(self.anchor, self.drift),
            roll(yaw(add(point, self.anchor, -1), self.yaw_angle), self.roll_angle),
        )


@dataclass(frozen=True, slots=True)
class _TowerPose:
    tower: _Tower
    terrain: Terrain
    growth: float
    bend: float

    @classmethod
    def at(cls: type[Self], b: _Tower, t: float, terrain: Terrain) -> Self:
        start = 113800 + (b.z - FIRST_ROW) * 28 + abs(b.x) * 10 + 1700 * b.seed
        growth = _SEED_GROWTH + 0.86 * ease(start, start + 3900, t)
        bend = (
            ease(126500, _BEND_END, t)
            * (0.16 + 0.84 * ease(328, 539, b.z))
            * (0.47 + 0.53 * b.style)
        )
        return cls(b, terrain, growth, bend)

    def is_static(self: Self, t: float) -> bool:
        """Identify the chart poses that can recur without retaining animated poses."""
        if type(self.terrain) is not Terrain:
            return False
        curve = self.terrain.curvature
        return (curve == 0 and self.bend == 0 and self.growth in (_SEED_GROWTH, 1.0)) or (
            curve == FULL_CURVATURE and t >= _BEND_END and self.growth == 1.0
        )

    def _sweep(self: Self, y: float) -> tuple[float, float, float]:
        b = self.tower
        level = y / b.height
        arch = level * level
        sweep = self.bend * arch * (7 + 12 * b.seed)
        theta = self.bend * arch * (1 + 1.4 * b.style) * (1 if b.id % 2 else -1)
        return sweep * cos(7 * b.style), sweep * sin(7 * b.style), theta

    def center(self: Self, y: float) -> Point3:
        b = self.tower
        x, z, _ = self._sweep(y)
        return self.terrain.land(b.x + x, BASE_Y + y * self.growth, b.z + z)

    def ring(self: Self, y: float, w: float, d: float) -> Quad:
        b = self.tower
        x, z, theta = self._sweep(y)
        height = BASE_Y + y * self.growth
        land = self.terrain.land
        # Opposite corners of a centered rectangle rotate to opposite vectors.
        a = yaw((w, 0, d), theta)
        c = yaw((w, 0, -d), theta)
        return (
            land(b.x - a[0] + x, height, b.z - a[2] + z),
            land(b.x + c[0] + x, height, b.z + c[2] + z),
            land(b.x + a[0] + x, height, b.z + a[2] + z),
            land(b.x - c[0] + x, height, b.z - c[2] + z),
        )

    def canopy(self: Self, t: float) -> _Canopy:
        b = self.tower
        anchor = self.center(b.height * _CAP_LEVEL)
        begin = 136700 + 2650 * b.seed + 10 * abs(b.x - 4)
        rise = ease(begin, begin + 5500, t) if b.style > 0.70 and b.z > 445 else 0.0
        side = 1 if b.id % 2 else -1
        wave = sin((t - begin) * 0.00081 + 5 * b.seed)
        return _Canopy(
            anchor,
            (
                side * rise * (1.4 + 4.7 * b.seed),
                rise * (2.2 + 1.25 * wave),
                rise * (3.4 * sin(7 * b.style) + 1.1 * wave),
            ),
            rise * b.height * (0.18 + 0.11 * b.seed),
            rise * side * (0.23 + 0.13 * wave),
            rise * side * (0.27 + 0.37 * b.seed),
        )


@dataclass(frozen=True, slots=True)
class _Descent:
    launch: int
    arrival: int
    col: int
    row: int
    sky: Point3


_DESCENTS = (
    _Descent(110961, 118440, -2, 0, (-43, 19, 151)),
    _Descent(116550, 122100, 3, 3, (59, 31, 253)),
    _Descent(118950, 125160, 1, 5, (21, 35, 288)),
    _Descent(121450, 127880, -2, 7, (-52, 39, 350)),
    _Descent(123250, 129620, 3, 8, (98, 46, 373)),
    _Descent(125880, 132540, -1, 10, (-26, 50, 415)),
    _Descent(127250, 134830, 2, 11, (72, 58, 462)),
    _Descent(129720, 137790, -3, 12, (-91, 69, 516)),
    _Descent(132750, 140070, 3, 13, (103, 78, 530)),
    _Descent(_HIGH_VOICE[0] - 3600, _HIGH_VOICE[0] + 930, -4, 14, (-68, 122, 590)),
    _Descent(_HIGH_VOICE[1] - 3450, _HIGH_VOICE[1] + 1040, 3, 15, (125, 132, 621)),
    _Descent(_HIGH_VOICE[2] - 3300, _HIGH_VOICE[2] + 1170, -2, 17, (-27, 140, 656)),
    _Descent(_HIGH_VOICE[3] - 3150, _HIGH_VOICE[3] + 1280, 4, 18, (130, 148, 673)),
)
_RECEIVERS = frozenset(_tower(d.col, d.row).id for d in _DESCENTS)


@dataclass(frozen=True, slots=True)
class _Light:
    at: Point3
    received: float


def _trail(p: CityPen, t: float, d: _Descent, roof: Point3, index: int, light: float) -> None:
    name = f"district_descent_{index}"
    dx, dz = 5 * cos(index * 2), 8 * sin(index * 2)

    def path(time: float) -> Point3:
        s = ease(d.launch, d.arrival, time)
        return add(mix(d.sky, roof, s), (dx, 6, dz), sin(pi * s))

    head = path(t)
    mist = fog(view_point(p.view, head)[2], 330)
    light *= (0.64 + 0.36 * ease(d.launch, d.arrival, t)) * (0.55 + 0.45 * mist)
    a = head
    for j in range(6):
        tip = path(t - 38 * (j + 1))
        if dist(a, tip) > 0.01:
            p.line(f"{name}_trail_{j}", a, tip, 2.7 - j * 0.34, light * (0.69 - 0.095 * j))
        a = tip
    p.star(f"{name}_head", head, 6.1, light)


def _falling(p: CityPen, t: float, terrain: Terrain) -> dict[int, _Light]:
    lights = {}
    for index, d in enumerate(_DESCENTS, start=1):
        life = ease(d.launch - 1400, d.launch - 350, t)
        captured = ease(d.arrival - 26, d.arrival + 220, t)
        if life <= 0 and captured == 0:
            continue
        b = _tower(d.col, d.row)
        cap = _TowerPose.at(b, t, terrain).canopy(t)
        roof = add(cap.anchor, cap.drift)
        if captured > 0:
            received = captured * (0.54 + 0.46 * exp(-max(0.0, t - d.arrival) / 1030))
            lights[b.id] = _Light(roof, received)
        if life > 0 and captured < 0.999:
            _trail(p, t, d, roof, index, life * (1 - captured))
    return lights


def suspended(p: CityPen, t: float) -> None:
    """Queue the last high-voice lamp, including its approach to the glint."""
    start = _HIGH_VOICE[4]
    glow = ease(start - 1200, start + 130, t)
    if glow <= 0:
        return
    u = ease(start - 570, start + 2560, t)
    sky = (11, 148, 607)
    dest = last_glint(t)
    at = add(mix(sky, dest, u), (-7 * sin(pi * u), 0, 0))
    if u < 1:
        tail = mix(sky, dest, ease(start - 570, start + 2560, t - 180))
        p.line("district_suspended_tail", at, tail, 3.4, 0.66 * glow * (1 - u))
    p.star("district_suspended_star", at, 15.4 + 3.1 * exp(-abs(t - start) / 470), 0.98 * glow)
    p.point("district_suspended_core", at, 4.2, 0.72 * glow, 34)


@dataclass(frozen=True, slots=True)
class _Rings:
    foot: Quad
    plinth: Quad
    step: Quad
    body: Quad
    recess: Quad
    upper: Quad
    roof: Quad
    soffit: Quad

    @classmethod
    def at(cls: type[Self], pose: _TowerPose, cap: _Canopy | None = None) -> Self:
        b = pose.tower
        w, d = b.width, b.depth
        crown = b.height * _CAP_LEVEL
        shoulder = b.height * (0.54 + 0.14 * b.style)
        waist = b.height * (0.13 + 0.08 * b.seed)
        top_w = w * (0.30 + 0.16 * b.style)
        top_d = d * (0.36 + 0.15 * b.seed)
        ring = pose.ring
        separation = cap.separation if cap is not None else 0.0
        upper = ring(crown - separation, top_w, top_d)
        roof = soffit = upper
        if cap is not None and separation > 0:
            roof = cap.carry_ring(ring(crown, top_w, top_d))
            soffit = cap.carry_ring(ring(crown - min(separation * 0.43, 2.6), top_w, top_d))
        return cls(
            ring(0, w, d),
            ring(waist, w, d),
            ring(waist, w * 0.79, d * 0.82),
            ring(shoulder, w * 0.79, d * 0.82),
            ring(shoulder, top_w, top_d),
            upper,
            roof,
            soffit,
        )

    @classmethod
    @cache
    def static(cls: type[Self], pose: _TowerPose) -> Self:
        """Reuse immutable rings for an attached canopy at a static tower pose."""
        return cls.at(pose)


def _wall(lower: Quad, upper: Quad, i: int, j: int) -> Quad:
    return lower[i], lower[j], upper[j], upper[i]


def _panel_line(
    p: CityPen,
    name: str,
    wall: Quad,
    u0: float,
    v0: float,
    u1: float,
    v1: float,
    width: float,
    ink: float,
) -> None:
    # A warped quad uses triangles ABC and ACD. Trim must change slope at AC.
    a, b, c, d = wall

    def at(u: float, v: float) -> Point3:
        if v < u:
            return add(add(a, add(b, a, -1), u - v), add(c, a, -1), v)
        return add(add(a, add(d, a, -1), v - u), add(c, a, -1), u)

    start, end = at(u0, v0), at(u1, v1)
    if (u0 - v0) * (u1 - v1) < 0:
        cut = (u0 - v0) / (u0 - v0 - u1 + v1)
        hinge = mix(a, c, u0 + (u1 - u0) * cut)
        p.line(name, start, hinge, width, ink)
        p.line(f"{name}_2", hinge, end, width, ink)
    else:
        p.line(name, start, end, width, ink)


@dataclass(frozen=True, slots=True)
class _TowerLight:
    mist: float
    charge: float
    rail: float
    cap: float
    plinth: float
    travel: float

    @property
    def illumination(self: Self) -> float:
        return (0.45 + 0.55 * self.charge) * self.mist

    @property
    def tone(self: Self) -> float:
        return self.mist * (0.84 + 0.16 * self.charge)


def _rim_light(p: CityPen, name: str, b: _Tower, r: _Rings, light: _TowerLight) -> None:
    if light.rail + light.cap + light.plinth <= 0.006:
        return
    ray = 0.52 + 0.48 * light.mist
    for i in range(4):
        j = (i + 1) % 4
        side = f"{name}_side_{i}"
        # The source issues this zero-ink kick outline in split mode.
        p.line(f"{side}_kick", r.step[i], r.step[j], 6.5, 0.0)
        p.line(f"{side}_plinth_light", r.plinth[i], r.plinth[j], 4.2, light.plinth * ray)
        if light.rail > 0.01:
            v = light.travel
            ink = ray * light.rail
            _panel_line(p, f"{side}_chase", _wall(r.step, r.body, i, j), 0, v, 1, v, 7.2, ink)
            p.line(f"{side}_rail_post", r.step[i], r.body[i], 4.2, ink * 0.87)
            p.line(f"{side}_rail_edge", r.body[i], r.body[j], 5.8, ink)
        if light.cap > 0.01:
            ink = light.cap * ray
            p.line(f"{side}_cap_post", r.recess[i], r.upper[i], 4.6, ink)
            p.line(f"{side}_cap_roof", r.roof[i], r.roof[j], 8.5, ink)
            p.line(f"{side}_cap_edge", r.upper[i], r.upper[j], 6.0, ink)
    if light.cap > 0.015:
        corner = r.roof[b.id % 4]
        p.point(f"{name}_cap_point", corner, 5.5, light.cap * ray, 61)
        if b.id % 5 == 1:
            p.star(f"{name}_cap_star", corner, 5.4, light.cap * ray)


def _faces(p: CityPen, name: str, r: _Rings, light: _TowerLight, floating: float) -> None:
    illumination = light.illumination
    plinth = light.plinth * light.mist
    for i in range(4):
        j = (i + 1) % 4
        side = f"{name}_side_{i}"
        lit = (0.26 if i < 2 else 0.088) * illumination
        p.face(f"{side}_plinth", _wall(r.foot, r.plinth, i, j), 0.056 + lit + 0.22 * plinth)
        p.face(
            f"{side}_step",
            _wall(r.plinth, r.step, i, j),
            0.083 + 0.29 * illumination + 0.31 * plinth,
        )
        p.face(
            f"{side}_body",
            _wall(r.step, r.body, i, j),
            0.050 + lit + 0.085 * light.rail * light.mist,
        )
        p.face(
            f"{side}_shoulder",
            _wall(r.body, r.recess, i, j),
            0.083 + 0.29 * illumination + 0.33 * light.rail,
        )
        upper = (0.29 if i < 2 else 0.124) * illumination
        p.face(f"{side}_upper", _wall(r.recess, r.upper, i, j), 0.061 + upper + 0.13 * light.cap)
        if floating > 0:
            p.face(f"{side}_canopy", _wall(r.roof, r.soffit, i, j), 0.074 + 0.29 * illumination)
    p.face(f"{name}_base", r.foot, 0.056 + 0.088 * illumination)
    upper, canopy = 0.098 + 0.31 * illumination, 0.086 + 0.33 * illumination
    cap = 0.49 * light.cap
    p.face(f"{name}_upper_deck", r.upper, upper + cap)
    if floating > 0:
        p.face(f"{name}_canopy_roof", r.roof, upper + (canopy - upper) * floating + cap)
        p.face(f"{name}_canopy_soffit", r.soffit, canopy)


def _trim(
    p: CityPen,
    name: str,
    pose: _TowerPose,
    r: _Rings,
    light: _TowerLight,
    depth: float,
    floating: float,
) -> None:
    b = pose.tower
    tone = light.tone
    close_weight = 1 - ease(64, 113, depth)
    middle_weight = 1 - ease(134, 199, depth)
    contour = 1 - ease(245, 365, depth)
    close = close_weight > 0.002
    middle = middle_weight > 0.002
    for i in range(4):
        j = (i + 1) % 4
        side = f"{name}_side_{i}"
        if middle:
            p.line(f"{side}_plinth_post", r.foot[i], r.plinth[i], 3.35, 0.82 * tone * middle_weight)
        if contour > 0.01:
            p.line(f"{side}_body_post", r.step[i], r.body[i], 3.63, 0.94 * tone * contour)
            p.line(f"{side}_upper_post", r.recess[i], r.upper[i], 3.22, 0.94 * tone * contour)
        if middle:
            p.line(
                f"{side}_plinth_edge", r.plinth[i], r.plinth[j], 2.72, 0.78 * tone * middle_weight
            )
        p.line(f"{side}_body_edge", r.body[i], r.body[j], 3.43, 0.92 * tone)
        p.line(f"{side}_upper_edge", r.upper[i], r.upper[j], 3.3, 0.99 * tone)
        if floating > 0:
            p.line(f"{side}_roof_edge", r.roof[i], r.roof[j], 3.32, 0.98 * tone * floating)
            if middle:
                p.line(
                    f"{side}_soffit_edge",
                    r.soffit[i],
                    r.soffit[j],
                    2.23,
                    0.71 * tone * middle_weight * floating,
                )
        if not middle:
            continue
        wall = _wall(r.step, r.body, i, j)
        if close:
            ink = 0.65 * tone * close_weight
            p.line(f"{side}_foot_edge", r.foot[i], r.foot[j], 2.66, ink)
            for bar, k in enumerate((0.12, 0.22, 0.78, 0.88)):
                _panel_line(p, f"{side}_bar_{bar}", wall, k, 0, k, 1, 2.12, ink)
        for course in range(1, 6):
            v = course / 6
            detail = middle_weight if course % 2 == 0 else close_weight
            if detail < 0.002:
                continue
            ink = 0.49 + 0.49 * light.charge * (0.32 + 0.68 * v) * (0.77 + 0.23 * light.rail)
            _panel_line(
                p, f"{side}_course_{course}", wall, 0.19, v, 0.81, v, 2.13, ink * tone * detail
            )
            if close and light.charge > 0.10 and course % 2 == 0:
                slot = 0.32 + 0.24 * noise(b.id + course)
                ink = 0.94 * light.charge * light.mist * close_weight
                _panel_line(p, f"{side}_slot_{course}", wall, slot, v, slot + 0.11, v, 3.08, ink)
        if b.style > 0.48:
            ink = (0.46 + 0.50 * light.charge) * tone * middle_weight
            _panel_line(
                p, f"{side}_upper_bar", _wall(r.recess, r.upper, i, j), 0.33, 0, 0.33, 1, 2.03, ink
            )

    attached = 1 - floating
    receiver = b.id in _RECEIVERS
    if attached > 0 and ((b.style > 0.67 and middle) or receiver):
        base = pose.center(b.height * _CAP_LEVEL)
        tip = pose.center(b.height * 1.095)
        p.line(
            f"{name}_spire",
            base,
            tip,
            2.54,
            0.87 * tone * (1 if receiver else middle_weight) * attached,
        )
        if b.style > 0.88 and close:
            p.line(
                f"{name}_spire_brace_0", r.roof[0], tip, 1.4, 0.67 * tone * close_weight * attached
            )
            p.line(
                f"{name}_spire_brace_2", r.roof[2], tip, 1.4, 0.67 * tone * close_weight * attached
            )


def _building(
    p: CityPen,
    t: float,
    pose: _TowerPose,
    depth: float,
    mid: Point3,
    lights: dict[int, _Light],
    phase: DrumPhase,
) -> None:
    b = pose.tower
    name = f"district_tower_{b.id}"
    receiver = lights.get(b.id)
    charge = max(
        (light.received * exp(-dist(light.at, mid) / 52) for light in lights.values()), default=0.0
    )
    if receiver is not None:
        charge = max(charge, 0.83 * receiver.received)
    music = phase.voice(b.x, b.z, b.style)
    light = _TowerLight(fog(depth, 290), charge, music.rail, music.cap, music.plinth, music.travel)

    cap = pose.canopy(t)
    if cap.separation == 0 and pose.is_static(t):
        rings = _Rings.static(pose)
    else:
        rings = _Rings.at(pose, cap)
    floating = ease(0, 0.5, cap.separation)
    _rim_light(p, name, b, rings, light)
    _faces(p, name, rings, light, floating)
    _trim(p, name, pose, rings, light, depth, floating)
    if receiver is not None and receiver.received > 0.006:
        fresh = min(1.0, max(0.0, (receiver.received - 0.54) / 0.46))
        p.point(
            f"{name}_received",
            receiver.at,
            4.3,
            (0.69 + 0.31 * fresh) * light.mist,
            26 + 16 * fresh,
        )
        if fresh > 0.2:
            p.star(f"{name}_received_star", receiver.at, 5.2, 0.91 * fresh * light.mist)


def district(p: CityPen, t: float, terrain: Terrain) -> None:
    """Queue descents, streets and solid towers at song time t."""
    lights = _falling(p, t, terrain)
    streets(p, terrain)
    phase = DrumPhase.at(t)
    view = p.view
    for b in _TOWERS:
        pose = _TowerPose.at(b, t, terrain)
        h = b.height * pose.growth
        mid = terrain.land(b.x, BASE_Y + h * 0.5, b.z)
        if in_view(view, mid, h * 0.65 + 33):
            depth = dot(add(mid, view.eye, -1), view.forward)
            _building(p, t, pose, depth, mid, lights, phase)
