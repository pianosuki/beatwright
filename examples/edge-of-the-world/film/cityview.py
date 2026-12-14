"""The city camera track and the chart that bends its streets."""

from __future__ import annotations

from bisect import bisect_left
from dataclasses import dataclass
from math import atan2, cos, exp, pi, sin, sqrt
from typing import TYPE_CHECKING, Self

from geomotif.spatial import Camera, CameraPose

from .space import add, dot, ease, film_pose, mix, roll, scale

if TYPE_CHECKING:
    from .space import Point3

DECK_Y = -3.0
SEA_Y = -19.0
BASE_Y = -8.8
FIRST_ROW = 268.0
BLOCK = 22.0
FULL_CURVATURE = 1 / 71


@dataclass(frozen=True, slots=True)
class _Shot:
    seconds: float
    eye: Point3
    gaze: Point3
    focal: float
    bank: float


_KEYS = (
    _Shot(-0.877, (0, 0, -9), (0, 0, 1), 500, 0),
    _Shot(0, (0, 0, 0), (0, 0, 1), 500, 0),
    _Shot(2.4, (1.6, 0.9, 34), (-0.04, -0.035, 1), 496, 0.042),
    _Shot(4.45, (-1.5, -0.25, 63), (0.05, 0.088, 1), 506, -0.052),
    _Shot(6.4, (1.25, 2.15, 93), (-0.025, 0.047, 1), 496, 0.031),
    _Shot(9.7, (12.5, 4.4, 143), (-0.133, -0.06, 1), 509, 0.053),
    _Shot(12.3, (6.55, 3.8, 185), (-0.086, -0.067, 1), 522, -0.038),
    _Shot(15, (0, 0.2, 234), (0, 0.02, 1), 516, 0),
    _Shot(18.5, (-1, 1.4, 291), (0.06, 0.115, 1), 514, -0.045),
    _Shot(22.4, (4, 5, 355), (-0.115, 0.195, 1), 514, 0.07),
    _Shot(26.2, (-1.5, 10, 415), (-0.23, 0.20, 1), 525, 0.09),
    _Shot(29.1, (-12, 20, 458), (-0.22, 0.27, 1), 508, -0.055),
    _Shot(31.9, (-29, 47, 491), (0.13, 0.012, 1), 475, -0.088),
    _Shot(34.5, (-63, 98, 494), (0.45, -0.42, 1), 443, -0.09),
    _Shot(37.2, (-120, 161, 469), (0.81, -0.82, 1), 460, -0.054),
    _Shot(40.6, (-181, 197, 418), (0.84, -0.62, 1), 496, -0.024),
    _Shot(45.623, (-205, 208, 385), (0.92, -0.63, 1), 532, 0),
)
_KEY_TIMES = tuple(key.seconds for key in _KEYS)


def last_glint(t: float) -> Point3:
    """Locate the suspended lamp at song time t in milliseconds."""
    travel = 1 - ease(145000, 153877, t)
    return 22 + 2.2 * travel, 59 + 1.3 * travel, 557 - 3 * travel


def _direction(p: Point3) -> Point3:
    return scale(p, 1 / sqrt(dot(p, p)))


def city_camera(t: float, crown: bool = True) -> Camera:
    """Follow the streets and crane toward the lamp at song time t in milliseconds."""
    seconds = min(_KEY_TIMES[-1], max(_KEY_TIMES[0], (t - 108877) * 0.001))
    i = max(0, bisect_left(_KEY_TIMES, seconds) - 1)
    lo, a, b, hi = (
        _KEYS[max(0, i - 1)],
        _KEYS[i],
        _KEYS[i + 1],
        _KEYS[min(i + 2, len(_KEYS) - 1)],
    )
    span = b.seconds - a.seconds
    u = (seconds - a.seconds) / span
    left = 1 / (b.seconds - lo.seconds)
    right = (0.16 if b is hi else 1) / (hi.seconds - a.seconds)
    blend = ease(0, 1, u)

    def cubic(start: float, end: float, before: float, after: float) -> float:
        da = (end - before) * left
        db = (after - start) * right
        return start + (end - start) * blend + span * u * (1 - u) * (da * (1 - u) - db * u)

    def vector(start: Point3, end: Point3, before: Point3, after: Point3) -> Point3:
        x, y, z = map(cubic, start, end, before, after, strict=True)
        return x, y, z

    eye = vector(a.eye, b.eye, lo.eye, hi.eye)
    glint = last_glint(t)
    direction = mix(
        _direction(vector(a.gaze, b.gaze, lo.gaze, hi.gaze)),
        _direction(add(glint, eye, -1)),
        ease(146100, 151000, t),
    )
    focal = cubic(a.focal, b.focal, lo.focal, hi.focal)
    bank = cubic(a.bank, b.bank, lo.bank, hi.bank)
    if crown and t > 125752:
        curl = ease(133400, 142300, t)
        leave = ease(141627, 153877, t)
        bank = bank * (1 - ease(125752, 126700, t)) + 0.11 * sin(pi * curl) - 0.52 * sin(pi * leave)
        if curl:
            crane = mix((3.2, 57, 484), (-23, 78, 121), leave)
            eye = mix(eye, crane, curl)
            direction = mix(_direction(direction), _direction(add(glint, crane, -1)), curl)
            focal += (417 + 100 * leave - focal) * curl
    return Camera(eye=eye, target=add(eye, direction), focal=focal, roll=bank)


