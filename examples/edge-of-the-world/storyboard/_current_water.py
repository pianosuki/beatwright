"""Move the pool windings through the river meander and into the meridians."""

from __future__ import annotations

from dataclasses import replace
from math import atan2, exp, fmod, pi, sin
from typing import TYPE_CHECKING, Self

from film import basin, riverbed, wake
from film.brush import noise
from film.outlet import BANKS, CLOSURE, Meridian
from film.score import DUALITY
from film.space import add, ease, film_pose, mix, scale, yaw
from geomotif.spatial import Camera

if TYPE_CHECKING:
    from geomotif.spatial import CameraPose, Point3

    from .project import Plot


_COLLECTOR_JOIN_END = 81000
_WINDINGS = {lane: j for j, lane in enumerate(riverbed.WINDING_RAILS)}
_RIMS = {bank + rim: rim for bank in BANKS for rim in (0, 1)}


def _travel(start: CameraPose, end: CameraPose, u: float) -> CameraPose:
    eye = mix(start.eye, end.eye, u)
    return film_pose(
        Camera(
            eye=eye,
            target=add(eye, mix(start.forward, end.forward, u)),
            up=mix(start.vertical, end.vertical, u),
            focal=start.focal + (end.focal - start.focal) * u,
        )
    )


def _outlet() -> tuple[Point3, float]:
    entrance = film_pose(wake.river(wake.ARRIVAL))
    arrival = film_pose(wake.collector(wake.ARRIVAL))
    turn = atan2(entrance.forward[0], entrance.forward[2]) - atan2(
        arrival.forward[0], arrival.forward[2]
    )
    origin = add(add(entrance.eye, entrance.forward, 7), (0.0, 1.25, 0.0))
    return add(origin, yaw(arrival.eye, turn), -1), turn


_ORIGIN, _TURN = _outlet()


class Water:
    """The river's current, view and curling meridians for one film sample."""

    def __init__(self: Self, t: int) -> None:
        self.t = t
        self.seconds, _, self.z = wake.current(t)
        self.pool_seconds, _, self.dive = basin.pool_motion(t)
        self.unfurl = ease(wake.INLET, riverbed.UNFURLED, t)
        self.curl = ease(wake.OUTLET, CLOSURE, t)
        self.hoops = tuple(Meridian(k, t) for k in range(len(BANKS)))
        self.turn = _TURN if t >= wake.OUTLET else 0.0

        upstream = film_pose(wake.river(t))
        if t >= wake.OUTLET:
            upstream = replace(
                upstream,
                eye=self.approach(upstream.eye),
                forward=yaw(upstream.forward, -self.turn),
                vertical=yaw(upstream.vertical, -self.turn),
                right=yaw(upstream.right, -self.turn),
            )
            self.cam = _travel(
                upstream, film_pose(wake.collector(t)), ease(wake.OUTLET, _COLLECTOR_JOIN_END, t)
            )
        elif t < wake.OPEN:
            pool = film_pose(basin.pool_camera(t))
            pool = replace(pool, eye=add(pool.eye, wake.MOUTH, -1))
            self.cam = _travel(pool, upstream, ease(wake.INLET, wake.OPEN, t))
        else:
            self.cam = upstream
        self.tail = add(scale(upstream.forward, -4.5), (0.0, -2.5, 0.0))

    def approach(self: Self, point: Point3) -> Point3:
        """Convert a river position to collector space once the banks begin to turn."""
        origin = _ORIGIN if self.t >= wake.OUTLET else (0.0, 0.0, 0.0)
        return yaw(add(point, origin, -1), -self.turn)

    def point(self: Self, lane: float, u: float) -> Point3:
        """Sample a rail or reed foot between its banks and along its depth."""
        start = self.approach(riverbed._strand(lane, self.z + 52.5 * u, self.seconds))
        if self.curl == 0:
            return start

        across = abs(lane)
        side = -1 if lane < 0 else 1
        angle = -pi * 0.5 + side * pi * u
        k = 0
        while k < len(BANKS) - 1 and across > BANKS[k] + 1:
            k += 1
        target = self.hoops[k].at(angle)
        if across >= BANKS[k]:
            target = scale(target, 1 + 0.032 * (across - BANKS[k]))
        elif k > 0:
            gap = (across - BANKS[k - 1] - 1) / (BANKS[k] - BANKS[k - 1] - 1)
            target = mix(scale(self.hoops[k - 1].at(angle), 1.032), target, gap)
        else:
            target = mix(self.hoops[0].arc(-1, u), self.hoops[0].arc(1, u), ease(-5, 5, lane))
        curl = self.curl
        blend = curl * curl + (curl * (2 - curl) - curl * curl) * ease(0, 1, u)
        return add(mix(start, target, blend), self.tail, sin(pi * blend) * (1 - u))

    def rail(self: Self, lane: int, winding: int | None, u: float) -> Point3:
        """Unroll a pool winding into its matching water rail."""
        river = self.point(lane, u)
        if winding is None or self.unfurl == 1:
            return river
        pool = riverbed._winding(winding, 1 - u, self.pool_seconds, self.dive)
        return mix(pool, river, self.unfurl)

    def light(self: Self, lane: int, at: float) -> float:
        """Carry the moving highlight over the bed of the river."""
        shine = 0.31 + 0.3 * sin(at * 0.41 - self.seconds + lane / 17 * 4)
        return (0.88 if lane % 8 == 0 else 0.28 + shine * 0.6) * ease(53, 20, at - self.z)


