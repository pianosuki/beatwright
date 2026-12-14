"""Draw the five pools, the river, and the approach to the first launch."""

from __future__ import annotations

from functools import cache
from math import cos, dist, exp, fmod, sin, tau
from typing import TYPE_CHECKING

from geomotif.polytopes import cell24

from . import riverbed, wake
from .brush import DARK, Pen, light, noise
from .inlet import inlet
from .launch import catapult
from .outlet import BANKS, CLOSURE, Banks, Meridian, _rosettes, rosette
from .score import Arm, Score
from .space import add, ease, mix, yaw
from .space import cross as _cross
from .space import unit as _unit
from .water import ALL, Batch, water

if TYPE_CHECKING:
    from fractions import Fraction

    from geomotif.spatial import Point3

    from beatwright.author.paths import PathFrame

FIRST_FRAME, AFTER_LAST = 47800, 108941
NORTH = (-0.46, 1.0, -0.125)


def flight(p: Pen, t: float) -> None:
    """Project the analytical thread and spark histories with the current camera."""
    if not wake.START <= t < wake.END:
        return
    previous = wake.local(wake.flight(t, p.score.pool), t)
    for j in range(1, wake.SEGMENTS):
        u = j / wake.SEGMENTS
        at = wake.local(wake.flight(max(wake.START, t - wake.HISTORY * u), p.score.pool), t)
        if dist(previous, at) > 1e-5:
            p.line(
                f"thread_{j}",
                previous,
                at,
                3.05 + (0.56 - 3.05) * u,
                wake.thread_opacity(j, t),
            )
        previous = at
    for head in p.score.heads:
        age = t - head[0]
        if not 0 <= age < wake.LIFE:
            continue
        a = wake.local(wake.mote(head, max(head[0], t - wake.TAIL), p.score.pool), t)
        b = wake.local(wake.mote(head, t, p.score.pool), t)
        p.line(f"tail_{head[0]}", a, b, 1.52, wake.brightness(age, 0.7))
        p.point(f"spark_{head[0]}", b, 2.48, wake.brightness(age), 14)
    p.flush()
    light(p.frame, "guide", wake.guide(t, p.score))


def _bank_position(flow: Banks, u: float, z: float) -> Point3:
    k = min(1.0, max(0.0, (abs(u) * 17 - 5) / 11)) * 3
    v = min(1.0, max(0.0, (z - flow.z) / 52.5))
    ring = Meridian(k, flow.t)
    target = mix(ring.arc(-1, v), ring.arc(1, v), ease(-5 / 17, 5 / 17, u))
    # A suspended mote can be beyond the ends of the sampled rails.
    start = wake.local(riverbed._strand(u * 17, z, flow.seconds), flow.t)
    return flow.lift(start, v, target)


@cache
def _particles() -> tuple[tuple[float, ...], ...]:
    return tuple(
        (
            101 + noise(8 * i + 23) * 100,
            noise(i * 13) * 2 - 1,
            noise(i + 5) * 4,
            0.35 + 0.53 * noise(45 * i),
        )
        for i in range(340)
    )


def current(p: Pen, t: float, flow: Banks | None, reed_height: float) -> None:
    """Light the reeds on slider heads and carry their reflections downstream."""
    seconds, _, z = wake.current(t)
    gain = ease(79750, 77750, t) if flow else ease(63300, 65800, t)
    if gain < DARK:
        return

    def strand(u: float, at: float) -> Point3:
        return _bank_position(flow, u, at) if flow else riverbed._strand(u * 17, at, seconds)

    curl = flow.curl if flow else 0.0
    turn = -wake.TURN if flow else 0.0
    for j in range(86):
        at = j * 1.34 - 6
        if not 0 <= at - z <= 52:
            continue
        fog = gain * ease(53, 11, at - z)
        age = t - p.score.heads[j][0] if j < len(p.score.heads) else -1
        q = exp(-age / 610) if age >= 0 else 0
        for h in (-1, 1):
            name = f"reed/{j}/{h}"
            v = strand(0.91 * h, at)
            top = wake.reed_top(v, j, h, height=reed_height, curl=curl, turn=turn)
            p.line(name, v, top, 1.95, fog * (0.27 + q * 0.68))
            p.line(
                name + "/tip",
                top,
                add(top, yaw((h * 0.72, 1.0, 0.0), turn)),
                1.0,
                fog * 0.42,
            )
            p.point(name + "/light", top, 2.7, fog * (0.42 + 0.5 * q), 9)
            if q > 0.001:
                p.star(
                    name + "/note",
                    mix(v, top, ease(0, 1250, age)),
                    3.45,
                    fog * q,
                )
        if j % 4 == 0 or q > 0.002:
            p.path(
                f"cross/{j}",
                tuple(strand(2 * (k / 30) - 1, at) for k in range(31)),
                1.31,
                (0.28 + q * 0.72) * fog,
            )
    for i, (start, u, dy, alpha) in enumerate(_particles()):
        at = fmod(start + seconds * 0.65, 100.0)
        point = add(strand(u, at), (0.0, dy, 0.0))
        p.point(f"dust/{i}", point, 1.9, gain * ease(42, 8, at - z) * alpha, 10)


