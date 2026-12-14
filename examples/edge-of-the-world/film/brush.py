"""Project stroke batches between lights in film draw order."""

from __future__ import annotations

from functools import cache
from math import cos, fmod, pi, sin
from typing import TYPE_CHECKING, Protocol, Self

from beatwright.author.paths import WorldStroke

from . import wake
from .space import add

if TYPE_CHECKING:
    from geomotif.spatial import Camera, CameraPose, Point3

    from beatwright.author.paths import PathFrame

    from .score import Score

DARK = 0.002


def noise(i: int) -> float:
    """Map an integer seed to a repeatable fraction."""
    i ^= i >> 16
    i = (i * 0x7FEB352D) & 0xFFFFFFFF
    i ^= i >> 15
    i = (i * 0x846CA68B) & 0xFFFFFFFF
    return (i ^ (i >> 16)) / 4294967296


def light(frame: PathFrame, name: str, mark: wake.Mark) -> None:
    """Draw a three-band glow with crossed tapered rays and a solid center."""
    x, y, radius, alpha = mark
    # The halo and rays have their own cutoff. A faint core can still be visible.
    if alpha <= 0:
        return
    for band, (radius_ratio, gain) in enumerate(((21.0, 0.17), (7.0, 0.46), (3.0, 0.69))):
        frame.glow(f"{name}_glow_{band}", x, y, radius_ratio * radius, opacity=gain * alpha)
    for direction, sign in (("negative", -1), ("positive", 1)):
        frame.stroke(
            f"{name}_horizontal_{direction}",
            ((x, y, 0.55 * radius), (x + sign * 14 * radius, y, 0.06)),
            opacity=0.78 * alpha,
            response="bright",
        )
        frame.stroke(
            f"{name}_vertical_{direction}",
            ((x, y, 0.46 * radius), (x, y + sign * 8 * radius, 0.06)),
            opacity=0.94 * alpha,
            response="bright",
        )
    frame.disk(f"{name}_core", x, y, radius, opacity=min(alpha, 1.0), gain=max(alpha, 1.0))


class FigurePen(Protocol):
    """A moving score can drive both a continuous stroke and a sequence of sprites."""

    def line(self: Self, name: str, a: Point3, b: Point3, width: float, opacity: float) -> None:
        """Draw a named world segment with a width and opacity."""
        ...

    def point(
        self: Self, name: str, v: Point3, radius: float, opacity: float, halo: float = 0.0
    ) -> None:
        """Place a light with an optional halo at a world point."""
        ...

    def star(self: Self, name: str, v: Point3, radius: float, opacity: float) -> None:
        """Place the traveling star at a world point."""
        ...

    def flush(self: Self) -> None:
        """Finish any pending strokes in draw order."""
        ...


class Pen:
    """Flush adjacent world strokes together before the next visible light."""

    def __init__(
        self: Self, frame: PathFrame, view: Camera | CameraPose, score: Score, alpha: float = 1.0
    ) -> None:
        self.score = score
        self.frame = frame
        self.view = view
        self.alpha = alpha
        self.lines: list[WorldStroke] = []

    def flush(self: Self) -> None:
        """Project the queued lines in one call and preserve their paint order."""
        if self.lines:
            lines = self.lines
            if self.alpha != 1:
                lines = []
                for line in self.lines:
                    opacity = line.opacity
                    if isinstance(opacity, tuple):
                        opacity = tuple(None if o is None else o * self.alpha for o in opacity)
                    else:
                        opacity *= self.alpha
                    lines.append(
                        WorldStroke(
                            line.name, line.points, line.width, line.closed, opacity, line.gain
                        )
                    )
            self.frame.project(
                self.view,
                lines,
                scale=1.0,
                reference_scale=70,
                width_bounds=(0.18, 4.5),
                response="bright",
            )
            self.lines.clear()

    def line(self: Self, name: str, a: Point3, b: Point3, width: float, opacity: float) -> None:
        """Queue an edge with a nominal width at the reference depth."""
        if opacity >= DARK:
            self.lines.append(
                WorldStroke(name, (a, b), width, opacity=min(1.0, opacity), gain=max(1.0, opacity))
            )

    def path(
        self: Self,
        name: str,
        points: tuple[Point3, ...],
        width: float,
        opacity: float | tuple[float, ...],
    ) -> None:
        """Queue a connected path with shared or per-edge light."""
        self.lines.append(WorldStroke(name, points, width, opacity=opacity))

    def _location(self: Self, v: Point3, reach: float) -> tuple[float, float, float] | None:
        q = self.view.project_point(v)
        if q is None:
            return None
        w = max(0.18, min(4.5, q.scale / 70))
        x, y = 640 + q.x, 360 - q.y
        outer = w * reach + 1
        if -outer <= x <= 1280 + outer and -outer <= y <= 720 + outer:
            return x, y, w
        return None

    def point(
        self: Self, name: str, v: Point3, radius: float, opacity: float, halo: float = 0.0
    ) -> None:
        """Place a disk and its optional halo if the light reaches the frame."""
        opacity *= self.alpha
        if opacity < DARK or (at := self._location(v, max(halo, radius))) is None:
            return
        x, y, w = at
        self.flush()
        if halo:
            self.frame.glow(name + "/halo", x, y, w * halo, opacity=0.42 * opacity)
        self.frame.disk(name, x, y, w * radius, opacity=min(1.0, opacity), gain=max(1.0, opacity))

    def star(self: Self, name: str, v: Point3, radius: float, opacity: float) -> None:
        """Draw a point of light with a long horizontal flare."""
        opacity *= self.alpha
        if opacity < DARK or (at := self._location(v, 21 * radius)) is None:
            return
        x, y, w = at
        self.flush()
        light(self.frame, name, wake.Mark(x, y, radius * w, opacity))

    def powder(
        self: Self,
        name: str,
        seconds: float,
        count: int,
        opacity: float,
        offset: Point3 = (0.0, 0.0, 0.0),
    ) -> None:
        """Move slow dust grains through the camera's view."""
        if opacity < DARK:
            return
        for j, (start, speed, r, x, z) in enumerate(_powder()[:count]):
            u = fmod(start + seconds * speed, 1)
            position = add(offset, (x + 0.4 * cos(j + 0.3 * seconds), 12 * (u - 0.5), z))
            self.point(
                f"{name}/{j}",
                position,
                0.65 + 1.8 * r,
                opacity * sin(pi * u) * (0.3 + 0.7 * r),
                12 if r > 0.86 else 0,
            )


@cache
def _powder() -> tuple[tuple[float, ...], ...]:
    return tuple(
        (
            noise(97 * j + 10),
            0.004 + 0.01 * noise(13 * j + 6),
            noise(692 * j + 257),
            (noise(j * 61 + 12) - 0.5) * 42,
            noise(79 * j + 22) * 25 - 5,
        )
        for j in range(430)
    )
