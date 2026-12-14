"""Draw the five fractures close to the camera.

Times are song milliseconds. The cut follows the viewing eye while
retaining the anchor's orientation and part of its placement.
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import accumulate, pairwise
from math import cos, exp, pi, sin, sqrt, tau
from typing import TYPE_CHECKING

from ._fault_data import CONTOURS, STROKE_MS
from .accent import TRIPLETS
from .brush import Pen, noise
from .space import add, cross, dot, ease, mix, roll, scale

if TYPE_CHECKING:
    from collections.abc import Callable

    from geomotif.spatial import Camera, Point3

    from beatwright.imports.rhythm import HitObject, Point, Rhythm


@dataclass(frozen=True, slots=True)
class Stroke:
    """Attack time, played duration, and 33 normalized arc-length samples."""

    at: int
    ms: float
    points: tuple[Point, ...]


type Gesture = tuple[Stroke, Stroke, Stroke]
type Gestures = tuple[Gesture, ...]


@dataclass(frozen=True, slots=True)
class _Shot:
    angle: float
    pixels: float
    depth: float
    dx: float
    dy: float
    yaw: float


_SHOTS = (
    _Shot(-0.73, 262, 175, -22, 112, 0.12),
    _Shot(0.86, 324, 220, -43, -35, -0.10),
    _Shot(-0.41, 310, 57, -143, 2, 0.05),
    _Shot(-0.21, 358, 57, 0, 7, -0.04),
    _Shot(-0.065, 282, 28, 16, 63, -0.04),
)
_ATTACKS = TRIPLETS[: len(_SHOTS)]
_STEPS = 32
_NORMAL: Point3 = (0.0, 0.0, 1.0)
DEFAULT_GESTURES: Gestures = tuple(
    (Stroke(a, STROKE_MS, left), Stroke(b, STROKE_MS, right), Stroke(c, STROKE_MS, left))
    for (a, b, c), (left, right) in zip(_ATTACKS, CONTOURS, strict=True)
)


def _sample(note: HitObject) -> tuple[complex, ...]:
    if note.kind != "slider" or note.end <= note.time:
        raise ValueError(f"Expected a played slider at {note.time} ms")
    points = tuple(complex(x - 256, 192 - y) for x, y in note.points)
    # Repeated adjacent vertices contribute no arc length.
    points = tuple(p for i, p in enumerate(points) if i == 0 or p != points[i - 1])
    if len(points) < 2:
        raise ValueError(f"Expected a nonzero contour at {note.time} ms")
    distances = tuple(accumulate((abs(b - a) for a, b in pairwise(points)), initial=0.0))
    samples = []
    j = 1
    for i in range(_STEPS + 1):
        distance = distances[-1] * i / _STEPS
        while j + 1 < len(points) and distances[j] < distance:
            j += 1
        lo, hi = distances[j - 1], distances[j]
        samples.append(points[j - 1] + (points[j] - points[j - 1]) * ((distance - lo) / (hi - lo)))
    return tuple(samples)


def _normalized(contour: tuple[complex, ...], center: complex, radius: float) -> tuple[Point, ...]:
    relative = ((p - center) / radius for p in contour)
    return tuple((round(p.real, 9), round(p.imag, 9)) for p in relative)


def read_gestures(rhythm: Rhythm) -> Gestures:
    """Derive the five cuts from a rhythm loaded with Beatwright's read_rhythm.

    Each pair shares a bounding box and radius. The third attack retraces
    the first. Round durations and coordinates to the precision of the stored score.
    """
    by_time = {note.time: note for note in rhythm.objects}
    gestures: list[Gesture] = []
    for times in _ATTACKS:
        try:
            first, second, third = (by_time[t] for t in times)
        except KeyError as error:
            raise ValueError(f"Missing fracture attack at {error.args[0]} ms") from error
        left, right = _sample(first), _sample(second)
        if _sample(third) != left:
            raise ValueError(f"Third stroke has left the original fault at {third.time} ms")
        points = left + right
        x, y = [p.real for p in points], [p.imag for p in points]
        center = complex(min(x) + max(x), min(y) + max(y)) / 2
        radius = max(abs(p - center) for p in points)

        left_xy = _normalized(left, center, radius)
        right_xy = _normalized(right, center, radius)
        gestures.append(
            (
                Stroke(first.time, round(first.end - first.time, 6), left_xy),
                Stroke(second.time, round(second.end - second.time, 6), right_xy),
                Stroke(third.time, round(third.end - third.time, 6), left_xy),
            )
        )
    return tuple(gestures)


def active(k: int, t: float, *, gestures: Gestures = DEFAULT_GESTURES) -> bool:
    """Return whether cut k (0 through 4) is in its draw window, including its fade."""
    if not 0 <= k < min(len(_SHOTS), len(gestures)):
        raise IndexError(f"No fracture at index {k}")
    first, _, third = gestures[k]
    return first.at <= t < third.at + 1010


def _flash(age: float, decay: float) -> float:
    return 0.0 if age < 0 else exp(-age / decay)


def _progress(age: float, duration: float) -> float:
    return min(1.0, max(0.0, age / duration))


def _locate(lip: tuple[Point3, ...], progress: float) -> Point3:
    step = _STEPS * progress
    i = min(_STEPS - 1, int(step))
    return mix(lip[i], lip[i + 1], step - i)


def _unit(v: Point3) -> Point3:
    # Match the reference when a branch is born from a nearly stationary tip.
    return scale(v, 1 / max(1e-12, sqrt(dot(v, v))))


def _weight(focal: float, depth: float) -> float:
    return max(0.18, min(4.5, focal / (70 * depth)))


def _face(pen: Pen, name: str, corners: tuple[Point3, ...], level: float) -> None:
    cam = pen.view
    cx, cy = pen.frame.canvas.center
    pixels = []
    for corner in corners:
        offset = add(corner, cam.eye, -1)
        z = dot(offset, cam.forward)
        if z == 0:
            return
        # The cut replaces ink in projected space, including across the near plane.
        pixels.append(
            (
                cx + dot(offset, cam.right) * cam.focal / z,
                cy - dot(offset, cam.vertical) * cam.focal / z,
            )
        )
    pen.flush()
    pen.frame.face(name, pixels, level=level)


def _lips(
    stroke: Stroke, h: int, seed: int, fade: float, fork: float
) -> tuple[tuple[Point3, ...], tuple[Point3, ...]]:
    samples = tuple(
        (x, y, 0.048 * sin(tau * i / _STEPS + h)) for i, (x, y) in enumerate(stroke.points)
    )
    left, right = [], []
    for i, point in enumerate(samples):
        u = i / _STEPS
        tangent = add(samples[min(i + 1, _STEPS)], samples[max(i - 1, 0)], -1)
        across = _unit(cross(tangent, _NORMAL))
        rough = (noise(seed + i) - 0.5) * 0.048 + (noise(seed + 83 + i // 3) - 0.5) * 0.066
        opened = ease(-0.035, 0.127, fork - u)
        gap = (
            fade * 0.020 * (0.54 + 0.58 * noise(seed + 9 * i)) * (1 + opened * (0.38 if h else 2.1))
        )
        pin = sin(pi * u)
        left.append(add(point, add(scale(across, rough - gap), (0.0, 0.0, -0.39 * gap)), pin))
        right.append(add(point, add(scale(across, rough + gap), (0.0, 0.0, 0.39 * gap)), pin))
    return tuple(left), tuple(right)


def _spray(
    pen: Pen,
    at: Callable[[Point3], Point3],
    name: str,
    i: int,
    seed: int,
    width: float,
    level: float,
    born: float,
    opened: float,
    a: Point3,
    b: Point3,
    d: Point3,
) -> None:
    tangent = _unit(add(b, a, -1))
    normal = _unit(cross(tangent, _NORMAL))
    for j in range(3):
        life = opened if j == 2 else born - 37 * j
        if life < 0:
            continue
        key = seed + 172 * i + 13 * j
        sign = 1.0 if (i + j) % 2 else -1.0
        stem = d if sign > 0 else a
        direction = _unit(
            add(
                add(scale(normal, sign), tangent, noise(key) * 2.8 - 1.1),
                (0.0, 0.0, noise(key + 3) - 0.54),
            )
        )
        length = (0.058 + 0.244 * noise(key + 42)) * (1.74 if j == 2 else 1.0)
        growth = ease(0, 218, life)
        prev = stem
        for q in range(1, 8):
            r = min(q / 7, growth)
            end = add(
                add(stem, direction, length * r),
                tangent,
                (noise(key + 23 * q) - 0.5) * 0.051 * sin(pi * r),
            )
            pen.line(
                f"{name}/branch/{j}/{q}",
                at(prev),
                at(end),
                width * (1.39 if j == 0 else 1.12) * (1 - 0.72 * r),
                level * (1 - 0.60 * r),
            )
            prev = end
            if r < q / 7:
                break
        for q in range(5):
            flight = (life - 18 * q) * 0.001
            if flight <= 0:
                continue
            drift = add(
                add(
                    scale(direction, 0.19 + 0.31 * noise(key + 19 * q)),
                    tangent,
                    noise(key + 13 * q) - 0.5,
                ),
                (0.0, 0.0, -0.28 - 0.45 * noise(key + 31 * q)),
            )
            grain = add(stem, drift, flight)
            dust = level * ease(0.80, 0.124, flight)
            pen.point(
                f"{name}/dust/{j}/{q}",
                at(grain),
                width * (0.55 + 1.13 * noise(key + 53 * q)),
                dust,
                0.0 if q else width * 9,
            )
            if q == 0:
                pen.line(
                    f"{name}/trail/{j}",
                    at(grain),
                    at(add(grain, drift, 0.037)),
                    width * 1.05,
                    dust,
                )


def _draw_stroke(
    pen: Pen,
    at: Callable[[Point3], Point3],
    k: int,
    h: int,
    stroke: Stroke,
    third: Stroke,
    t: float,
    fade: float,
    width: float,
    force: float,
) -> None:
    elapsed, last = t - stroke.at, t - third.at
    if elapsed < 0:
        return
    seed = 7001 + 1171 * k + 257 * h
    run, fork = _progress(elapsed, stroke.ms), _progress(last, third.ms)
    left, right = _lips(stroke, h, seed, fade, fork)
    name = f"fault/{k}/{h}"
    for i in range(_STEPS):
        if i >= run * _STEPS:
            break
        u, v = i / _STEPS, min((i + 1) / _STEPS, run)
        born, opened = elapsed - stroke.ms * u, last - third.ms * u
        a, b = left[i], _locate(left, v)
        d, c = right[i], _locate(right, v)
        glow = _flash(born, 248) + _flash(opened, 218) * (0.53 if h else 1.0)
        level = (0.63 + 0.22 * force + 0.26 * glow) * (0.8 + 0.20 * sin(pi * u))
        edge = f"{name}/{i}"
        left_start, left_end, right_end, right_start = at(a), at(b), at(c), at(d)
        if fade > 0.025:
            _face(pen, f"{edge}/cut", (left_start, left_end, right_end, right_start), 0.02 * fade)
        pen.line(f"{edge}/left", left_start, left_end, width * 2.23, level)
        pen.line(f"{edge}/right", right_start, right_end, width * 1.18, level * 0.84)
        if h == 0 and opened >= 0:
            pen.line(
                f"{edge}/seam",
                at(mix(a, d, 0.39)),
                at(mix(b, c, 0.39)),
                width * 0.92,
                level * 0.75,
            )
            for j in range(4):
                along = noise(seed + 59 * i + 5 * j)
                across = noise(seed + 67 * i + 4 * j)
                pin = mix(mix(a, d, across), mix(b, c, across), along)
                pen.point(
                    f"{edge}/pin/{j}",
                    at(pin),
                    width * (0.43 + 0.63 * noise(seed + 71 * i + j)),
                    level * ease(0, 73, opened),
                    0.0 if j else width * 6,
                )
        if i % 3 == 1:
            pen.point(
                f"{edge}/spark",
                left_start,
                width * (1.1 + glow),
                level,
                width * (12 + 23 * glow),
            )
        if i and i % 3 == 0:
            _spray(pen, at, edge, i, seed, width, level, born, opened, a, b, d)
    pen.star(
        f"{name}/head",
        at(_locate(left, run)),
        width * (3.56 + 1.91 * _flash(elapsed, 153)),
        _flash(elapsed, 300),
    )
    if h == 0 and last >= 0:
        pen.star(
            f"{name}/reopen",
            at(_locate(right, fork)),
            width * (4.17 + 2.9 * _flash(last, 219)),
            _flash(last, 359),
        )


def fracture(
    p: Pen, pose: Camera, k: int, t: float, *, gestures: Gestures = DEFAULT_GESTURES
) -> None:
    """Paint cut k at t through p, transporting the cut from its anchor pose.

    Flush surrounding strokes in draw order and keep p's alpha unchanged.
    Use the film's 1280x720 gate and perspective cameras. The caller
    supplies the scene's pose, view, opacity and outer compositing.
    """
    if not active(k, t, gestures=gestures):
        return
    first, second, third = gestures[k]
    age, last = t - first.at, t - third.at
    fade = ease(660 if k in (1, 4) else 1010, 286, last)
    if fade <= 0:
        return

    shot = _SHOTS[k]
    distance = 22.0 if k < 2 else 5.6
    pixel = distance / pose.focal
    origin = mix(p.view.eye, pose.eye, 0.68 * distance / shot.depth)
    pixels = shot.pixels * 1.39 * (1 + 0.075 * age * 0.001)
    angle = shot.angle + (0.11 - 0.00012 * age)
    across = add(scale(pose.right, cos(shot.yaw)), pose.forward, sin(shot.yaw))
    normal = cross(across, pose.vertical)
    plane = add(
        add(origin, pose.forward, distance),
        scale(add(scale(pose.right, shot.dx), pose.vertical, shot.dy), pixel),
        0.38,
    )

    def at(point: Point3) -> Point3:
        x, y, z = roll(point, angle)
        offset = add(add(scale(across, x), pose.vertical, y), normal, z)
        return add(plane, offset, pixel * pixels)

    width = 1 / _weight(pose.focal, distance)
    force = _flash(age, 188) + _flash(t - second.at, 206) + _flash(last, 239)
    p.flush()
    pen = Pen(p.frame, p.view, p.score, p.alpha * fade)
    for h, stroke in enumerate((first, second)):
        _draw_stroke(pen, at, k, h, stroke, third, t, fade, width, force)
    pen.flush()
