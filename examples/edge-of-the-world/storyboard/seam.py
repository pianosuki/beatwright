"""Draw the five precursor scars as scene 15 sprites at song milliseconds."""

from __future__ import annotations

from bisect import bisect_right
from math import atan2, ceil, cos, hypot, pi, sin
from typing import TYPE_CHECKING

from film import cityview, crossing, fault, reversal
from film.accent import lens
from film.brush import noise
from film.space import add, cross, ease, film_pose, mix, roll, scale
from geomotif.spatial import Camera

from .project import Plot, screen, view, weight

if TYPE_CHECKING:
    from collections.abc import Callable

    from film.space import Point3
    from geomotif.spatial import CameraPose

    from .project import Emit

__all__ = ["draw"]

_STARTS = tuple(first.at for first, _, _ in fault.DEFAULT_GESTURES)
type _Transform = Callable[[Point3], Point3]


def _rim_anchor(t: float) -> Camera:
    # Freeze the landing before the arc starts, with the lens at rest.
    land = ease(226300, 233500, t)
    return Camera(
        eye=mix((-7, 33, -15), (6, 3.75, 12), land),
        target=mix((0, 0, 1), (0, 1.90, 19.54), land),
        focal=495 + 125 * land,
        roll=0.08 * sin(pi * land),
    )


def _cameras(index: int, t: int) -> tuple[CameraPose, CameraPose]:
    anchor = _STARTS[index] + 470
    if index == 4:
        return film_pose(lens(crossing.vantage(t), t)), film_pose(_rim_anchor(anchor))
    camera = (cityview.city_camera, cityview.vantage)[index] if index < 2 else reversal.journey
    return film_pose(lens(camera(t), t)), film_pose(camera(anchor))


