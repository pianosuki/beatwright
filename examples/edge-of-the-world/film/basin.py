"""The waterline between the basilica and the five pools.

All times are song milliseconds. Use `join_at(t)` and paint with its `nave`
camera during [START, SANCTUARY_END). From TRANSFER, `Join.carrying()` retires
the sanctuary's six rim profiles, eight flat ripples and reflected lamp.
Keep reflections and waterwork under `1 - join.silver()`, and multiply the
wall exposure by `join.walls()`. While carrying, use `1.05 * join.tile(mid)`
for floor strokes whose clipped midpoint is below y = 0.31.

Flush the sanctuary before calling the inlet with `Pen(frame, wake.camera(t),
score)`. The inlet draws at full alpha beginning at TRANSFER. FINISH hands
the view back to the ordinary five-pool camera.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from functools import lru_cache
from math import hypot, pi, sin
from typing import ClassVar, NamedTuple, Self

from geomotif.spatial import Camera, CameraPose, Point3

from .space import add, ease, film_pose, mix
from .space import scale as scale_point

START, TRANSFER, STRIKE, SANCTUARY_END, FINISH = 46200, 47800, 48877, 51000, 52750
WATER, NAVE_RADIUS, POOL_RADIUS = 0.06, 5.15, 3.85
NAVE_RIPPLES = 8
POOL_RIPPLES = 2 * NAVE_RIPPLES
NAVE_RIPPLE_WIDTH = 0.81
REFLECTION_SIZE = 2.75
REFLECTION_OPACITY = 0.85
STONE_WIDTH_SCALE = 1.16
SURFACE = (0.0, WATER, 0.0)
LAMP = (0.0, 4.25, 0.0)
CROWN = 22.25
LAST_EYE = (0.74, 9.30, -2.06)


class Moulding(NamedTuple):
    """One lathed rim profile in nave units, with its stroke appearance."""

    radius: float
    height: float
    opacity: float
    width: float = 1.4


MOULDING = (
    Moulding(5.14, 0.11, 0.56),
    Moulding(5.19, 0.23, 0.67),
    Moulding(5.29, 0.29, 0.61, 2.1),
    Moulding(5.43, 0.24, 0.48),
    Moulding(5.60, 0.11, 0.41),
    Moulding(5.69, 0.05, 0.34),
)


def mirror(point: Point3) -> Point3:
    """Reflect a nave point across the basin's water plane."""
    x, y, z = point
    return x, 2 * WATER - y, z


def nave_ripple(t: float, index: int) -> float:
    """Give the radius of one of the eight sanctuary ripples in nave units."""
    return 0.47 + index * 0.57 + 0.08 * sin(0.00089 * t + index * 0.8)


def slow(start: float, end: float, t: float) -> float:
    """Ease with zero velocity and acceleration at both ends."""
    u = min(1.0, max(0.0, (t - start) / (end - start)))
    return u * u * u * (10 + u * (-15 + 6 * u))


def camera(t: float, coda: bool = False) -> Camera:
    """Follow the basilica camera on the opening or coda clock."""
    if not coda:
        swell = slow(6000, 30500, t)
        lower = slow(28900, 50900, t)
        eye = add(add((1.13, 1.47, -5.90), (0.95, 8.05, -1.13), swell), (-0.45, -3.11, 0.49), lower)
        fall = slow(16900, 35300, t)
        turn = slow(34700, 50500, t)
        aim = mix(
            mix((-0.49, CROWN + 0.66, 0.70), (0.10, 4.78, 0.11), fall), (0.06, -3.38, 0.18), turn
        )
        aim = add(aim, (-1.14, 0.0, 1.57), sin(pi * fall))
        roll = -0.085 + 0.208 * slow(0, 24100, t) - 0.16 * turn
        return Camera(eye=eye, target=aim, focal=826 - 143 * swell - 54 * turn, roll=roll)

    retreat = slow(287100, 294050, t)
    follow = slow(294750, 300000, t)
    turn = slow(299580, 307350, t)
    high = add(add((1.04, 6.0, -5.50), (0.67, -0.48, -3.82), retreat), (-0.43, 4.3, 2.42), follow)
    eye = mix(high, LAST_EYE, turn)
    up = add(
        add((-0.38, CROWN + 0.68, 0.55), (0.52, -11.10, 0.56), retreat),
        (-0.40, 11.82, -0.57),
        follow,
    )
    aim = add(mix(up, (0.04, -1.34, 0.10), turn), (-0.75, -0.50, 2.39), sin(pi * turn))
    lens = 769 - 373 * retreat + 305 * follow
    return Camera(
        eye=eye,
        target=aim,
        focal=lens + (574 - lens) * turn,
        roll=-0.088 + 0.147 * follow - 0.066 * turn,
    )


