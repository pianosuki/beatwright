"""The split kick and snare waves in the city's unrolled street plan."""

from __future__ import annotations

from dataclasses import dataclass
from math import exp, floor, fmod
from typing import Self

from .space import ease

START = 123877
END = 151900
_PERIOD = 468.75


def _ring(age: float, tail: float) -> float:
    return ease(0, 19, age) * exp(-max(age - 19, 0) / tail) * ease(420, 285, age)


@dataclass(frozen=True, slots=True)
class Voice:
    """Excitation at one chart address, with the bevel's travel fraction."""

    foot: float = 0.0
    rail: float = 0.0
    cap: float = 0.0
    travel: float = 0.0
    plinth: float = 0.0


_SILENCE = Voice()


@dataclass(frozen=True, slots=True)
class DrumPhase:
    """Share the tempo and master fade across all addresses in one frame."""

    master: float
    time: float
    backbeat: float
    bank: int

    @classmethod
    def at(cls: type[Self], t: float) -> Self:
        """Find the kick and alternating backbeat at song time t in milliseconds."""
        if not START <= t < END:
            return cls(0.0, 0.0, -1.0, 1)
        beat = (t - START) / _PERIOD
        bar = floor(beat * 0.5)
        return cls(
            ease(END, 148245, t),
            (beat - floor(beat)) * _PERIOD,
            t - START - (2 * bar + 1) * _PERIOD,
            1 if bar % 2 else -1,
        )

    def foot(self: Self, x: float, z: float, style: float) -> float:
        """Send a short kick wave along the podiums and street joints."""
        if self.master == 0:
            return 0.0
        distance = fmod(2230 + z - 211, 90)
        age = self.time - (0.75 * distance + 0.31 * abs(x))
        return _ring(age, 97) * (0.6 + 0.4 * style) * self.master

    def voice(self: Self, x: float, z: float, style: float) -> Voice:
        """On alternating snares, light the nearest bank before lighting the far side."""
        if self.master == 0:
            return _SILENCE
        foot = self.foot(x, z, style)
        if self.backbeat < 0:
            return Voice(foot)
        side = self.bank * x
        lag = fmod(z * 0.59 + side * 0.27 + 130, 94)
        part = 1.0 if side >= 0 else 0.63
        hit = self.backbeat - lag * (1.53 if side < 0 else 0.59)
        return Voice(
            foot,
            _ring(hit, 154) * self.master * part,
            _ring(hit - 43, 127) * self.master * part,
            ease(-16, 175, hit),
            0.42 * _ring(hit - 24, 87) * self.master * part,
        )


def excitation(x: float, z: float, t: float, style: float) -> Voice:
    """Evaluate the five lighting channels at an unrolled chart address."""
    return DrumPhase.at(t).voice(x, z, style)
