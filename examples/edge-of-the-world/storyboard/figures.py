"""Keep the launch melody and the maker's mark on the same clock as the film."""

from __future__ import annotations

from math import pi
from typing import TYPE_CHECKING, Self

from film import bridge, metropolis, signature
from film.first import FIRST
from film.gate import DUALITY
from film.space import film_pose
from geomotif.spatial import Camera

from .project import Plot

if TYPE_CHECKING:
    from film.space import Point3

    from .project import Emit


class _Figure:
    """Give lines, stars and dots separate identities while a figure draws."""

    def __init__(self: Self, plot: Plot, first: int) -> None:
        self.plot = plot
        self.edge = first
        self.flare = first + 2000
        self.tip = first + 4000

    def line(self: Self, name: str, a: Point3, b: Point3, width: float, opacity: float) -> None:
        self.plot.line(self.edge, a, b, width, opacity)
        self.edge += 1

    def point(
        self: Self, name: str, v: Point3, radius: float, opacity: float, halo: float = 0.0
    ) -> None:
        self.plot.dot(self.tip, v, radius, opacity)
        self.tip += 1

    def star(self: Self, name: str, v: Point3, radius: float, opacity: float) -> None:
        self.plot.star(self.flare, v, radius, opacity)
        self.flare += 1

    def flush(self: Self) -> None:
        """Marks emit immediately, so there is no batch to flush."""


def draw(emit: Emit, t: int) -> None:
    """Emit musical figures with a separate opening ID range."""
    if 110000 <= t < 153877:
        plot = Plot(emit, 6, metropolis.camera(t))
        for base, phrase, center, radius, phase in (
            (10000, FIRST.star, (0, 4.2, 106), 11.4, pi / 2),
            (20000, FIRST.triangle, (0, 3.9, 126), 10.7, -pi / 2),
        ):
            bridge._figure(
                _Figure(plot, base),
                t,
                "opening",
                center,
                radius,
                phase,
                phrase.times,
                phrase.order,
                phrase.reach,
            )
        metropolis._signs(_Figure(plot, 100), t, DUALITY, FIRST)
    if 153056 <= t < 154642:
        middle = film_pose(Camera(eye=(0, 0, -10), focal=700))
        signature._vault(_Figure(Plot(emit, 7, middle), 100), t, "answer")
