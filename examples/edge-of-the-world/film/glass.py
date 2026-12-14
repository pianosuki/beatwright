"""The resonator vault and the spiral that opens into the second launch."""

from __future__ import annotations

from math import cos, exp, pi, sin, sqrt, tau
from typing import TYPE_CHECKING

from geomotif.fibrations import hopf_fiber
from geomotif.spatial import Camera

from .brush import DARK, Pen
from .score import DUALITY
from .second import PEAK, Peak
from .space import add, ease, mix, yaw
from .space import pitch as _pitch
from .space import roll as _roll

if TYPE_CHECKING:
    from collections.abc import Callable

    from geomotif.spatial import Point3

    from beatwright.author.paths import PathFrame

__all__ = ["chamber", "prelude"]

_ORIGIN: Point3 = (0.0, 0.0, 0.0)


def _flash(age: float, decay: float) -> float:
    return 0.0 if age < 0 else exp(-age / decay)


def _filament(
    pen: Pen,
    name: str,
    curve: Callable[[float], Point3],
    samples: int,
    width: float,
    opacity: float,
    stop: float = 1.0,
) -> None:
    if opacity * pen.alpha >= DARK:
        pen.path(
            name, tuple(curve(stop * (j / samples)) for j in range(samples + 1)), width, opacity
        )


def _bead(pen: Pen, s: float, drop: float, spin: float, credit: float, tap: float) -> None:
    opacity = (1 - 0.93 * credit) * (0.68 - 0.56 * spin)
    for k in range(12):
        x, _, z = yaw((drop, 0.0, 0.0), pi * k / 12 + 0.08 * s)
        ring = tuple(
            (x * cos(a), drop * sin(a), z * cos(a)) for a in (tau * j / 92 for j in range(93))
        )
        pen.path(f"glass/bead/{k}", ring, 1.35, opacity)
    pen.star("glass/bead/core", _ORIGIN, 6 + tap, 0.9 * (1 - credit))
    pen.powder("glass/dust", s + 5, 370, 0.65 * (1 - 0.72 * credit))


def _vault(pen: Pen, s: float, spin: float, tunnel: float, hit: float) -> None:
    light = (0.21 + 0.19 * hit) * (0.28 + 0.72 * spin)
    for j in range(19):
        z = -8 + j * 1.82
        r = 5.5 + 0.3 * cos(0.72 * j + s)
        angle = 0.04 * sin(s * 0.3 + 0.5 * j) + 0.39 * cos(j * 0.3) * tunnel
        turn = 0.02 * cos(j * 0.5 + s * 0.3) - 0.11 * sin(j * 0.3) * tunnel
        corners = tuple(
            _roll((x * 1.46 * r, y * r, z), angle) for x, y in ((-1, -1), (1, -1), (1, 1), (-1, 1))
        )
        for i, v in enumerate(corners):
            b = corners[(i + 1) % 4]
            name = f"glass/vault/{j}/{i}"
            pen.line(name, v, b, 2.3, light)
            if j < 18:
                for h in range(8):
                    q = mix(v, b, h / 8)
                    end = add(_roll(q, turn), (0.0, 0.0, 1.82))
                    pen.line(f"{name}/rib/{h}", q, end, 1.18, light * 0.8)
                    if h == 0:
                        pen.point(f"{name}/corner", v, 2.6, spin * 0.7, 12)


def _fibres(pen: Pen, s: float, spin: float, hit: float) -> None:
    latitude = 0.42 + 0.35 * spin + 0.09 * sin(s * 0.94) + hit * 0.035
    angle = 0.26 * s
    for j in range(31):
        offset = tau * j / 31 + 0.37 * s

        def thread(u: float, offset: float = offset) -> Point3:
            point = hopf_fiber(tau * u, offset, latitude, scale=2.04)
            return yaw(_pitch(point, 0.33 + angle), angle * 0.62)

        name = f"glass/fibre/{j}"
        accent = j % 5 == 0
        level = 0.32 + 0.38 * pow(cos(offset * 2 + 0.66 * s), 6)
        if accent:
            level += 0.26 * hit
        _filament(pen, name, thread, 80, 2.28 if accent else 1.4, level * spin)
        if j % 3 == 0:
            pen.point(f"{name}/bead", thread(0.13 * s + 0.41 * j), 2.68 + hit, spin * 0.82, 13)