@cache
def _stars() -> tuple[tuple[float, ...], ...]:
    return tuple(
        (
            tau * noise(j * 57 + 31),
            (noise(48 * j + 11) + noise(46 * j + 79) + noise(j * 35 + 112) - 1.5)
            * (0.192 if j % 6 else 1.03),
            noise(j * 89 + 29) ** 2,
        )
        for j in range(9300)
    )


def sky(p: Pen, t: float, *, bridge: bool = False) -> None:
    """Spin the dust and a second layer of stars around the same pole."""
    north = (-0.235, 1.0, -0.39) if bridge else NORTH
    gain = (
        0.81 * ease(108795, 110127, t) * ease(129200, 121777, t)
        if bridge
        else 0.61 * ease(77880, 80900, t) * ease(105100, 100000, t)
    ) * p.alpha
    if gain < 0.003:
        return
    s = (t - (108877 if bridge else wake.ARRIVAL)) * 0.001
    spin = 0.003 * s
    p.flush()
    p.frame.panorama(
        "milky-way",
        p.view,
        north=north,
        rotation=spin,
        vertical_scale=1.62,
        sample_step=16 if bridge else None,
        scale=1.0,
        opacity=gain,
    )
    n = _unit(north)
    a = _unit(_cross(n, (0.0, 0.0, 1.0)))
    m = _cross(a, n)

    def axes(v: Point3) -> tuple[float, float, float]:
        def dot(axis: Point3) -> float:
            return float(sum(x * y for x, y in zip(v, axis, strict=True)))

        return dot(m), dot(a), dot(n)

    xx, xy, xz = axes(p.view.right)
    yx, yy, yz = axes(p.view.vertical)
    zx, zy, zz = axes(p.view.forward)
    for j, (angle, h, w) in enumerate(_stars()):
        theta = angle - spin * (1 if j % 5 else 1.52)
        c, b = cos(theta), sin(theta)
        z = zx * c + zy * b + zz * h
        if z < 0.33 or (bridge and m[1] * c + a[1] * b + n[1] * h < 0.01):
            continue
        factor = p.view.focal / z
        x = 640 + factor * (xx * c + xy * b + xz * h)
        y = 360 - factor * (yx * c + yy * b + yz * h)
        if not (-12 <= x <= 1292 and -12 <= y <= 732):
            continue
        name = f"sky/{j}"
        glimmer = (0.81 + 0.19 * sin(0.96 * s + j)) * gain
        if j % 133 == 0:
            light(
                p.frame,
                name,
                wake.Mark(x, y, (1.12 + w), glimmer * 0.93),
            )
        else:
            alpha = (0.19 + 0.74 * w) * glimmer
            if w > 0.9:
                p.frame.glow(name + "/halo", x, y, (8 + 4 * w), opacity=0.23 * alpha)
            p.frame.disk(name, x, y, (0.40 + 0.68 * w), opacity=alpha)


