"""Resolve cue visual windows from fixed milliseconds or musical beats."""

from __future__ import annotations

from fractions import Fraction
from functools import lru_cache

from beatwright.model import JsonObject
from beatwright.project.clock import MusicalClock, TempoChange, rational


def project_clock(project: JsonObject) -> MusicalClock:
    """Reuse the clock for projects with the same tempo and meter anchors."""
    key = tuple(
        (
            rational(item["start_ms"]),
            rational(item["quarter_ms"]),
            int(item.get("numerator", 4)),
            int(item.get("denominator", 4)),
        )
        for item in project["tempo_map"]
    )
    return _cached_clock(key)


@lru_cache(maxsize=32)
def _cached_clock(key: tuple[tuple[Fraction, Fraction, int, int], ...]) -> MusicalClock:
    return MusicalClock([TempoChange(*item) for item in key])


def lead_beats(value: object) -> Fraction:
    """Parse a cue lead in written beats, accepting rational strings up to 1024 beats."""
    if isinstance(value, bool) or not isinstance(value, (str, int, float, Fraction)):
        raise ValueError("Lead beats must be a number or rational string")
    if isinstance(value, str) and (not value.strip() or len(value) > 32):
        raise ValueError("Lead beats need a short numeric value")
    try:
        beats = rational(value)
    except (ValueError, ZeroDivisionError) as error:
        raise ValueError("Lead beats must be a number or rational string") from error
    if not 0 <= beats <= 1024:
        raise ValueError("Lead beats must be in 0..1024")
    return beats


def word_window(word: JsonObject, clock: MusicalClock) -> tuple[int, int]:
    """Return inclusive entry and half-open exit in integer project milliseconds."""
    in_beats = word.get("lead_in_beats")
    out_beats = word.get("lead_out_beats")
    entry = (
        clock.offset_beats(word["onset_ms"], -lead_beats(in_beats))
        if in_beats is not None
        else word["onset_ms"] - word.get("lead_in_ms", 0)
    )
    exit_ms = (
        clock.offset_beats(word["release_ms"], lead_beats(out_beats))
        if out_beats is not None
        else word["release_ms"] + word.get("lead_out_ms", 0)
    )
    return entry, exit_ms
