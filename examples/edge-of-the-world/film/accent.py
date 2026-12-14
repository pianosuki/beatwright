"""The moving lens, reflected light and six red phrases of Duality."""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass, replace
from math import exp, sqrt
from typing import TYPE_CHECKING

from beatwright.author.paths import PathExposure, PathTint

from .space import ease

if TYPE_CHECKING:
    from fractions import Fraction

    from geomotif.spatial import Camera

# The first inversion is four bars after the 127 ms pickup.
FLIPS = tuple(range(7627, 307628, 7500))
TRIPLETS = (
    (137002, 137353, 137705),
    (152002, 152353, 152705),
    (200752, 201103, 201455),
    (215752, 216103, 216455),
    (230752, 231103, 231455),
    (245752, 246103, 246455),
)
RED = tuple(time for phrase in TRIPLETS for time in phrase)


@dataclass(frozen=True, slots=True)
class Drums:
    """Kick intensity, snare intensity, snare side and the longer lens response."""

    kick: float = 0.0
    snare: float = 0.0
    side: int = 1
    drive: float = 0.0


def drums(t: float) -> Drums:
    """Use the 128 BPM drum line, including beats that have no active object."""
    second = 187627 <= t < 247627
    if not second and not 108877 <= t < 153877:
        return Drums()
    start = 187627 if second else 108877
    n = int((t - start) / 468.75)
    dt = t - (start + 468.75 * n)
    gain = 1 - 0.81 * ease(229877, 245127, t) if second else 1 - ease(148500, 152002, t)
    kick = ease(0, 32, dt) * exp(-max(0.0, dt - 32) / 93) * ease(410, 240, dt)
    drive = 0.024 * gain * (ease(0, 52, dt) * ease(243, 52, dt))
    snare = 0.0
    if n % 2 and (n < 96 if second else n >= 32):
        snare = ease(0, 17, dt) * exp(-max(0.0, dt - 17) / 63) * ease(265, 185, dt)
        if not second:
            snare *= gain
    return Drums(kick * gain, snare, 1 if n % 4 == 1 else -1, drive)


def lens(view: Camera, t: float) -> Camera:
    """Push into the beat without moving the eye off the intended sightline."""
    beat = drums(t)
    if not beat.kick and not beat.snare:
        return view
    return replace(
        view,
        focal=view.focal * (1 + beat.drive + 0.004 * beat.snare),
        roll=view.roll + 0.0043 * beat.side * beat.snare,
    )


def exposure(now: Fraction, *, bt709: bool = False) -> PathExposure:
    """Expose all the layers together, keeping the red pulse on existing highlights."""
    t = float(now)
    if t < 0:
        raise ValueError("Song time must be nonnegative")
    n = bisect_right(FLIPS, t)
    dt = t - FLIPS[n - 1] if n else 10000.0
    wipe = (dt / 352 * 1.1 * 736, 73.6) if dt < 352 else None
    low, high = (227, 24) if n % 2 else (24, 227)
    fade = None
    if t < 2940:
        fade = (16, 1 - ease(0, 2940, t))
    elif t > 309150:
        fade = (235, 1 - ease(311200, 309150, t))
    snare = drums(t).snare
    glow = (0.47 * snare, 2.0, 7.0) if snare >= 0.005 else None
    index = bisect_right(RED, t)
    age = t - RED[index - 1] if index else 10000.0
    tint = None
    if age < 351:
        tint = PathTint(
            (75.34, 107.988, 220.076) if bt709 else (91.0, 98.0, 220.0),
            opacity=ease(351, 140, age),
            gain=1.8,
            ring=(736 * age / 300, 736 / sqrt(22), 0.45),
        )
    return PathExposure(low, high, wipe, 2, fade=fade, cross_glow=glow, tint=tint)