def hoops(p: Pen, flow: Banks) -> None:
    """Keep both halves of each ring attached to the rising banks."""
    gain = ease(77950, CLOSURE, flow.t)
    for k, bank in enumerate(BANKS):
        ring = Meridian(k, flow.t)
        if flow.t < CLOSURE:
            for side in (-1, 1):
                for rim in (0, 1):
                    p.lines.append(flow.bank(ring, side * (bank + rim), rim))
        else:
            p.lines.extend(flow.rings(ring, k))
        if gain < DARK:
            continue
        for j, tick in enumerate(flow.ticks(ring, k)):
            p.lines.append(tick)
            if j % 5 == 0:
                p.point(f"tick/{k}/{j}/light", tick.points[0], 2.9, 0.85 * gain, 13)


def collector(p: Pen, t: float) -> None:
    """Reveal the 24-cell behind the moving rosettes."""
    detail = ease(78650, CLOSURE, t)
    if detail < DARK:
        return
    s = (t - wake.ARRIVAL) * 0.001
    show = ease(wake.ARRIVAL, 104580, t)
    for j, path in enumerate(_rosettes(t)):
        p.lines.append(path)
        u = fmod(0.05 * s + tau * j / 5 + 1, 1)
        p.star(f"rosette/{j}/light", rosette(s, show, j, u), 4, show * detail)
    pull = ease(97000, 106400, t)
    gain = ease(79400, 86000, t) * detail * (1 - pull)
    if gain >= DARK:
        phase = 0.21 * s
        jewel = cell24()
        vertices = jewel.project(
            xw=phase,
            yz=0.81 * phase,
            xy=0.7 * phase,
            distance=1.9 / 0.65,
            scale=2.32 / 0.65,
        )
        for k, v in enumerate(vertices):
            p.star(f"jewel/{k}", v, 2, gain * 0.95)
            for i, h in jewel.edges:
                if i == k:
                    p.line(
                        f"jewel/{k}/{h}",
                        v,
                        vertices[h],
                        1.86,
                        gain * (0.61 - 0.16 * v[2]),
                    )
    p.powder("collector/dust", s + 10, 430, 0.93 * detail)
    for j in range(54):
        a = tau * j / 54 + 0.14 * s
        c = (8.3 * cos(a), 8.3 * sin(a), 0.0)
        b = (8.3 * cos(a + 0.43), 8.3 * sin(a + 0.43), 16.0)
        p.line(f"crown/{j}", c, b, 1.52, 0.52 * detail)
        p.line(
            f"crown/{j}/tip",
            b,
            (cos(a + 0.53), sin(a + 0.53), 21.0),
            1.5,
            0.42 * detail,
        )
        p.point(
            f"crown/{j}/light",
            mix(b, c, fmod(2 + noise(j * 41) * 2 + s * 0.22, 1)),
            2.6,
            0.81 * detail,
            13,
        )
    p.star("collector", (0.0, 0.0, 0.0), 3 + 3 * pull, 0.92 * detail)


def draw(
    now: Fraction,
    frame: PathFrame,
    *,
    batch: Batch,
    score: Score,
    arms: tuple[Arm, ...],
    reed_height: float,
) -> None:
    """Compose the river passage on the song clock."""
    t = float(now)
    if not FIRST_FRAME <= t < AFTER_LAST:
        raise ValueError("River flight covers [47800, 108941) ms")
    if t >= 103920:
        if t < 105620:
            room = Pen(frame, wake.collector(t), score, ease(105620, 104310, t))
            sky(room, t)
            hoops(room, Banks(t))
            collector(room, t)
            room.flush()
        catapult(frame, score, arms, t, ease(103920, 105127, t) * ease(108941, 108877, t))
        return
    p = Pen(frame, wake.camera(t), score)
    if t < wake.OPEN:
        inlet(p, t, lambda: flight(p, t))
    else:
        flight(p, t)
    if t < wake.OUTLET:
        gain = ease(63700, 65900, t)
        if gain >= DARK:
            seconds, _, z = wake.current(t)
            indices = ALL if t >= wake.OPEN else riverbed.FILL_RAILS
            p.lines.extend(water(batch, seconds, z, gain, indices))
        current(p, t, None, reed_height)
    else:
        flow = Banks(t)
        p.lines.extend(flow.water())
        current(p, t, flow, reed_height)
        if t < CLOSURE:
            hoops(p, flow)
        sky(p, t)
        if t >= CLOSURE:
            hoops(p, flow)
        collector(p, t)
    p.flush()
