"""Bounded exact visibility states for ordered source members."""

from dataclasses import dataclass
from fractions import Fraction
from itertools import pairwise
from typing import Self


@dataclass(frozen=True, slots=True, order=True)
class SourceMember:
    """Index a drawable by its source scene and row."""

    scene_index: int
    row_index: int


@dataclass(frozen=True, slots=True)
class VisibilityInterval:
    """A half-open span with a fixed ordered set of active drawables."""

    start: Fraction
    end: Fraction
    active: tuple[SourceMember, ...]


@dataclass(frozen=True, slots=True)
class VisibilitySweep:
    """Exact event boundaries, active intervals, and the work used to build them."""

    events: tuple[Fraction, ...]
    intervals: tuple[VisibilityInterval, ...]
    work: int

    def report(self: Self) -> dict[str, int]:
        """Count event intervals and distinct active states for admission."""
        return {
            "event_count": len(self.events),
            "interval_count": len(self.intervals),
            "nonempty_interval_count": sum(bool(i.active) for i in self.intervals),
            "membership_work": self.work,
            "unique_state_count": len({i.active for i in self.intervals if i.active}),
        }

    def validate_integer_boundaries(self: Self) -> None:
        """Refuse a visible transition which cannot be emitted exactly."""
        empty: tuple[SourceMember, ...] = ()
        for index, event in enumerate(self.events):
            left = self.intervals[index - 1].active if index else empty
            right = self.intervals[index].active if index < len(self.intervals) else empty
            if left != right and event.denominator != 1:
                raise ValueError(
                    f"visibility target boundary {event} is not an integer "
                    f"(left={left}, right={right}). No rounding is permitted"
                )


def _limit(resource: str, required: int, limit: int, phase: str) -> None:
    if required > limit:
        raise ValueError(f"visibility {resource} required {required}, limit {limit}, phase {phase}")


def sweep_visibility(
    windows: tuple[tuple[int, int, Fraction, Fraction], ...],
    *,
    max_rows: int = 256,
    max_events: int = 512,
    max_intervals: int = 511,
    max_work: int = 131072,
) -> VisibilitySweep:
    """Sweep half-open windows in source order, applying simultaneous changes together.

    Membership tuples are interned so recurring ordered states share their key.
    Limits are checked before allocating interval membership tuples.
    """
    _limit("rows", len(windows), min(max_rows, 256), "input")
    changes: dict[Fraction, tuple[list[SourceMember], list[SourceMember]]] = {}
    members: set[SourceMember] = set()
    for scene, row, start, end in windows:
        if type(scene) is not int or type(row) is not int or scene < 0 or row < 0:
            raise ValueError("visibility source indices must be nonnegative integers")
        if type(start) is not Fraction or type(end) is not Fraction:
            raise ValueError("visibility endpoints must be exact Fraction values")
        if end <= start:
            raise ValueError("visibility window end must be greater than start")
        member = SourceMember(scene, row)
        if member in members:
            raise ValueError(f"duplicate visibility source member {member}")
        members.add(member)
        changes.setdefault(start, ([], []))[0].append(member)
        changes.setdefault(end, ([], []))[1].append(member)
    events = tuple(sorted(changes))
    _limit("events", len(events), min(max_events, 512), "sweep")
    _limit("intervals", max(0, len(events) - 1), min(max_intervals, 511), "sweep")

    # First count the exact repeated membership construction work without storing it.
    count = 0
    work = 0
    for event in events[:-1]:
        entries, exits = changes[event]
        count += len(entries) - len(exits)
        work += count
        _limit("membership work", work, min(max_work, 131072), "sweep")

    active: set[SourceMember] = set()
    interned: dict[tuple[SourceMember, ...], tuple[SourceMember, ...]] = {}
    intervals = []
    for start, end in pairwise(events):
        entries, exits = changes[start]
        active.difference_update(exits)
        active.update(entries)
        key = tuple(sorted(active))
        key = interned.setdefault(key, key)
        intervals.append(VisibilityInterval(start, end, key))
    return VisibilitySweep(events, tuple(intervals), work)
