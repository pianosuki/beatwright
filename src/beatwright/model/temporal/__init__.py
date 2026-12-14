"""Exact time values for the authoring facade and the compiler.

Instants, durations, tempo maps and clip clocks use exact fractions. The authoring facade
re-exports the values scene authors construct.
"""

from beatwright.model.temporal.clips import ClipClock, ClockSample, PlacedClock, Side
from beatwright.model.temporal.clock import (
    Duration,
    Instant,
    MeterEvent,
    TempoEvent,
    TempoMap,
    TimeDomainError,
    Unit,
    at_ms,
    ms,
    pulses,
    quarters,
)
from beatwright.model.temporal.local import ClockDomain, LocalInstant

__all__ = [
    "ClipClock",
    "ClockDomain",
    "ClockSample",
    "Duration",
    "Instant",
    "LocalInstant",
    "MeterEvent",
    "PlacedClock",
    "Side",
    "TempoEvent",
    "TempoMap",
    "TimeDomainError",
    "Unit",
    "at_ms",
    "ms",
    "pulses",
    "quarters",
]
