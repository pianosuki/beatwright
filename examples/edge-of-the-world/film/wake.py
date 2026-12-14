"""Use active slider heads to time the river's guide, thread and sparks."""

from __future__ import annotations

from dataclasses import replace
from functools import lru_cache
from math import atan, atan2, cos, exp, isfinite, pi, sin, tau
from typing import NamedTuple

from geomotif.spatial import Camera, Point3

from . import basin
from .score import Score
from .space import add, ease, mix, pitch, yaw

START, FIRST, ARRIVAL, END = 62002, 63877, 78877, 80500
INLET, OPEN, OUTLET = 62300, 66100, 76500
LIFE, TAIL, HISTORY, SEGMENTS = 765, 137, 665, 16
MOUTH = (0.0, 0.0, 15.0)


def axis(z: float) -> float:
    """Locate the river bend at a given depth."""
    return 3.3 * sin(0.11 * z)


def current(t: float) -> tuple[float, float, float]:
    """Return elapsed seconds, camera travel and the depth of the first rail sample."""
    s = (t - FIRST) * 0.001
    wave = ease(FIRST, ARRIVAL, t)
    return s, wave, 55 * wave + s * 0.87 - 9


def check_reed_height(value: float) -> None:
    """Check the shared height multiplier before either renderer starts."""
    if not isfinite(value) or not 0 <= value <= 4:
        raise ValueError("Reed height must be between 0 and 4")


def reed_top(
    foot: Point3,
    index: int,
    side: int,
    *,
    height: float,
    curl: float,
    turn: float,
) -> Point3:
    """Grow a reed away from its bank as the river rolls into a ring."""
    length = (3 + (1 - cos(index * tau / 8)) * 3.7) * height
    stalk = pitch((0.9 * side, length, 0.0), curl * pi * 0.42)
    return add(foot, yaw(stalk, turn), 1 - 0.7 * curl)


def river(t: float) -> Camera:
    """Bank into the bends, looking twelve units ahead."""
    s, wave, z = current(t)
    return Camera(
        eye=(axis(z) + 1.9 * sin(s * 0.5), 1.4 + 1.1 * sin(wave * pi), z),
        target=(axis(z + 11), 0.47, z + 12),
        focal=546,
        roll=-0.14 * sin(wave * 3 * pi),
    )


def collector(t: float) -> Camera:
    """Orbit the jewel as its rings close."""
    track = ease(OUTLET, 105127, t)
    unveil = ease(ARRIVAL, 104580, t)
    eye = yaw(
        (0.0, 2.27 * sin(track * tau), -19 + 7 * unveil + 4.45 * ease(97000, 106400, t)),
        0.96 * (1 - track) - 0.45 * sin(tau * track),
    )
    return Camera(eye=eye, focal=646, roll=0.11 * sin(tau * track))


def outlet() -> tuple[Point3, float]:
    """Align the river and collector cameras at the moment the guide arrives."""
    a, b = river(ARRIVAL), collector(ARRIVAL)
    angle = atan2(a.forward[0], a.forward[2]) - atan2(b.forward[0], b.forward[2])
    hit = add(add(a.eye, a.forward, 7), (0.0, 1.25, 0.0))
    return add(hit, yaw(b.eye, angle), -1), angle


ORIGIN, TURN = outlet()


def local(v: Point3, t: float) -> Point3:
    """Change from river to collector coordinates when the camera turns."""
    return v if t < OUTLET else yaw(add(v, ORIGIN, -1), -TURN)


@lru_cache(maxsize=256)
def camera(t: float) -> Camera:
    """Blend the lens and both orientation axes through each change of room."""
    if t >= 81000:
        return collector(t)
    flow = river(t)
    if OPEN <= t < OUTLET:
        return flow
    if t < OPEN:
        join = basin.join_at(t)
        pool = join.pool if join else basin.pool_camera(t)
        pool_eye = add(pool.eye, MOUTH, -1)
        if t < INLET:
            return replace(pool, eye=pool_eye, target=add(pool.target, MOUTH, -1))
        u = ease(INLET, OPEN, t)
        eye = mix(pool_eye, flow.eye, u)
        forward = mix(pool.forward, flow.forward, u)
        up = mix(pool.vertical, flow.vertical, u)
        lens = pool.focal + u * (flow.focal - pool.focal)
    else:
        end = collector(t)
        u = ease(OUTLET, 81000, t)
        eye = mix(local(flow.eye, t), end.eye, u)
        forward = mix(yaw(flow.forward, -TURN), end.forward, u)
        up = mix(yaw(flow.vertical, -TURN), end.vertical, u)
        lens = flow.focal + u * (end.focal - flow.focal)
    return Camera(eye=eye, target=add(eye, forward), up=up, focal=lens)