def pool_motion(t: float) -> tuple[float, float, float]:
    """Return seconds since the first chord, pullback progress and dive progress."""
    return (t - STRIKE) * 0.001, ease(STRIKE, 60700, t), ease(55100, 64400, t)


def pool_camera(t: float) -> Camera:
    """Pull back over the five pools, with the central pool at the origin."""
    _, drift, dive = pool_motion(t)
    eye = mix(mix((0.0, 7.0, -4.2), (4.35, 14.3, -3.3), drift), (-0.45, 0.25, 1.9), dive)
    return Camera(
        eye=eye,
        target=(0.0, 0.0, 1.8 * drift + 5.2 * dive),
        focal=618,
        roll=-0.14 * sin(drift * pi) + 0.17 * sin(pi * dive),
    )


@dataclass(frozen=True, slots=True)
class Join:
    """The same moving view in central-pool and nave coordinates.

    Multiply nave distances by `scale` after subtracting `surface`.
    `lamp` is the reflected lamp in central-pool coordinates. To use `pool`
    with a river-local Pen, translate its eye and target by `-wake.MOUTH`
    as in `wake.camera(t)`.
    """

    t: float
    pool: Camera = field(init=False)
    nave: CameraPose = field(init=False)
    scale: ClassVar[float] = POOL_RADIUS / NAVE_RADIUS
    surface: ClassVar[Point3] = SURFACE
    lamp: ClassVar[Point3] = scale_point(add(mirror(LAMP), SURFACE, -1), scale)

    def __post_init__(self: Self) -> None:
        source, destination = film_pose(camera(self.t)), film_pose(pool_camera(self.t))
        u = ease(START, FINISH, self.t)
        eye = mix(self.to_pool(source.eye), destination.eye, u)
        forward = mix(source.forward, destination.forward, u)
        pool = Camera(
            eye=eye,
            target=add(eye, forward),
            up=mix(source.vertical, destination.vertical, u),
            focal=source.focal + (destination.focal - source.focal) * u,
        )
        nave_eye = add(self.surface, eye, 1 / self.scale)
        object.__setattr__(self, "pool", pool)
        object.__setattr__(self, "nave", replace(film_pose(pool), eye=nave_eye))

    def to_pool(self: Self, point: Point3) -> Point3:
        """Express a nave point in central-pool coordinates."""
        return scale_point(add(point, self.surface, -1), self.scale)

    def carrying(self: Self) -> bool:
        """Tell the sanctuary when to stop drawing the transferred geometry."""
        return self.t >= TRANSFER

    def lift(self: Self) -> float:
        """Raise the reflected lamp into the spring by the first chord."""
        return ease(TRANSFER, STRIKE, self.t)

    def silver(self: Self) -> float:
        """Fade sanctuary reflections and waterwork by this fraction."""
        return ease(TRANSFER, 48600, self.t)

    def walls(self: Self) -> float:
        """Keep this fraction of the sanctuary's wall exposure during the join."""
        return 1 - ease(48300, 50000, self.t)

    def lip(self: Self) -> float:
        """Flatten the six mouldings into the pool rim and admit pool dust."""
        return ease(48200, 50000, self.t)

    def wave(self: Self, phase: float) -> float:
        """Release a ripple's pool motion at its normalized radial phase."""
        delay = phase * 1390
        return ease(48280 + delay, 48940 + delay, self.t)

    def ripple(self: Self, index: int, normal: float) -> float:
        """Split eight flat nave ripples into sixteen rings in pool units."""
        radius = nave_ripple(self.t, index // 2) * self.scale
        return radius + (normal - radius) * self.wave((index + 0.5) / POOL_RIPPLES)

    def tile(self: Self, midpoint: Point3) -> float:
        """Keep this fraction of a floor joint at its midpoint in nave units."""
        radius = hypot(midpoint[0], midpoint[2])
        onset = 48800 + min(1350.0, max(0.0, radius - 5.6) * 110)
        return 1 - ease(onset, onset + 800, self.t)


@lru_cache(maxsize=256)
def join_at(t: float) -> Join | None:
    """Return the shared view only during the waterline interval."""
    return Join(t) if START <= t < FINISH else None
