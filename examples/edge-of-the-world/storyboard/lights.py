"""Write the colour and background commands."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from math import exp, hypot
from struct import Struct, calcsize
from sys import byteorder
from typing import TYPE_CHECKING

from film.accent import FLIPS as _FLIPS
from film.accent import RED as _RED_NOTES

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

_WIPE_MS = 352
_RED_MS = 351
_PAPER_END = 311200

# Only time and position contribute to colour. Each source record is <i7f.
_TIME = Struct("<i28x")
_POSITION = Struct("<4xff20x")
_STRIDE = _TIME.size
_NATIVE_TIME = byteorder == "little" and calcsize("@i") == 4
_GREYS = tuple(b"%d,%d,%d" % (value, value, value) for value in range(256))
_FIELD = b'Sprite,Background,Centre,"sb/field.png",320,240\r\n'
_IRIS = b'Sprite,Background,Centre,"sb/iris.png",320,240\r\n'


def _command(code: bytes, start: int, end: int, first: bytes, last: bytes) -> bytes:
    if code == b"C" and start == end and first == last:
        return b" C,0,%d,,%s\r\n" % (start, first)
    if code == b"F" and first == last:
        return b" F,0,%d,%d,%s\r\n" % (start, end, first)
    return b" %s,0,%d,%d,%s,%s\r\n" % (code, start, end, first, last)


def _field(start: int, end: int, grey: int, first: bytes = b"1", last: bytes = b"1") -> bytes:
    ink = _GREYS[grey]
    return (
        _FIELD
        + _command(b"C", start, start, ink, ink)
        + _command(b"V", start, start, b"108,61", b"108,61")
        + _command(b"F", start, end, first, last)
    )


def prefix() -> bytes:
    """Return the events header and paper/iris fields."""
    body = bytearray(b"[Events]\r\n//Storyboard Layer 0 (Background)\r\n")
    body += _field(0, _FLIPS[0] + _WIPE_MS, 9)
    for i, time in enumerate(_FLIPS):
        stop = time + _WIPE_MS
        end = _FLIPS[i + 1] + _WIPE_MS if i + 1 < len(_FLIPS) else _PAPER_END
        grey = 9 if i % 2 else 246
        ink = _GREYS[grey]
        body += _IRIS
        body += _command(b"C", time, time, ink, ink)
        body += _command(b"V", time, stop, b"0.001,0.001", b"4.36,4.36")
        body += _field(stop, end, grey)
    return bytes(body)


def suffix() -> bytes:
    """Return the opening and closing fade fields and the remaining layer headers."""
    return (
        _field(0, 2940, 0, b"1", b"0")
        + _field(309150, _PAPER_END, 255, b"0", b"1")
        + _field(_PAPER_END, 313190, 255)
        + b"//Storyboard Layer 1 (Fail)\r\n"
        b"//Storyboard Layer 2 (Pass)\r\n"
        b"//Storyboard Layer 3 (Foreground)\r\n"
        b"//Storyboard Layer 4 (Overlay)\r\n"
        b"//Storyboard Sound Samples\r\n"
    )


def _track_times(samples: bytes) -> Sequence[int]:
    if not samples or len(samples) % _STRIDE:
        raise ValueError("Expected one or more complete 32-byte legacy samples")
    # Read only timestamps and keep positions in the original buffer.
    times: Sequence[int]
    if _NATIVE_TIME:
        times = memoryview(samples).cast("i")[:: _STRIDE // 4]
    else:
        times = tuple(time for (time,) in _TIME.iter_unpack(samples))
    remaining = iter(times)
    previous = next(remaining)
    for time in remaining:
        if time <= previous:
            raise ValueError("Legacy sample times must be strictly increasing")
        previous = time
    return times


def _radius(samples: bytes, times: Sequence[int], time: int) -> float:
    """Read the first position at or after time, falling back to the final sample."""
    index = min(bisect_left(times, time), len(times) - 1)
    x, y = _POSITION.unpack_from(samples, index * _STRIDE)
    return hypot(x - 640.0, y - 360.0)


def _ease(start: int, end: int, time: int) -> float:
    u = min(1.0, max(0.0, (time - start) / (end - start)))
    return u * u * (3.0 - 2.0 * u)


def _channel(grey: int, target: int, weight: float) -> int:
    mixed = grey + (target - grey) * weight
    whole = int(mixed)
    # All channels are nonnegative. Half values round upward.
    return whole + (mixed - whole >= 0.5)


def _red_segments(
    time: int,
    start: int,
    end: int,
    samples: bytes,
    times: Sequence[int],
    *,
    value: int,
    dark: bool,
    scar: bool,
) -> Iterator[tuple[int, int, bytes, bytes]]:
    grey = 255 - value if dark else value
    target = 239 if value == 246 else 211
    gain = min(1.0, max(0.0, (value - 9) * 1.8 / 237.0)) if value < 246 else 1.0

    def colour(at: int) -> bytes:
        age = at - time
        weight = _ease(0, 15, age) * _ease(_RED_MS, 140, age) * gain
        if scar:
            delta = _radius(samples, times, at) / 736.0 - age / 300.0
            weight *= 0.64 + 0.36 * exp(-22.0 * (delta * delta))
        return b"%d,%d,%d" % (
            _channel(grey, target, weight),
            _channel(grey, 16, weight),
            _channel(grey, 22, weight),
        )

    at, finish = max(time, start), min(time + _RED_MS, end)
    if at >= finish:
        return
    first = colour(at)
    boundaries = (15, 140, 225, _RED_MS) if scar else (15, 140, _RED_MS)
    for boundary in boundaries:
        stop = min(time + boundary, finish)
        if stop > at:
            last = colour(stop)
            # A hold spanning part of the track inherits the previous colour.
            if first != last or (at == start and stop == end):
                yield at, stop, first, last
            at, first = stop, last


def colours(scene: int, feature: int, texture: str, samples: bytes) -> bytes:
    """Return the track's CRLF-terminated C commands.

    Samples are consecutive little-endian `<i7f` records, with time in
    milliseconds and positions in the film's 1280 by 720 frame.

    Raises:
        ValueError: The sample buffer is empty, misaligned, or out of time order.
    """
    times = _track_times(samples)
    start, end = times[0], times[-1]
    trench = scene == 15 and texture == "sbar"
    value = 9 if trench else 246
    if scene == 5 and 100000 <= feature < 900000 and texture in ("east", "west"):
        side = feature % 100 // 20
        value = (44, 62, 44, 62, 72)[side]
    light, inverse = _GREYS[value], _GREYS[255 - value]

    first_flip = bisect_left(_FLIPS, start - _WIPE_MS)
    last_flip = bisect_right(_FLIPS, end)
    dark = (scene == 13 and 93100 <= feature < 93300) ^ bool(first_flip % 2)
    changes: list[tuple[int, bool]] = []
    for time in _FLIPS[first_flip:last_flip]:
        on = time + 180
        for _ in range(3):
            on = time + int(min(337.0, _radius(samples, times, on) * 0.434 + 10.0))
        if on <= start:
            dark = not dark
        elif on < end:
            changes.append((on, False))

    if not trench:
        first_note = bisect_right(_RED_NOTES, start - _RED_MS)
        last_note = bisect_left(_RED_NOTES, end)
        changes.extend((time, True) for time in _RED_NOTES[first_note:last_note])

    if not changes:
        ink = inverse if dark else light
        return _command(b"C", start, start, ink, ink)

    scar = scene == 15 or (scene == 13 and 28000 <= feature < 100000)
    body = bytearray()
    last_end = start
    # Tuple order places an inversion before a red note at the same time.
    for time, red in sorted(changes):
        if red:
            for a, b, first, last in _red_segments(
                time, start, end, samples, times, value=value, dark=dark, scar=scar
            ):
                body += _command(b"C", a, b, first, last)
                last_end = b
        else:
            a, b = max(last_end, time - 12), min(end, time + 12)
            if b >= a:
                first, last = (inverse, light) if dark else (light, inverse)
                body += _command(b"C", a, b, first, last)
                last_end = b
            dark = not dark
    return bytes(body)
