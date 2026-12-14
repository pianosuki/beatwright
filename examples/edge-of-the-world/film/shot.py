"""Capture short pages of the film without keeping the whole movie in memory."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, replace
from fractions import Fraction
from functools import cache
from pathlib import Path
from typing import Self

from PIL import Image

from beatwright.author import Canvas, at_ms
from beatwright.author.paths import Panorama, PathClip, PathFrame, PathLimits, capture_paths

from . import metropolis, wake
from .accent import exposure
from .fault import DEFAULT_GESTURES, Gestures
from .first import FIRST, FirstPeak
from .gate import DUALITY as DOOR
from .gate import GateScore
from .glass import chamber, prelude
from .launch import catapult
from .reversal import close_up, reversal
from .rim import rim
from .sanctuary import Masonry, sanctuary
from .scenery import AFTER_LAST, FIRST_FRAME
from .scenery import draw as river
from .score import DUALITY, FIRST_GATE, Arm, Score
from .second import PEAK, Peak
from .space import ease
from .trefoil import road
from .water import Batch, python_batch, rust_batch

START, END = 62000, 87000
PRELUDE = 160900
FILM_END = 313183


def _check_window(start: int, stop: int) -> None:
    if not 0 <= start < stop <= FILM_END:
        raise ValueError(f"Choose a nonempty window within [0, {FILM_END}) ms")


def movie_grid(start: int, stop: int, fps: int) -> None:
    """Include the song's last fractional frame without rounding any interior cut."""
    _check_window(start, stop)
    if fps not in (30, 60) or start * fps % 1000 or (stop != FILM_END and stop * fps % 1000):
        raise ValueError("Use frame-aligned movie times at 30 or 60 fps. Try multiples of 100 ms.")


@cache
def dust() -> Panorama:
    """Load the same equal-area sky for every page."""
    with Image.open(Path(__file__).with_name("dust.png")) as sky:
        if sky.mode != "L" or sky.size != (4096, 768):
            raise ValueError("The sky needs a 4096 by 768 grayscale texture")
        return Panorama(sky.width, sky.height, sky.tobytes())


@dataclass(frozen=True, slots=True)
class Film:
    """Change one parameter here and render a still before committing to a movie."""

    score: Score = DUALITY
    batch: Batch = python_batch
    reed_height: float = 1.0
    arms: tuple[Arm, ...] = FIRST_GATE
    peak: Peak = PEAK
    gestures: Gestures = DEFAULT_GESTURES
    gate: GateScore = DOOR
    first: FirstPeak = FIRST
    masonry: Masonry | None = None
    uhd: bool = False

    def __post_init__(self: Self) -> None:
        wake.check_reed_height(self.reed_height)

    def accelerated(self: Self) -> Self:
        """Load trusted extension code only on request and in the process doing the work."""
        from .masonry import rust_masonry

        return replace(self, batch=rust_batch(), masonry=rust_masonry())

    def draw(self: Self, now: Fraction, frame: PathFrame) -> None:
        """Keep overlapping scenes in paint order on a single song clock."""
        t = float(now)
        if 0 <= t < 51000:
            sanctuary(frame, t, self.masonry)
            if t < FIRST_FRAME:
                return
        if FIRST_FRAME <= t < AFTER_LAST:
            river(
                now,
                frame,
                score=self.score,
                arms=self.arms,
                batch=self.batch,
                reed_height=self.reed_height,
            )
        if t <= metropolis.START:
            return
        if t < metropolis.END:
            metropolis.fly(frame, t, self.gate, self.first, uhd=self.uhd)
        if 153180 <= t < 184500:
            chamber(frame, t, ease(153180, 154077, t) * ease(184500, 182430, t), self.peak)
        if t < PRELUDE:
            metropolis.fractures(frame, t, self.gestures)
            return
        if 182500 <= t < 187698:
            catapult(
                frame,
                self.score,
                self.peak.arms,
                t,
                ease(182500, 183877, t) * ease(187698, 187627, t),
                peak=self.peak,
            )
        prelude(frame, t, 1.0, self.peak)
        if 187604 < t < 199080:
            road(frame, t, ease(187604, 187690, t) * ease(199080, 196405, t), self.peak)

        if 194280 <= t < 218500:
            reversal(frame, t, self.peak)
        if 194280 <= t < 292627:
            rim(frame, t, self.peak, self.gestures, self.gate)
            close_up(frame, t, self.gestures)
        if t >= 286000:
            sanctuary(frame, t, self.masonry)

    def page(self: Self, start: int, stop: int, fps: int = 60) -> PathClip:
        """Return editable path samples on the song clock for at most a second."""
        _check_window(start, stop)
        if stop - start > 1000:
            raise ValueError("Select up to one second per page")
        limits = (
            PathLimits(max_vertices=131_072)
            if stop > metropolis.START and start < metropolis.END
            else PathLimits()
        )
        if self.uhd:
            limits = replace(limits, max_work=536_870_912)
        return capture_paths(
            self.draw,
            canvas=Canvas(1280, 720),
            during=(at_ms(start), at_ms(stop)),
            fps=fps,
            panorama=dust() if start < 129200 and stop > 77880 else None,
            limits=limits,
        )

    def still(self: Self, time_ms: int, width: int = 1280) -> Image.Image:
        """Paint the exact time requested, even between film frames."""
        frame = self.page(time_ms, time_ms + 1)
        pixels = frame.render(
            time_ms, width=width, exposure=exposure(Fraction(time_ms)), format="rgb24"
        )
        return Image.frombytes("RGB", (width, len(pixels) // (width * 3)), pixels)

    def pages(self: Self, start: int, stop: int, fps: int) -> Iterator[PathClip]:
        """Keep the start and end of a movie exactly on the requested frame grid."""
        movie_grid(start, stop, fps)
        for t in range(start, stop, 1000):
            yield self.page(t, min(t + 1000, stop), fps)
