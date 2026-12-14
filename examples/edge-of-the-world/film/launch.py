"""Two radial instruments and the perspective reversal before each peak."""

from __future__ import annotations

from dataclasses import replace
from functools import cache
from math import ceil, cos, exp, fmod, pi, sin, tau
from typing import TYPE_CHECKING

from geomotif.spatial import Camera

from .brush import DARK, Pen, light, noise
from .space import add, ease, mix
from .space import polar as _polar
from .wake import Mark

if TYPE_CHECKING:
    from geomotif.spatial import Point3

    from beatwright.author.paths import PathFrame

    from .score import Arm, Score
    from .second import Peak


def _arm(p: Pen, m: Arm, t: float, root: float, pitch: float, alpha: float) -> None:
    age = t - m.time
    if age < 0 or alpha < DARK:
        return
    name = f"arm/{m.time}"
    u = min(1.0, age / m.duration)
    progress = 0.84 * u + 0.16 * ease(0, 1, u)
    far = root + m.length * pitch
    source, target = (far, root) if m.inward else (root, far)
    tip = source + (target - source) * progress
    pulse = exp(-age / 285)
    width = 0.064 + 0.018 * m.speed
    x, y = cos(m.angle), sin(m.angle)

    def at(r: float, side: float, z: float = 0.0) -> Point3:
        return (x * r - y * side, y * r + x * side, z)

    for sign in (1, -1):
        edge = sign * width
        p.line(
            f"{name}/barrel/{sign}",
            at(source, edge),
            at(tip, edge),
            2.4,
            (0.48 + 0.45 * pulse) * alpha,
        )
        p.line(f"{name}/back/{sign}", at(source, edge, 0.3), at(tip, edge, 0.3), 1.6, 0.37 * alpha)
    p.line(name, at(source, 0), at(tip, 0), 3.5, (0.53 + 0.47 * pulse) * alpha)
    direction = -1 if m.inward else 1
    for k in range(1, ceil(m.length)):
        notch = root + pitch * k
        on = ease(0.02, 0.12, (tip - notch) * direction)
        p.line(f"{name}/notch/{k}", at(notch, -0.16), at(notch, 0.16), 2.15, 0.85 * alpha * on)
    point = at(tip, 0, -0.06)
    back = tip - direction * 0.21
    p.path(f"{name}/arrow", (at(back, -0.166), point, at(back, 0.166)), 3, alpha)
    p.line(f"{name}/rim", at(tip, -0.17), at(tip, 0.17), 1.2, 0.52 * alpha)
    p.point(f"{name}/pin", at(source, 0), 2.4, alpha, 12)
    p.star(f"{name}/tip", point, 2.6 + 3.5 * pulse, alpha)


