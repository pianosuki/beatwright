"""The Empress map clock uses 270 BPM ticks and exact mapper anchors.

One tick is a quarter note of 500/9 ms. The map's 244421 red point only
accommodates slider ticks, so the clock keeps its phase until the 245310
reset. Literal bookmarks, sample events and red points outrank the ideal grid
by up to 1 ms, which is why they are stored as exact overrides.
"""

from __future__ import annotations

import csv
import io
import math
from fractions import Fraction
from typing import TypedDict


class AnchorEvidence(TypedDict):
    """The literal map instants that override the ideal grid."""

    bookmarks_ms: list[int]
    storyboard_samples_ms: list[int]
    uninherited_ms: list[int]


class Cue(TypedDict):
    """One reviewed display word with its exact clock anchors."""

    cue_id: str
    line_id: str
    word: str
    start_tick: int
    end_tick: int
    start_ms: int
    end_ms: int


class Section(TypedDict):
    """One canonical structural section of the song."""

    section_id: str
    start_ms: int
    end_ms: int
    label: str


TICK_MS = Fraction(500, 9)
OFFSET_MS = Fraction(-23)
RESET_TICK = 4416
RESET_MS = Fraction(245310)


def anchors(evidence: AnchorEvidence) -> dict[int, int]:
    """Collect the exact map instants that override the ideal grid."""
    result: dict[int, int] = {}
    for time in (
        evidence["bookmarks_ms"] + evidence["storyboard_samples_ms"] + evidence["uninherited_ms"]
    ):
        result[tick_at(time)] = time
    return result


def tick_at(milliseconds: float | int) -> int:
    """Nearest tick for a map instant."""
    value = Fraction(str(milliseconds))
    if value >= RESET_MS:
        return round((value - RESET_MS) * 9 / 500 + RESET_TICK)
    return round((value - OFFSET_MS) * 9 / 500)


def tick_ms(tick: int, overrides: dict[int, int] | None = None) -> int:
    """Exact map milliseconds for a tick, honouring literal anchors."""
    if overrides is not None and tick in overrides:
        return overrides[tick]
    exact = (
        RESET_MS + (tick - RESET_TICK) * TICK_MS
        if tick >= RESET_TICK
        else OFFSET_MS + tick * TICK_MS
    )
    return math.floor(exact)


def cues(csv_text: str) -> list[Cue]:
    """Parse the reviewed display-word table in onset order."""
    rows = csv.DictReader(io.StringIO(csv_text))
    result: list[Cue] = []
    for fields in rows:
        result.append(
            Cue(
                cue_id=fields["cue_id"],
                line_id=fields["line_id"],
                word=fields["word"],
                start_tick=int(fields["start_tick"]),
                end_tick=int(fields["end_tick"]),
                start_ms=int(fields["start_ms"]),
                end_ms=int(fields["end_ms"]),
            )
        )
    return result


def sections(csv_text: str) -> list[Section]:
    """Parse the canonical 27-section structural table."""
    rows = csv.DictReader(io.StringIO(csv_text))
    result: list[Section] = []
    for fields in rows:
        result.append(
            Section(
                section_id=fields["section_id"],
                start_ms=int(fields["start_ms"]),
                end_ms=int(fields["end_ms"]),
                label=fields["label"],
            )
        )
    return result