def _strings(peak: Peak, pen: Pen, t: float, s: float, spin: float) -> None:
    for i, attack in enumerate(peak.plucks):
        age = t - attack
        q = _flash(age, 570)
        shake = 0.55 * q * sin(0.044 * age)
        depth = 1.54 * sin(i + 0.21 * s)
        for sign in (-1, 1):
            x = sign * (3.93 + i * 0.62)

            def string(
                v: float, x: float = x, sign: int = sign, shake: float = shake, depth: float = depth
            ) -> Point3:
                sway = shake * sin(v * pi)
                return (x + sign * sway, (v - 0.5) * 11, depth + sway * 0.42)

            name = f"glass/string/{i}/{sign}"
            _filament(pen, name, string, 29, 1.66 + 2.03 * q, spin * (0.35 + 0.63 * q))
            pen.star(f"{name}/pluck", string(ease(0, 930, age)), 4.75, q)


def chamber(frame: PathFrame, t: float, alpha: float, peak: Peak = PEAK) -> None:
    """Draw the vault, fibres and strings at song time t in milliseconds."""
    if alpha < DARK:
        return
    s = (t - 153877) * 0.001
    entry = ease(153300, 154890, t)
    credit = ease(154077, 155300, t) * ease(160823, 159016, t)
    spin = ease(160000, 169100, t)
    angle = 0.44 * sin((s - 5) * 0.36) * spin
    tunnel = ease(176377, 184500, t)
    hit = sum(_flash(t - at, 105) for at in peak.claps)
    tap = peak.pulse(t, 92)
    eye = yaw((0.0, 1.74 * sin(0.35 * s) * spin, -12.5 + 1.6 * spin + 0.38 * cos(0.45 * s)), angle)
    view = Camera(eye=eye, focal=676 - 127 * tunnel, roll=0.073 * sin(0.62 * s) * spin)
    pen = Pen(frame, view, DUALITY, alpha)
    _bead(pen, s, 0.08 + 3.15 * entry + 1.92 * spin, spin, credit, tap)
    _vault(pen, s, spin, tunnel, hit)
    _fibres(pen, s, spin, hit)
    _strings(peak, pen, t, s, spin)
    pen.flush()


def _site(peak: Peak, i: int, t: float, wind: float, seat: float) -> Point3:
    _, x, y = peak.spiral[min(13, max(0, i))]
    point = ease(183695 - 6 * i, 184345 - 36 * i, t)
    radius = 7.78 + (3.05 - 7.78) * point
    return _roll(
        yaw((x * radius, y * radius, (i - 13) * 0.081 * (1 - seat)), 0.36 * (1 - wind)),
        0.15 * (1 - wind),
    )


def _spiral_link(
    pen: Pen,
    name: str,
    before: Point3,
    start: Point3,
    end: Point3,
    after: Point3,
    progress: float,
    light: float,
    seat: float,
) -> None:
    # Centered tangents keep the cubic smooth across the spiral heads.
    da = add(_ORIGIN, add(end, before, -1), 0.5)
    db = add(_ORIGIN, add(after, start, -1), 0.5)

    def line(v: float) -> Point3:
        tangent = add(add(_ORIGIN, da, 1 - v), db, -v)
        return add(mix(start, end, ease(0, 1, v)), tangent, v * (1 - v))

    _filament(pen, name, line, 9, 4.1, light * 0.96, progress)
    for k in (-1, 1):

        def echo(v: float, k: int = k) -> Point3:
            h = line(v)
            x, y, z = h
            inverse = 1 / max(1e-12, sqrt(x * x + y * y + z * z))
            unit = (x * inverse, y * inverse, z * inverse)
            return add(h, unit, 0.136 * k * (1 - seat))

        _filament(pen, f"{name}/echo/{k}", echo, 9, 1.6, 0.41 * light * (1 - seat), progress)
    if progress < 1:
        pen.star(f"{name}/tip", line(progress), 4.55, light)


def prelude(frame: PathFrame, t: float, alpha: float, peak: Peak = PEAK) -> None:
    """Trace the fourteen spiral heads at song time t in milliseconds."""
    if not 182353 <= t < 185240 or alpha < DARK:
        return
    wind = ease(182353, 183877, t)
    seat = ease(183350, 184330, t)
    pen = Pen(frame, Camera(eye=(0.0, 0.0, -16.7), focal=671), DUALITY, alpha)
    sites = tuple(_site(peak, j, t, wind, seat) for j in range(-1, 15))
    for j, (at, _, _) in enumerate(peak.spiral):
        age = t - at
        if age < 0:
            break
        spark = _flash(age, 345)
        light = ease(184800 + 25 * j, 183655 + 24 * j, t)
        name = f"glass/spiral/{j}"
        here = sites[j + 1]
        pen.point(name, here, 3.8 + spark * 2, light * ease(0, 42, age), 22)
        pen.star(f"{name}/star", here, 3 + spark * 5.3, light * (0.25 + 0.75 * spark))
        if j < 13:
            progress = min(1.0, age / (peak.spiral[j + 1][0] - at))
            before, _, end, after = sites[j : j + 4]
            _spiral_link(pen, f"{name}/link", before, here, end, after, progress, light, seat)
    pen.flush()
