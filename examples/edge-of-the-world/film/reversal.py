"""Cross the Klein bottle and carry its rim into the tiling."""

from __future__ import annotations

from functools import cache
from math import cos, dist, pi, sin, tau
from typing import TYPE_CHECKING

from geomotif.spatial import Camera
from geomotif.surfaces import KleinBottle

from .accent import TRIPLETS, lens
from .brush import Pen
from .fault import active, fracture
from .score import DUALITY
from .sky import motif, veil
from .space import add, ease, mix, scale, unit, xz

if TYPE_CHECKING:
    from geomotif.spatial import Point3

    from beatwright.author.paths import PathFrame

    from .fault import Gestures
    from .second import Peak

_ZERO = (0.0, 0.0, 0.0)
_LOOPS = 96
_RAILS = 32
_ORIGINAL = KleinBottle()


def orbit(t: float) -> float:
    """Ease into the turn, hold the angular speed inside and brake near the rim."""
    dt = t - 202627
    if dt < -1700:
        dt = 0.15 * (dt + 1700) - 977.5
    elif dt < 0:
        dt += 0.425 * dt * dt / 1700
    if dt > 9750:
        d = min(1.0, (dt - 9750) / 4125)
        dt = 9750 + 4125 * d * (1 - 0.5 * d)
    return tau * (dt / 13125 - 0.33)


def _center(u: float) -> Point3:
    return _ORIGINAL.offset_point(u, radial=2.23)


def journey(t: float) -> Camera:
    """Carry the eye along one lobe and roll level above the disk."""
    u = orbit(t)
    far = ease(194600, 198877, t)
    entry = ease(200630, 204640, t)
    leave = ease(211350, 215600, t)
    swing = ease(198405, 203160, t)
    full = xz(265 - 237.5 * far, -2.10 + (u - 0.82 + 2.10) * swing, 182 - 168 * far)
    eye = mix(full, _center(u), entry)
    aim = mix(_ZERO, _center(u + 0.38), entry)
    sky = mix((0, 1, 0), xz(-sin(u / 2), u, cos(u / 2)), entry * (1 - leave))
    flat = ease(214775, 218448, t)
    wide = xz(26 + 11.5 * flat, u - 0.94, 17.4 + 4.5 * flat)
    eye = mix(eye, wide, leave)
    aim = mix(aim, _ZERO, leave)
    skim = ease(215812, 220428, t)
    eye = mix(eye, (-2.7, 3.98, -13), skim)
    aim = mix(aim, (2, 2.1, 5), skim)
    bank = 0.13 * sin(u) - 0.31 * sin(leave * pi)
    focal = 575 - 185 * entry + 158 * leave
    rise = ease(220428, 226300, t)
    eye = mix(eye, (-7, 33, -15), rise)
    aim = mix(aim, (0, 0, 1), rise)
    return Camera(
        eye=eye,
        target=aim,
        up=unit(sky),
        focal=focal + (495 - focal) * skim,
        roll=bank * (1 - skim) - 0.10 * sin(pi * rise),
    )


type Grid = tuple[tuple[Point3, ...], ...]


@cache
def _skin() -> Grid:
    grid: Grid = _ORIGINAL.grid(slices=_LOOPS, rails=_RAILS)
    return grid


def _weave(p: Pen, t: float, beat: float, outside: float) -> None:
    seconds = (t - 202627) * 0.001
    flat = ease(214775, 218448, t)
    skin = KleinBottle(flatten=flat)
    grid = skin.grid(slices=_LOOPS, rails=_RAILS) if flat else _skin()
    for j in range(_LOOPS):
        a = tau * j / _LOOPS
        spine = skin.offset_point(a)
        near = ease(21, 4, dist(spine, p.view.eye))
        wave = (0.5 + 0.5 * cos(a * 5 - seconds * 3.35)) ** 9
        strength = 0.16 + 0.69 * near + 0.34 * outside
        hint = (0.99 if j % 4 == 0 else 0.36) + beat * 0.31 * wave
        crosslight = hint * strength * (1 - flat)
        for k, c in enumerate(grid[j]):
            name = f"bottle/{j}/{k}"
            p.line(name, c, grid[j][(k + 1) % _RAILS], 1.05 + outside * 1.55, crosslight)
            if k % 2 == 0:
                p.line(
                    name + "/rail",
                    c,
                    grid[j + 1][k],
                    1.06 + outside * (1.4 if k % 4 else 2.6),
                    strength * (0.56 + 0.39 * wave),
                )
            if j % 4 == 0 and k % 4 == 0:
                p.point(
                    name + "/node",
                    c,
                    1.3 + outside * 2.4,
                    strength * (0.6 + 0.34 * wave) * (1 - flat),
                    9,
                )
        if j % 8 == 0:
            p.star(f"bottle/axis/{j}", spine, (1.4 + wave * 1.8) * (1 + outside), 0.84)


def reversal(frame: PathFrame, t: float, peak: Peak) -> None:
    """Hold the whole surface in view before entering it on the red phrase."""
    s = (t - 202627) * 0.001
    u = orbit(t)
    outside = ease(211350, 215600, t) + ease(204640, 200630, t)
    p = Pen(frame, lens(journey(t), t), DUALITY, ease(194280, 195127, t))
    beat = peak.pulse(t, 136)
    _weave(p, t, beat, outside)
    p.star("bottle/guide", _center(u + 0.49), 1.74 + beat * 0.69, 1 - outside)
    for j in range(1, 14):
        p.point(
            f"bottle/thread/{j}",
            _center(u + 0.49 - 0.012 * j),
            0.91,
            (1 - j / 14) * (1 - outside),
            4,
        )
    if t < 202627:
        p.star("bottle/lamp", _ZERO, 6.3, 1 - ease(197000, 201132, t))
        for k in range(4):
            rail = tuple(
                xz(
                    16 + 2.6 * cos(tau * q * 4),
                    q * tau + 0.1 * s,
                    2.74 * (k - 1.5) + 4.6 * sin(tau * q * 2 + 0.2 * s),
                )
                for q in (j / 135 for j in range(136))
            )
            p.path(f"bottle/shell/{k}", rail, 2.1, 0.28 * ease(201900, 199600, t))
    motif(p, t, 198877, peak.attacks, (9, 9, -9), (5, 0, -1.5), (0, 5, 0), pi / 2, 0.54, 5.1)
    if 206377 <= t < 210000:
        basis = journey(209000)
        center = add(add(add(basis.eye, basis.forward, 12), basis.right, 6.25), basis.vertical, 0.9)
        motif(
            p,
            t,
            206377,
            peak.attacks,
            center,
            scale(basis.right, 1.7),
            scale(basis.vertical, 1.7),
            pi / 2,
            0.45,
            2.6,
        )
    motif(p, t, 213877, peak.attacks, (-8, 5, -9), (5, 0, 1.1), (0, 4.7, 0), 0.77, 0.54, 5.5)
    haze = ease(195127, 198877, t) * ease(202627, 200752, t)
    veil(p, (-11, -4, 0), (12, 0, 2), (0, 6, 0), s + 14, haze, 47)
    p.flush()


def close_up(frame: PathFrame, t: float, gestures: Gestures) -> None:
    """Draw the tear close to the camera over both surfaces."""
    for phrase in (2, 3):
        if active(phrase, t, gestures=gestures):
            p = Pen(frame, lens(journey(t), t), DUALITY)
            fracture(p, journey(TRIPLETS[phrase][0] + 470), phrase, t, gestures=gestures)
            p.flush()
