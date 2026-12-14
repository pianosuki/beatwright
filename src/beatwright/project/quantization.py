"""Fit vocal estimates to the project clock before they become lyric cues."""

from __future__ import annotations

from bisect import bisect_right

from beatwright.model import JsonObject
from beatwright.project.clock import SNAP_DIVISORS, MusicalClock, round_ms


def timing_divisor(project: JsonObject, requested: int | None) -> int:
    """Use the editor's active subdivision or the project's saved grid."""
    divisor = (
        requested if requested is not None else project.get("settings", {}).get("snap_divisor", 2)
    )
    if type(divisor) is not int or divisor not in SNAP_DIVISORS:
        raise ValueError("Choose a supported beat grid")
    return divisor


def _ticks(clock: MusicalClock, at: int, divisor: int) -> dict[int, bool]:
    """Collect nearby rounded ticks and mark whole beats, even across a tempo change."""
    points: dict[int, bool] = {}
    current = max(0, bisect_right(clock.starts, at) - 1)
    # Bound the search by tick count. A long silence or a bad tempo must
    # never allocate a grid as long as the recording.
    for i in range(max(0, current - 1), min(len(clock.starts), current + 2)):
        change = clock.changes[i]
        step = change.pulse_ms / divisor
        origin = change.start_ms
        end = clock.starts[i + 1] if i + 1 < len(clock.starts) else None
        nearest = round_ms((at - origin) / step)
        for n in range(nearest - 2, nearest + 3):
            tick = origin + step * n
            if (i and n < 0) or (end is not None and tick >= end):
                continue
            ms = round_ms(tick)
            points[ms] = points.get(ms, False) or n % divisor == 0
        if end is None or divisor != 2 or not origin <= at < end:
            continue
        # A 3:2 change lets a pickup use the incoming pulse before the
        # barline. Only admit it when it also lands on an outgoing triplet.
        incoming = clock.changes[i + 1].pulse_ms
        pickup = end - incoming
        if (
            pickup >= origin
            and incoming * 3 == change.pulse_ms * 2
            and ((pickup - origin) * 3 / change.pulse_ms).denominator == 1
            and abs(at - pickup) <= change.pulse_ms / 12
        ):
            points[round_ms(pickup)] = False
    return points


def _beat_preference(clock: MusicalClock, words: list[JsonObject], divisor: int) -> float:
    """Allow for late consonants when most attacks follow whole beats."""
    if divisor == 2 and len(words) >= 16:
        strong = 0
        for word in words:
            at = word["onset_ms"]
            change = clock.change_at(at)
            phase = (at - change.start_ms) / change.pulse_ms
            if abs(phase - round_ms(phase)) * 4 < 1:
                strong += 1
        if strong * 5 >= len(words) * 4:
            return 0.12
    return 0.12 / (divisor * divisor)


def _starts(
    clock: MusicalClock, words: list[JsonObject], divisor: int, start: int, end: int | None
) -> list[int]:
    # The nearest tick for two short words can be the same. Find the least
    # displacement for the sequence with a distinct tick for each attack.
    preference = _beat_preference(clock, words, divisor)
    layers: list[dict[int, int]] = []
    costs = {start - 1: 0.0}
    for index, word in enumerate(words):
        at = word["onset_ms"]
        pulse = clock.change_at(at).pulse_ms
        current: dict[int, float] = {}
        parents: dict[int, int] = {}
        for tick, whole in sorted(_ticks(clock, at, divisor).items()):
            if tick < start or (end is not None and tick >= end):
                continue
            if abs(tick - at) > pulse / divisor + 1:
                continue
            prior = min((t for t in costs if t < tick), key=costs.__getitem__, default=None)
            if prior is None:
                continue
            distance = float((tick - at) / pulse)
            # Favor the beat when a consonant falls between two ticks.
            # A tempo change can fall just after an existing subdivision.
            # Reimporting a quantized draft must leave that tick in place.
            penalty = 0.0 if whole or tick == at else preference
            current[tick] = costs[prior] + distance * distance + penalty
            parents[tick] = prior
        if not current:
            raise ValueError(
                f"Word {index + 1} cannot fit on the 1/{divisor} grid. "
                "Choose a finer grid or give the passage more time."
            )
        costs = current
        layers.append(parents)
    last = min(costs, key=costs.__getitem__)
    path = []
    for layer in reversed(layers):
        path.append(last)
        last = layer[last]
    return path[::-1]


def quantize_alignment(
    clock: MusicalClock,
    words: list[JsonObject],
    divisor: int,
    *,
    start_ms: int = 0,
    end_ms: int | None = None,
) -> None:
    """Place a validated, ordered run of predictions on ticks inside its audio bounds."""
    if not words:
        return
    if end_ms is not None:
        # Reserve a legal tick for the last release, even with off-grid
        # audio bounds or a reviewed cue just outside the passage.
        end_ms = max((t for t in _ticks(clock, end_ms, divisor) if t <= end_ms), default=-1)
    starts = _starts(clock, words, divisor, start_ms, end_ms)
    for i, (word, onset) in enumerate(zip(words, starts, strict=True)):
        at = word["release_ms"]
        limit = starts[i + 1] if i + 1 < len(starts) else end_ms
        ticks = _ticks(clock, at, divisor)
        choices = [t for t in ticks if onset < t and (limit is None or t <= limit)]
        if at in choices:
            release = at
        elif limit is not None and at >= limit:
            release = limit
        elif choices:
            # A small gap often comes from the drop in energy before a
            # consonant. Prefer a shared edge, but leave real rests intact.
            step = clock.change_at(at).pulse_ms / divisor
            coarse = clock.snap(at, 2) if divisor in (4, 8, 16) else None
            release = min(
                choices,
                key=lambda t: (abs(t - at) - step * ((t == limit) + (t == coarse)) / 4, -t),
            )
        else:
            raise ValueError("No room for the word ending. Choose a finer grid or more audio.")
        word["onset_ms"] = onset
        word["release_ms"] = release


def require_tick(clock: MusicalClock, word: JsonObject, at: int) -> None:
    """Keep hand corrections to an automatic cue on a supported tick."""
    if (word.get("evidence") or {}).get("method") != "alignment":
        return
    if at < 0 or not any(clock.snap(at, d) == at for d in (16, 12)):
        raise ValueError("Choose a beat grid point for an automatically timed word")


def move_on_grid(clock: MusicalClock, word: JsonObject, delta: int, divisor: int) -> None:
    """Resnap both edges so millisecond rounding cannot accumulate across moves."""
    start = clock.snap(word["onset_ms"] + delta, divisor)
    end = clock.snap(word["release_ms"] + delta, divisor)
    if start < 0 or end <= start:
        raise ValueError("The word won't fit here. Choose a finer grid or move it later.")
    word["onset_ms"], word["release_ms"] = start, end