def vantage(t: float) -> Camera:
    """Keep the camera aimed at the lamp as the pillars meet their sight lines."""
    city = film_pose(city_camera(t))
    shift = ease(147314, 155540, t)
    bank = atan2(city.right[1], city.vertical[1])
    return Camera(
        eye=mix(city.eye, (-144, 158, 97), shift),
        target=last_glint(t),
        focal=city.focal + (553 - city.focal) * shift,
        roll=bank * (1 - shift),
    )


def view_point(camera: Camera | CameraPose, point: Point3) -> Point3:
    """Return camera coordinates, including for points outside the clip volume."""
    offset = add(point, camera.eye, -1)
    return dot(offset, camera.right), dot(offset, camera.vertical), dot(offset, camera.forward)


def fog(z: float, reach: float = 235) -> float:
    """Return the city's remaining light at view depth z."""
    return 0.14 + 0.86 * exp(-max(0.0, z) / reach)


def in_view(camera: Camera | CameraPose, point: Point3, radius: float) -> bool:
    """Test a bounding sphere against the city's padded 1280 by 720 gate."""
    x, y, z = view_point(camera, point)
    depth = z + radius
    focal: float = camera.focal
    pad = radius * focal
    return (
        depth > 0.16 and abs(x) * focal < 660 * depth + pad and abs(y) * focal < 380 * depth + pad
    )


def land_left(z: float) -> float:
    """Return the left shore's chart x at depth z."""
    x = -133 - 27 * sin((z - 244) * 0.010) + 9 * sin(z * 0.034)
    return x + (28 - x) * ease(566, 757, z)


def land_right(z: float) -> float:
    """Return the right shore's chart x at depth z."""
    x = 206 + 17 * sin((z - 230) * 0.016) + 8 * sin(z * 0.046)
    return x + (28 - x) * ease(607, 757, z)


def shore_z(x: float) -> float:
    """Return the front shore's chart depth at x."""
    return 221 - 59 * min(1.0, abs(x) / 220) + 11 * sin(0.045 * x) + 5 * sin(0.109 * x)


@dataclass(frozen=True, slots=True)
class Terrain:
    """Place streets in world units with an explicit curvature in inverse world units."""

    curvature: float = FULL_CURVATURE

    @classmethod
    def at(cls: type[Self], t: float) -> Self:
        """Bend the city during the approach to the crown at song time t."""
        return cls(ease(125752, 141627, t) / 71)

    def land(self: Self, x: float, y: float, z: float) -> Point3:
        """Map a chart point onto the coast or the curled streets."""
        bend = ease(390, 746, z)
        coast = ease(45, 175, abs(x))
        flat = (
            x + bend * (41 + 12 * sin(x * 0.025)),
            y,
            z + bend * (0.22 * x + 13 * sin(x * 0.023)) + coast * 3 * sin(z * 0.021),
        )
        if self.curvature <= 0:
            return flat
        k = self.curvature * (0.86 + 0.14 * ease(260, 500, z))
        a = x * k
        across = sin(a) * (1 / k - y)
        up = y * cos(a) + 2 * sin(a * 0.5) ** 2 / k
        twist = self.curvature * 71 * (z - 407) * 0.0031
        curled = add(roll((across, up - 70, z), twist), (0, 70, 0))
        return mix(flat, curled, ease(0, 0.34, self.curvature * 71))