def _tunnel(
    p: Pen, t: float, z: float, u: float, thrust: float, tear: float, *, second: bool
) -> None:
    # The long ribs use a lens of their own. As the center collapses they
    # keep their reach, reverse their twist and pass the plane of the eye.
    drop = 187627 if second else 108877
    rush = ease(186756 if second else 108175, drop + 40, t)
    collapse = u ** (2.4 if second else 4.0)
    spin = (1 if second else -1) * (0.17 * u + 0.65 * thrust)
    spokes = 5 if second else 6
    sides = 2 * spokes

    def rim(q: float, k: float, offset: float = 0.0) -> Point3:
        twist = (1 - 1.75 * rush) * 1.28 * q
        phase = spin + tau * k / sides + twist + 0.16 * tear * sin(pi * q)
        old = 2.35 - 17 * q + 23 * collapse
        ahead = z + (4.7 + (-3.6 - 4.7) * rush) + (17 + 39 * rush) * (1 - q) ** (1 + 1.75 * rush)
        depth = old + (ahead - old) * tear
        return _polar(6.22 + 2.55 * q * q + offset + q * q * 3.1 * tear, phase, depth)

    for j in range(32):
        q = j / 31
        wave = (0.5 + 0.5 * cos(14 * q - 38 * thrust)) ** 8
        level = (0.65 if j % 6 == 0 else 0.25) * (0.78 + 0.22 * wave)
        for k in range(sides):
            name = f"tunnel/{j}/{k}"
            v = rim(q, k)
            p.line(name, v, rim(q, k + 1), 2.15, level + 0.08 * tear)
            if j < 31:
                p.line(
                    name + "/rib", v, rim((j + 1) / 31, k), 1.92 + 1.22 * rush, 0.54 + 0.38 * tear
                )
                if tear > 0.001:
                    for sign in (-1, 1):
                        side = k + 0.036 * sign
                        p.line(
                            f"{name}/edge/{sign}",
                            rim(q, side),
                            rim((j + 1) / 31, side),
                            1.6,
                            0.5 * tear,
                        )
                    # The last brace can extend past the rim only while the
                    # cone is linear. A fractional power needs q <= 1.
                    if j % 3 == 0 and (j + 2 <= 31 or rush == 0):
                        p.line(name + "/diagonal", v, rim((j + 2) / 31, k + 1), 1.07, 0.37 * tear)
            if j % 4 == 0:
                p.line(name + "/brace", v, rim(q, k + 0.23 * spokes / pi, 1.15), 1.52, 0.45)
            if j % 3 == 0:
                p.point(name + "/light", v, 2.3, 0.44 + 0.48 * wave, 9)
    if rush > 0:
        for k in range(sides):
            name = f"seam/{k}"
            toe = rim(0, k)
            mouth = mix(toe, (0.0, 0.0, z + 28), ease(440, 58, drop - t))
            head = mix(toe, rim(1, k), rush)
            p.line(name, mouth, head, 3.2, 0.87 * rush)
            p.line(name + "/split", mouth, mix(head, rim(1, k + 0.26), 0.65), 1.89, 0.59 * rush)
            p.point(name + "/bead", mouth, 3, 0.85 * rush, 13)
    p.flush()


def _instrument(p: Pen, arms: tuple[Arm, ...], t: float, kick: float, peak: Peak | None) -> None:
    spokes = 5 if peak else 6
    root, pitch = (2.11, 0.94) if peak else (1.94, 1.18)
    for k in range(3):
        radius = root - 0.063 * k
        points = tuple(_polar(radius, tau * j / 100) for j in range(101))
        width, opacity = (1.4, 0.38) if k else (2.45, 0.91)
        if t <= (183877 if peak else 105127):
            # A straight-on rim has exact 45° edges. Project in the order
            # used in the film so rounding preserves their raster direction.
            lens, depth = p.view.focal, -p.view.eye[2]
            w = width * lens / (70 * depth)
            p.frame.stroke(
                f"rim/{k}",
                ((640 + x * lens / depth, 360 - y * lens / depth, w) for x, y, _ in points),
                opacity=opacity * p.alpha,
                response="bright",
            )
        else:
            p.path(f"rim/{k}", points, width, opacity)
    for k in range(spokes):
        a = pi * 0.5 - tau * k / spokes
        pos = _polar(root, a)
        p.line(f"guide/{k}", pos, _polar(5.95, a), 1.24, 0.26)
        p.point(f"seat/{k}", pos, 2.35, 0.83, 9)
        for j in range(1, 6 if peak else 5):
            r = root + pitch * j
            p.line(f"scale/{k}/{j}", _polar(r, a - 0.019), _polar(r, a + 0.019), 1.23, 0.32)
    if peak:
        for arm in arms:
            _arm(p, arm, t, root, pitch, 1 - 0.72 * kick)
        p.flush()
        _expanding_star(p, t, peak)
        return
    for j, arm in enumerate(arms):
        clear = 1 - 0.75 * ease(107790, 108055, t) if j < 8 else 1.0
        if j < 2:
            retrace = arms[7 - j].time
            clear *= 1 - 0.76 * ease(retrace, retrace + 194, t)
        _arm(p, arm, t, root, pitch, clear)