def _spray(
    plot: Plot,
    world: _Transform,
    project: _Transform,
    feature: int,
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
    tangent = fault._unit(add(b, a, -1))
    normal = fault._unit(cross(tangent, fault._NORMAL))
    for j in range(3):
        life = opened if j == 2 else born - 37 * j
        if life <= 0:
            continue
        key = seed + 172 * i + 13 * j
        sign = 1.0 if (i + j) % 2 else -1.0
        stem = d if sign > 0 else a
        direction = fault._unit(
            add(
                add(scale(normal, sign), tangent, noise(key) * 2.8 - 1.1),
                (0, 0, noise(key + 3) - 0.54),
            )
        )
        extent = (0.058 + 0.244 * noise(key + 42)) * (1.74 if j == 2 else 1.0)
        start = project(stem)
        end = project(add(stem, direction, extent * ease(0, 218, life)))
        x, y, _ = scale(add(start, end), 0.5)
        dx, dy = end[0] - start[0], end[1] - start[1]
        length = hypot(dx, dy)
        block = feature + 10 + j * 10
        if length > 2:
            plot.screen(
                block,
                f"split{key % 12}",
                x,
                y,
                length,
                17 + min(17.0, length * 0.09),
                atan2(dy, dx),
                level * 0.82,
            )
        for q in range(2):
            flight = (life - 18 * q) * 0.001
            if flight <= 0:
                continue
            drift = add(
                add(
                    scale(direction, 0.19 + 0.31 * noise(key + 19 * q)),
                    tangent,
                    noise(key + 13 * q) - 0.5,
                ),
                (0, 0, -0.28 - 0.45 * noise(key + 31 * q)),
            )
            pin = add(stem, drift, flight)
            dust = level * ease(0.80, 0.124, flight)
            if q == 0:
                x, y, _ = project(pin)
                plot.screen(block + 1, "coal", x, y, 24, 24, 0, dust)
                plot.line(block + 2, world(pin), world(add(pin, drift, 0.037)), width * 1.05, dust)
            else:
                plot.dot(block + 3, world(pin), width * (0.58 + noise(key + 53)), dust)


def _stroke(
    plot: Plot,
    world: _Transform,
    index: int,
    h: int,
    stroke: fault.Stroke,
    third: fault.Stroke,
    elapsed: int,
    last: int,
    width: float,
    force: float,
) -> None:
    def project(point: Point3) -> Point3:
        return screen(plot.cam, view(plot.cam, world(point)))

    seed = 7001 + 1171 * index + 257 * h
    base = index * 10000 + h * 4000
    steps = fault._STEPS
    run, fork = fault._progress(elapsed, stroke.ms), fault._progress(last, third.ms)
    left, right = fault._lips(stroke, h, seed, plot.alpha, fork)
    for i in range(ceil(run * steps)):
        feature = base + i * 100
        u, v = i / steps, min((i + 1) / steps, run)
        born, opened = elapsed - stroke.ms * u, last - third.ms * u
        a, b = left[i], fault._locate(left, v)
        d, c = right[i], fault._locate(right, v)
        glow = fault._flash(born, 248) + fault._flash(opened, 218) * (0.53 if h else 1.0)
        level = (0.63 + 0.22 * force + 0.26 * glow) * (0.8 + 0.20 * sin(pi * u))
        wa, wb, wc, wd = world(a), world(b), world(c), world(d)
        pa, pb, pc, pd = (screen(plot.cam, view(plot.cam, point)) for point in (wa, wb, wc, wd))

        # Place the trench between the two lips in screen space.
        center = scale(add(add(add(pa, pb), pc), pd), 0.25)
        axis = scale(add(add(add(pb, pc), pa, -1), pd, -1), 0.5)
        across = scale(add(add(add(pc, pd), pa, -1), pb, -1), 0.5)
        length = hypot(axis[0], axis[1])
        gap = abs(axis[0] * across[1] - axis[1] * across[0]) / max(0.1, length)
        if gap > 1:
            plot.screen(
                feature,
                "sbar",
                center[0],
                center[1],
                length + 2,
                gap * 1.1,
                atan2(axis[1], axis[0]),
                0.95,
            )
        plot.line(feature + 1, wa, wb, width * 2.23, level)
        plot.line(feature + 2, wd, wc, width * 1.18, level * 0.89)
        if h == 0 and opened >= 0:
            plot.line(
                feature + 3,
                world(mix(a, d, 0.39)),
                world(mix(b, c, 0.39)),
                width * 0.98,
                level * 0.8,
            )
            for j in range(2):
                across_lips = noise(seed + 67 * i + 4 * j)
                along_lips = noise(seed + 59 * i + 5 * j)
                pin = mix(mix(a, d, across_lips), mix(b, c, across_lips), along_lips)
                plot.dot(feature + 4 + j, world(pin), width * 0.67, level * ease(0, 73, opened))
        if i % 3 == 1:
            size = 28 + 56 * glow
            plot.screen(feature + 6, "coal", pa[0], pa[1], size, size, 0, level * 0.95)
        if i and i % 3 == 0:
            _spray(plot, world, project, feature, i, seed, width, level, born, opened, a, b, d)

    plot.star(
        base + 3500,
        world(fault._locate(left, run)),
        width * (3.56 + 1.91 * fault._flash(elapsed, 153)),
        fault._flash(elapsed, 300),
    )
    if h == 0 and last >= 0:
        plot.star(
            base + 3501,
            world(fault._locate(right, fork)),
            width * (4.17 + 2.9 * fault._flash(last, 219)),
            fault._flash(last, 359),
        )


def draw(emit: Emit, t: int) -> None:
    """Draw the final stair, portal and fractures at song time t."""
    index = bisect_right(_STARTS, t) - 1
    if index < 0 or not fault.active(index, t):
        return
    first, second, third = fault.DEFAULT_GESTURES[index]
    age, last = t - first.at, t - third.at
    fade = ease(660 if index in (1, 4) else 1010, 286, last)
    if fade < 0.01:
        return

    cam, pose = _cameras(index, t)
    shot = fault._SHOTS[index]
    depth = 22.0 if index < 2 else 5.6
    pixel = depth / pose.focal
    origin = mix(cam.eye, pose.eye, 0.68 * depth / shot.depth)
    offset = add(scale(pose.right, shot.dx), pose.vertical, shot.dy)
    plane = add(add(origin, pose.forward, depth), offset, pixel * 0.38)
    pixels = shot.pixels * 1.39 * (1 + 0.075 * age * 0.001)
    angle = shot.angle + 0.11 - 0.00012 * age
    across = add(scale(pose.right, cos(shot.yaw)), pose.forward, sin(shot.yaw))
    normal = cross(across, pose.vertical)

    def world(point: Point3) -> Point3:
        x, y, z = roll(point, angle)
        offset = add(add(scale(across, x), pose.vertical, y), normal, z)
        return add(plane, offset, pixel * pixels)

    width = 1 / weight(pose.focal, depth)
    force = fault._flash(age, 188) + fault._flash(t - second.at, 206) + fault._flash(last, 239)
    plot = Plot(emit, 15, cam, fade)
    for h, stroke in enumerate((first, second)):
        elapsed = t - stroke.at
        if elapsed < 0:
            break
        _stroke(plot, world, index, h, stroke, third, elapsed, last, width, force)