def guide_pose(t: int, river: CameraPose) -> CameraPose:
    """Translate the guide's pool-space blend after constructing its axes."""
    if t >= wake.OPEN:
        return river
    pool = film_pose(basin.pool_camera(t))
    if t >= wake.INLET:
        downstream = film_pose(wake.river(t))
        downstream = replace(downstream, eye=add(downstream.eye, wake.MOUTH))
        pool = _travel(pool, downstream, ease(wake.INLET, wake.OPEN, t))
    return replace(pool, eye=add(pool.eye, wake.MOUTH, -1))


def hoop_gain(t: int) -> float:
    """Fade complete conics in as the paired banks close."""
    return ease(79690, 79960, t)


def channel(plot: Plot, water: Water, *, reed_height: float) -> None:
    """Draw the windings, rails and note-driven reeds through the river flight."""
    t = water.t
    winding_light = 0.46 * ease(basin.STRIKE, 60700, t)
    new_rail = ease(63700, 65900, t)
    sheet = ease(78740, 77400, t)
    hoop_light = ease(wake.OUTLET, 79350, t)
    hoop_fade = 1 - hoop_gain(t)
    pool_motes = ease(wake.OPEN, wake.INLET, t)

    for lane in range(-17, 18):
        winding = _WINDINGS.get(lane)
        base = 10000 + 32 * (lane + 17)
        rim = _RIMS.get(abs(lane))
        gain = (new_rail if winding is None else 1.0) * (sheet if rim is None else hoop_fade)
        if gain <= 0 or (water.unfurl == 0 and winding_light <= 0):
            continue

        rail_width = 2.15 if lane % 8 == 0 else 1.5
        river_width = rail_width
        if rim is not None:
            river_width += ((1.5 if rim else 2.3) - rail_width) * water.curl
        width = 1.55 + (river_width - 1.55) * water.unfurl
        bend = water.unfurl * (1 - water.curl)
        a = water.rail(lane, winding, 0)
        previous = 0.0
        for k in range(1, 21):
            v = k / 20
            u = v + (v * (0.20 + 0.80 * v) - v) * bend
            b = water.rail(lane, winding, u)
            light = water.light(lane, water.z + 26.25 * (previous + u))
            if rim is not None:
                light += ((0.38 if rim else 0.83) - light) * hoop_light
            if winding is not None:
                light = winding_light + (light - winding_light) * water.unfurl
            plot.line(base + k, a, b, width, gain * light)
            a, previous = b, u
        if winding is not None and pool_motes > 0:
            u = fmod(water.pool_seconds * 0.18 + winding / 20 + 1, 1)
            plot.dot(
                base,
                water.rail(lane, winding, 1 - u),
                2.1,
                2 * winding_light * pool_motes * sin(pi * u),
            )

    detail = ease(63300, 65800, t) * ease(78600, 77150, t)
    if detail > 0:
        _reeds(plot, water, detail, reed_height)
        _motes(plot, water, detail)


def _reeds(plot: Plot, water: Water, detail: float, reed_height: float) -> None:
    for j in range(86):
        distance = 1.34 * j - 6 - water.z
        fog = detail * ease(-0.15, 2.2, distance) * ease(51, 14, distance)
        if fog <= 0:
            continue
        base = 12000 + 32 * j
        u = distance / 52.5
        age = water.t - DUALITY.heads[j][0] if j < len(DUALITY.heads) else -1
        attack = ease(0, 36, age) * exp(-age / 460) * ease(1250, 860, age) if age >= 0 else 0.0
        cross_light = min(1.0, (0.42 if j % 4 == 0 else 0.0) + 0.72 * attack)
        if cross_light * fog >= 0.016:
            a = water.point(-17, u)
            for k in range(1, 18):
                b = water.point(2 * k - 17, u)
                plot.line(base + k, a, b, 1.5, fog * cross_light)
                a = b

        reeds = fog * (ease(0.016, 0.16, attack) if j % 2 else 1.0)
        if reeds <= 0:
            continue
        for side in (-1, 1):
            feature = base + (18 if side < 0 else 22)
            foot = water.point(15.47 * side, u)
            top = wake.reed_top(
                foot, j, side, height=reed_height, curl=water.curl, turn=-water.turn
            )
            plot.line(feature, foot, top, 1.95, reeds * (0.31 + 0.62 * attack))
            if j % 4 == 0:
                plot.line(
                    feature + 1,
                    top,
                    add(top, yaw((0.72 * side, 1.0, 0.0), -water.turn)),
                    1.5,
                    0.42 * reeds,
                )
            plot.dot(feature + 2, top, 2.7, reeds * (0.47 + 0.49 * attack))
            if attack > 0:
                plot.star(feature + 3, mix(foot, top, ease(0, 1250, age)), 3.45, reeds * attack)


def _motes(plot: Plot, water: Water, detail: float) -> None:
    for j in range(94):
        u = fmod(noise(8 * j + 23) + (water.seconds + 5) * 0.012, 1)
        distance = 105 * u - 7 - water.z
        glow = detail * ease(0, 0.045, u) * ease(1, 0.94, u)
        glow *= ease(47, 12, distance) * ease(-1, 4, distance)
        if glow > 0:
            point = water.point(noise(13 * j) * 34 - 17, distance / 52.5)
            point = add(point, (0.0, noise(j + 5) * 4, 0.0))
            plot.dot(15000 + j, point, 1.9, glow * (0.35 + 0.53 * noise(45 * j)))
