"""Move through a six-point cut and find the choir in the distant disk."""

from __future__ import annotations

from math import pi, sin
from typing import TYPE_CHECKING

from geomotif.spatial import Camera

from beatwright.author.paths import PathMask

from .basin import CROWN
from .basin import camera as sanctuary
from .gate import GATE_CENTRE, bevel
from .reversal import journey
from .space import add, dot, ease, mix, pitch, scale, unit, xz, yaw
from .stone import OCULUS_RADIUS

if TYPE_CHECKING:
    from geomotif.spatial import Point3

    from .gate import GateScore


def _home(view: Camera, t: float) -> Camera:
    # Match the entire circle under a change of units. Matching the
    # projected diameter alone would let the rim and oculus slide apart.
    def carry(v: Point3) -> Point3:
        return yaw(pitch(v, pi), 2.08)

    home = sanctuary(t, True)
    match = ease(275127, 287000, t)
    end = scale(carry(add(home.eye, (0, -CROWN, 0))), 20 / OCULUS_RADIUS)
    eye = mix(view.eye, end, match)
    aim = unit(mix(view.forward, carry(home.forward), match))
    up = mix(view.vertical, carry(home.vertical), match)
    return Camera(
        eye=eye, target=add(eye, aim), up=up, focal=view.focal + (home.focal - view.focal) * match
    )


def vantage(t: float) -> Camera:
    """Climb, look into the disk from outside and settle on the opening at home."""
    if t < 226300:
        return journey(t)
    land = ease(226300, 233500, t)
    arc = ease(232627, 247627, t)
    push = ease(247627, 258877, t)
    turn = ease(249502, 273877, t)
    depart = ease(267000, 291700, t)
    eye = mix((-7, 33, -15), (6 - 2.2 * arc, 3.75 - 0.72 * arc, 12 + arc), land)
    gaze = mix((0, 0, 1), (0, 1.90 + arc * 0.83, 19.54), land)
    angle = -0.95 + 3.06 * turn + 0.25 * depart
    aft = xz(12 + 21 * turn - 22 * depart, angle, 6.1 + 13.5 * turn + 28 * depart)
    center = (0.0, 3.32 * (1 - turn), 20.45 * (1 - turn))
    gaze = mix(gaze, center, push)
    eye = mix(eye, add(center, aft), push)
    roll = -0.10 * sin(pi) + 0.08 * sin(pi * land) - 0.07 * sin(pi * arc) + 0.16 * sin(pi * turn)
    focal = 495 + 125 * land - 126 * push + 95 * depart
    if 247394 <= t < 272002:
        dive = ease(247627, 257002, t)
        hand = ease(258877, 272002, t)
        distant = xz(95 + (31 - 95) * dive, 0.56 + 0.000065 * (t - 247627), 61 + (13.6 - 61) * dive)
        look = mix((0, -10.6, 1), (0, 3.4, 15), ease(249502, 257002, t))
        bank = 0.12 * sin(pi * dive)
        return Camera(
            eye=mix(distant, eye, hand),
            target=mix(look, gaze, hand),
            focal=566 + (focal - 566) * hand,
            roll=bank + (roll - bank) * hand,
        )
    view = Camera(eye=eye, target=gaze, focal=focal, roll=roll)
    return _home(view, t) if t > 275127 else view


def approach(t: float) -> Camera:
    """Continue the near camera with nonzero speed until it crosses the glass."""
    k = max(0.0, min(1.0, (t - 247627) / 3750))
    walk = k * k * (1.73 - 0.73 * k)
    start = (3.8, 3.03, 13.0)
    eye = mix(start, GATE_CENTRE, walk)
    ray = mix(add((0, 2.73, 19.54), start, -1), yaw((0, 0, 7), -0.355), ease(247627, 251377, t))
    return Camera(eye=eye, target=add(eye, ray), focal=620 - 58 * walk, roll=-0.08 * sin(pi * k))


def aperture(view: Camera, t: float, score: GateScore) -> tuple[PathMask, ...] | None:
    """Expand an inverted and then an upright view from the same twelve joints.

    An empty tuple keeps the near view. Once the camera passes the bevel,
    return None to leave the distant view in the entire frame.
    """
    masks = []
    for start, end, inverted in ((247551, 248816, True), (249502, 250924, False)):
        width = ease(start, end, t)
        if width <= 0:
            break
        outline = []
        for j in range(12):
            point = bevel(j, width, -0.05, score=score)
            d = add(point, view.eye, -1)
            z = dot(d, view.forward)
            if z < view.near:
                return None
            outline.append(
                (
                    640 + dot(d, view.right) * view.focal / z,
                    360 - dot(d, view.vertical) * view.focal / z,
                )
            )
        masks.append(PathMask(tuple(outline), inverted))
    return tuple(masks)