def spring(t: float, pool: tuple[int, ...]) -> float:
    """Sum the attacks in the pool that releases the guide."""
    return sum(ease(0, 165, t - at) * exp(-(t - at) / 825) for at in pool[::4] if at <= t)


@lru_cache(maxsize=1024)
def flight(t: float, pool: tuple[int, ...]) -> Point3:
    """Trace the guide in river space, including the final turn."""
    if t >= ARRIVAL:
        return ORIGIN
    lift = ease(START, 65752, t)
    source = (5.5 * cos(pi / 2), 0.12 + 0.24 * spring(t, pool), 5.5 - MOUTH[2])
    s, _, z = current(t)
    z += 9.25 + 1.35 * sin(tau * s / 7.5 + 0.24)
    x = axis(z) + 1.45 * sin(tau * s / 3.75 - 0.74) + 0.47 * sin(tau * s / 7.5)
    y = 1.73 + 0.68 * sin(tau * s / 3.75 + 0.30) + 0.24 * cos(tau * s / 1.875 + 0.65)
    at = add(mix(source, (x, y, z), lift), (-0.59, 0.72, 0.0), sin(pi * lift))
    land = ease(OUTLET, ARRIVAL, t)
    return add(
        mix(at, ORIGIN, land),
        yaw((-0.95 * sin(pi * land), 1.6 * sin(tau * land), 0.0), TURN),
    )


class Mark(NamedTuple):
    """Screen position, radius and opacity in the 1280 by 720 frame."""

    x: float
    y: float
    radius: float
    opacity: float


def project(t: float, world: Point3, radius: float, opacity: float) -> Mark:
    """Place the light and scale its radius with depth."""
    point = camera(t).project_point(local(world, t))
    if point is None:
        raise ValueError(f"Light crossed the near plane at {t} ms")
    w = max(0.18, min(4.5, point.scale / 70))
    return Mark(640 + point.x, 360 - point.y, w * radius, opacity)


def guide(t: float, score: Score) -> Mark:
    """Expand the light on each attack, then shrink it into the collector's light."""
    r = 3 + 2.8 * spring(t, score.pool)
    r += (5.8 - r) * ease(START, 65400, t) + 2.45 * ease(77000, ARRIVAL, t)
    for at, _, _ in score.heads:
        age = t - at
        if 0 <= age < 234:
            r += 0.59 * ease(0, 58, age) * ease(234, 58, age)
    return project(
        t, flight(t, score.pool), r + (3 - r) * ease(ARRIVAL, END, t), ease(END, 79700, t)
    )


def mote(head: tuple[int, float, float], t: float, pool: tuple[int, ...]) -> Point3:
    """Send one spark away from the guide at its birth position."""
    at, x, y = head
    age = t - at
    u = age / LIFE
    from_star = flight(at, pool)
    amount = 1.14 * (1 - (1 - u) ** 4)
    ray = (amount * x, amount * y - 0.44 * u * u, 0.0)
    return add(
        add(from_star, yaw(ray, atan(0.363 * cos(0.11 * from_star[2])))),
        (0.0, 0.0, 0.85 * u),
    )


def brightness(age: float, peak: float = 0.97) -> float:
    """Give each spark a short attack and a longer decay."""
    return peak * ease(0, 48, age) * ease(LIFE, 188, age)


def thread_opacity(j: int, t: float) -> float:
    """Taper the thread along its length and at each handoff."""
    u = j / SEGMENTS
    return (
        0.9
        * (1 - u * u)
        * (1 - 0.67 * u)
        * ease(START, 63200, t)
        * ease(ARRIVAL + HISTORY, ARRIVAL, t)
    )