def _expanding_star(p: Pen, t: float, peak: Peak) -> None:
    # The star extends beyond the arms as the main lens collapses.
    if t < peak.star.times[0]:
        return
    spread = ease(185752, 187608, t)
    focal = (645 + (499 - 645) * spread) * (1 + ease(187464, 187660, t) * 0.77)
    pen = Pen(p.frame, replace(p.view, focal=focal), p.score, p.alpha * ease(187660, 187542, t))
    start = (0.0, 0.0, 0.0)
    for j, (hit, spoke, reach) in enumerate(
        zip(peak.star.times, peak.star.order, peak.star.reach, strict=True)
    ):
        age = t - hit
        if age < 0:
            break
        end = _polar((6.55 + 0.4 * spread) * reach, pi / 2 - tau * spoke / 5, -0.06 * j)
        head = mix(start, end, ease(0, 87, age))
        strength = exp(-age / 634)
        name = f"accelerando/{j}"
        pen.line(name, start, head, 3.65, strength)
        pen.star(name + "/star", end, 5.3, exp(-age / 390))
        if age < 105:
            pen.point(name + "/tip", head, 2.7, strength, 21)
        start = end
    pen.flush()


@cache
def _stars() -> tuple[tuple[float, ...], ...]:
    return tuple(
        (
            tau * noise(j * 19 + 61),
            2.4 + 21 * noise(j * 3 + 11),
            200 + 52 * noise(j * 65 + 9),
            noise(j * 5 + 39),
            1.15 + noise(j + 11),
        )
        for j in range(815)
    )


def catapult(
    frame: PathFrame,
    score: Score,
    arms: tuple[Arm, ...],
    t: float,
    alpha: float,
    *,
    peak: Peak | None = None,
) -> None:
    """Aim the first gate inward on the last four attacks. Reverse the spin on the second."""
    if alpha < DARK:
        return
    second = peak is not None
    event = 183877 if second else 105127
    drop = event + 3750
    u = min(1.0, max(0.0, (t - event) / 3750))
    kick = ease(185752 if second else 107939, drop, t)
    thrust = u ** (3.6 if second else 4.5)
    if peak:
        shock = peak.pulse(t, 92)
    else:
        last = max((a.time for a in arms if a.time <= t), default=score.heads[-1][0])
        shock = exp(((drop if t >= drop else last) - t) / 92)
    snap = ease(0, 122 if second else 206, drop - t)
    fov = 1 - 0.73 * u**2.4 if second else 1 - 0.39 * u**4
    lens = 667 * fov * snap + 4
    z = -16.7 + 1.24 * u + (8.4 if second else 3.1) * thrust
    bank = (-1 if second else 1) * sin(tau * u)
    camera = Camera(
        eye=(1.5 * bank, -0.75 * sin(pi * u), z),
        target=(0.0, 0.0, 0.7),
        focal=lens,
        roll=0.066 * bank,
    )
    tear = ease(185986 if second else 107525, drop, t)
    reach = 468 if second else 515
    tunnel = Pen(frame, replace(camera, focal=lens + (reach - lens) * tear), score, alpha)
    _tunnel(tunnel, t, z, u, thrust, tear, second=second)
    p = Pen(frame, camera, score, alpha)
    _instrument(p, arms, t, kick, peak)
    tail = 0.045 + (19 if second else 15) * (0.36 * thrust + 0.52 * kick + 0.12 * kick * shock)
    for j, (angle, r, d, seed, width) in enumerate(_stars()):
        depth = fmod(d - 4 * u - thrust * 66, 52) - 2
        pt = _polar(r, angle, z + depth)
        strength = seed * ease(50, 24, depth) * (0.49 + 0.44 * kick)
        if r < 0.34 * depth:
            strength *= 0.21
        p.line(f"rain/{j}", pt, add(pt, (0.0, 0.0, tail)), width, strength)
        if j % 6 == 0:
            p.point(f"rain/{j}/dot", pt, 1.75, strength, 8)
    p.star("core", (0.0, 0.0, 0.15), 3 + 3 * shock + 3 * thrust, 0.92)
    p.flush()
    light(frame, "lens", Mark(640, 360, 1 + 8 * (1 - snap), alpha * (1 - snap)))
