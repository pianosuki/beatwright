"""The bridge charges and the five replies over the folding city."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from beatwright.imports.phrases import SpokeFigure, spoke_figure

if TYPE_CHECKING:
    from beatwright.imports.rhythm import Rhythm


@dataclass(frozen=True, slots=True)
class FirstPeak:
    """Active attacks and relative figures, independent of playfield placement."""

    charges: tuple[int, ...]
    star: SpokeFigure
    triangle: SpokeFigure
    walk: SpokeFigure
    replies: tuple[int, ...]


def read_first(rhythm: Rhythm) -> FirstPeak:
    """Read the melody separately from the extra pickup before some triangles."""
    charges = tuple(n.time for n in rhythm.active(107939, 127500))
    if len(charges) != 80:
        raise ValueError("Expected 80 active heads in the bridge charge window")

    def shape(start: int, end: int, sides: int) -> SpokeFigure:
        notes = rhythm.active(start, end)
        if len(notes) != sides:
            raise ValueError(f"Expected {sides} heads at {start} ms")
        figure = spoke_figure(notes, sides=sides)
        return replace(figure, reach=tuple(round(v, 4) for v in figure.reach))

    replies: list[int] = []
    for start in range(120127, 150128, 7500):
        lead = rhythm.active(start, start + 1600)
        answer = rhythm.active(start + 1875, start + 2920)
        if len(lead) != 5 or len(answer) != 3 or lead[0].time != start:
            raise ValueError(f"Expected a five-note phrase and a three-note answer at {start} ms")
        replies.extend(note.time for note in (*lead, *answer))
    return FirstPeak(
        charges,
        shape(112627, 114502, 5),
        shape(114502, 115556, 3),
        shape(142627, 144502, 5),
        tuple(replies),
    )


# The four pickups precede the first charge.
# fmt: off
_HITS = (
    107939, 108173, 108408, 108642, 108877, 109345, 109462, 109580, 109697, 109814,
    110166, 110517, 110869, 111103, 111220, 111455, 111572, 111923, 112158, 112392,
    112627, 112978, 113330, 113681, 114033, 114502, 114853, 115205, 115556, 115673,
    115908, 116025, 116142, 116259, 116377, 116845, 116962, 117080, 117197, 117314,
    117666, 118017, 118369, 118603, 118720, 118955, 119072, 119423, 119658, 119892,
    120127, 120478, 120830, 121181, 121533, 122002, 122353, 122705, 123056, 123173,
    123408, 123525, 123642, 123759, 123877, 124345, 124462, 124580, 124697, 124814,
    125166, 125517, 125869, 126103, 126220, 126455, 126572, 126923, 127158, 127392,
)
# fmt: on


# fmt: off
FIRST = FirstPeak(
    _HITS,
    SpokeFigure((112627,112978,113330,113681,114033),5,2,(1.0,0.9901,0.9965,0.997,0.9968)),
    SpokeFigure((114502,114853,115205),3,1,(0.9994,1.0,1.0)),
    SpokeFigure((142627,142978,143330,143681,144033),5,1,(0.9989,0.9952,0.9952,0.9989,1.0)),
    (
        120127, 120478, 120830, 121181, 121533, 122002, 122353, 122705,
        127627, 127978, 128330, 128681, 129033, 129502, 129853, 130205,
        135127, 135478, 135830, 136181, 136533, 137002, 137353, 137705,
        142627, 142978, 143330, 143681, 144033, 144502, 144853, 145205,
        150127, 150478, 150830, 151181, 151533, 152002, 152353, 152705,
    ),
)
# fmt: on
