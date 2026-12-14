"""Deliver the near meridian and the world beyond its disk as sprite records."""

from __future__ import annotations

from bisect import bisect_right
from math import cos, exp, pi, sin, tau
from typing import TYPE_CHECKING

from film.gate import _LONG_NOTES, DUALITY, _flash
from film.space import add, ease, mix

from .project import Plot
from .rim_camera import edge_view, portal_view
from .rim_disk import disk
from .rim_gate import gate

if TYPE_CHECKING:
    from film.space import Point3

    from .project import Emit

# The attacks through the pickup join the gate score, then the outward arcs.
# fmt: off
_ATTACKS = (
    215517, 215752, 216103, 216455, 216806, 216923, 217158, 217275, 217392, 217509,
    217627, 218095, 218212, 218330, 218447, 218564, 218916, 219267, 219619, 219853,
    219970, 220205, 220322, 220673, 220908, 221142, 221377, 221728, 222080, 222431,
    222783, 223017, 223252, 223603, 223955, 224306, 224423, 224658, 224775, 224892,
    225009, 225127, 225595, 225712, 225830, 225947, 226064, 226416, 226767, 227119,
    227353, 227470, 227705, 227822, 228173, 228408, 228642, 228877, 229228, 229580,
    229931, 230283, 230517, 230752, 231103, 231455,
    *DUALITY.attacks, *_LONG_NOTES[2:],
)
# fmt: on
_REPLY_A = (221377, 221728, 222080, 222431, 222783, 223252, 223603, 223955)
_REPLY_B = (228877, 229228, 229580, 229931, 230283, 230752, 231103, 231455)


def _motif(
    p: Plot,
    t: int,
    notes: tuple[int, ...],
    center: Point3,
    u: Point3,
    v: Point3,
    phase: float,
    width: float,
) -> None:
    if not notes[0] <= t <= notes[-1] + 675:
        return
    for triangle, times in enumerate((notes[:5], notes[5:])):
        n = len(times)
        offset = 5 if triangle else 0
        root = phase - pi if triangle else phase
        step = -1 if triangle else -2
        fade = ease(times[-1] + (670 if triangle else 492), times[-1] + 265, t)
        points = []
        for j in range(n):
            angle = root - tau * j * step / n
            points.append(add(add(center, u, cos(angle)), v, sin(angle)))
        for j, note in enumerate(times):
            dt = t - note
            if dt < 0:
                break
            index = offset + j
            a = points[j]
            head = mix(a, points[(j + 1) % n], ease(0, 234.375, dt))
            light = fade * 0.54
            p.line(20000 + index, a, head, width, light * (0.66 + 0.34 * _flash(dt, 430)))
            p.star(22000 + 2 * index, a, width * 0.82, light * 0.9)
            p.star(22001 + 2 * index, head, width * 1.04, light * _flash(dt, 254))


def _world(emit: Emit, t: int, *, outer: bool) -> None:
    light = ease(292627, 286900, t)
    if t >= 247394 and not outer:
        cam = portal_view(t)
        light *= ease(250780, 250390, t)
    else:
        cam = edge_view(t)
        if outer:
            light *= ease(249502, 250820, t)
    p = Plot(emit, 14 if outer else 13, cam, light)
    rise = ease(225127, 233000, t)
    turn = ease(249502, 273877, t)
    outside = ease(247627, 256800, t)
    age = _ATTACKS[bisect_right(_ATTACKS, t) - 1] - t
    disk(p, t, rise, outside, exp(age / 165), exp(age / 210), outer=outer)
    _motif(p, t, _REPLY_A, (9, 10, 6), (4, 0, -0.3), (0, 3.4, 1.9), 0.6, 4.6)
    _motif(p, t, _REPLY_B, (-5, 6, 10), (4, 0, 0.8), (0, 3.5, 2.0), 0.45, 4.7)
    gate(p, t, rise, turn, exp(age / 137), outer=outer)


def draw(emit: Emit, t: int) -> None:
    """Emit scene 13 before scene 14 wherever their song windows overlap.

    The caller handles the global
    exposure and composite order between scene families.
    """
    if 215752 <= t < 250780:
        _world(emit, t, outer=False)
    if 247850 <= t < 292627:
        _world(emit, t, outer=True)
