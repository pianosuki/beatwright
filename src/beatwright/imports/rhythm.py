"""Read UTF-8 v14 osu!standard, osu!taiko, osu!catch and osu!mania rhythm cues.

Standard slider paths are unstacked, corrected one-span polylines for L, B and P curves.
Catmull and mixed curve types are unsupported. Breaks, mods, judgement-only
last ticks, continuous slider sounds, and audio or skin lookup are outside
this adapter. Custom hit sample filenames are retained as text.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from hashlib import sha256
from io import StringIO
from itertools import pairwise
from math import acos, atan2, ceil, cos, dist, isfinite, isnan, sin, tau
from pathlib import Path
from struct import Struct
from typing import Literal, Self

from beatwright.author.rhythm import Attack, Drum, Phrase, Subdivision
from beatwright.imports.capture import Capture, Events, RhythmAdapter
from beatwright.model import JsonObject

type Point = tuple[float, float]
type ObjectKind = Literal["circle", "slider", "spinner"]
type CueKind = Literal["circle", "head", "repeat", "tick", "tail", "spinner_start", "spinner_end"]
type SampleBank = Literal["normal", "soft", "drum"]
type _Row = tuple[int, str]

_BANKS: dict[int, SampleBank] = {1: "normal", 2: "soft", 3: "drum"}
_MAX_FILE_BYTES = 8 * 1024 * 1024
_MAX_ROW_CHARS = 64 * 1024
_MAX_OBJECTS = 50_000
_MAX_TIMING_POINTS = 50_000
_MAX_CONTROLS = 256
_MAX_SPANS = 256
_MAX_PATH_POINTS = 16_384
_MAX_MAP_PATH_POINTS = 500_000
_MAX_MAP_CURVE_WORK = 5_000_000
_MAX_SLIDER_TICKS = 8_192
_MAX_MAP_CUES = 200_000
_MAX_LENGTH = 1_000_000
_MAX_COORDINATE = 131_072
_MAX_INT = 2**31 - 1
_MIN_INT = -(2**31)


@dataclass(frozen=True, slots=True)
class HitSample:
    """Resolved banks, custom index, volume and optional filename.

    A filename replaces the normal sample lookup. The addition bank and
    index still apply to sounds requested alongside it.
    """

    normal: SampleBank
    addition: SampleBank
    index: int
    volume: int
    filename: str = ""


@dataclass(frozen=True, slots=True)
class Cue:
    """A discrete event at a float millisecond time and absolute playfield point.

    ``sound`` is the raw hitsound mask. Zero on a hit edge still plays
    hitnormal. Ticks use slidertick and spinner starts mark a silent boundary.
    """

    object_id: int
    kind: CueKind
    time: float
    point: Point
    sound: int
    sample: HitSample


@dataclass(frozen=True, slots=True)
class HitObject:
    """A file-order object with its cues in time order.

    ``time`` is the authored integer millisecond. ``end`` is in milliseconds.
    The slider's ``points`` run from head to corrected far endpoint regardless
    of repeat parity. ``length`` is the played one-span length in osu! pixels.
    Circles and spinners have one point, zero length and spans, and ``sv=None``.
    ``sound`` is the mask on the object row. Slider edge overrides are on cues.
    """

    id: int
    kind: ObjectKind
    time: int
    points: tuple[Point, ...]
    end: float
    sv: float | None
    length: float
    spans: int
    sound: int
    cues: tuple[Cue, ...]


@dataclass(frozen=True, slots=True)
class Rhythm:
    """Objects in file order and cues ordered by time then object ID."""

    objects: tuple[HitObject, ...]
    cues: tuple[Cue, ...] = field(init=False)
    _heads: tuple[HitObject, ...] = field(init=False, repr=False, compare=False)

    def __post_init__(self: Self) -> None:
        """Index the cues and active heads for time-based reads."""
        cues = sorted(
            (cue for obj in self.objects for cue in obj.cues),
            key=lambda cue: (cue.time, cue.object_id),
        )
        heads = sorted(
            (obj for obj in self.objects if obj.kind != "spinner"),
            key=lambda obj: (obj.time, obj.id),
        )
        object.__setattr__(self, "cues", tuple(cues))
        object.__setattr__(self, "_heads", tuple(heads))

    def active(self: Self, start_ms: float, stop_ms: float) -> tuple[HitObject, ...]:
        """Return circles and slider heads in [start_ms, stop_ms), in time order."""
        first = bisect_left(self._heads, start_ms, key=lambda obj: obj.time)
        stop = bisect_left(self._heads, stop_ms, lo=first, key=lambda obj: obj.time)
        return self._heads[first:stop]


@dataclass(frozen=True, slots=True)
class _Sample:
    normal: int = 0
    addition: int = 0
    index: int = 0
    volume: int = 0
    filename: str = ""


@dataclass(frozen=True, slots=True)
class _Control:
    sv: float
    ticks: bool
    bank: int
    index: int
    volume: int
    scroll: float = 1.0


@dataclass(slots=True)
class _Budget:
    curve_work: int = _MAX_MAP_CURVE_WORK
    points: int = _MAX_MAP_PATH_POINTS
    cues: int = _MAX_MAP_CUES


@contextmanager
def _at(path: Path, line: int) -> Iterator[None]:
    try:
        yield
    except ValueError as error:
        raise ValueError(f"{path}:{line}: {error}") from error


def _sections(path: Path) -> tuple[dict[str, list[_Row]], str]:
    with path.open("rb") as source:
        payload = source.read(_MAX_FILE_BYTES + 1)
    if len(payload) > _MAX_FILE_BYTES:
        raise ValueError(f"{path}: beatmap exceeds {_MAX_FILE_BYTES} bytes")
    try:
        source_text = StringIO(payload.decode("utf-8-sig"), newline=None)
    except UnicodeDecodeError as error:
        raise ValueError(f"{path}: expected a UTF-8 beatmap") from error
    if source_text.readline().strip() != "osu file format v14":
        raise ValueError(f"{path}:1: expected osu file format v14")
    sections: dict[str, list[_Row]] = {}
    rows = None
    limits = {"TimingPoints": _MAX_TIMING_POINTS, "HitObjects": _MAX_OBJECTS}
    name = ""
    for number, raw in enumerate(source_text, start=2):
        line = raw.strip()
        if not line or line.startswith("//"):
            continue
        if line.startswith("[") and line.endswith("]"):
            name = line[1:-1]
            rows = None
            if name in {"General", "Difficulty", "TimingPoints", "HitObjects"}:
                rows = sections.setdefault(name, [])
        elif rows is not None:
            if len(raw) > _MAX_ROW_CHARS or "\x00" in raw:
                raise ValueError(f"{path}:{number}: oversized row or embedded NUL")
            limit = limits.get(name)
            if limit is not None and len(rows) >= limit:
                raise ValueError(f"{path}:{number}: [{name}] exceeds {limit} rows")
            rows.append((number, line))
    if "HitObjects" not in sections:
        raise ValueError(f"{path}: missing [HitObjects] section")
    return sections, sha256(payload).hexdigest()


def _settings(path: Path, rows: list[_Row]) -> dict[str, _Row]:
    settings: dict[str, _Row] = {}
    for number, line in rows:
        key, separator, value = line.partition(":")
        if not separator or not key.strip():
            raise ValueError(f"{path}:{number}: expected a key:value setting")
        settings[key.strip()] = (number, value.strip())
    return settings


def _integer(value: str, name: str, minimum: int = 0, maximum: int = _MAX_INT) -> int:
    token = value.strip()
    digits = token[1:] if token.startswith(("-", "+")) else token
    if not (digits.isascii() and digits.isdecimal() and len(digits) <= 10):
        raise ValueError(f"{name} must be an integer")
    result = int(token)
    if not minimum <= result <= maximum:
        raise ValueError(f"{name} must be in [{minimum}, {maximum}]")
    return result


def _number(value: str, name: str, *, allow_nan: bool = False) -> float:
    if "_" in value or not value.isascii():
        raise ValueError(f"{name} must be an ASCII number")
    try:
        result = float(value)
    except ValueError as error:
        raise ValueError(f"{name} must be a number") from error
    if not isfinite(result) and not (allow_nan and isnan(result)):
        raise ValueError(f"{name} must be finite")
    return result


def _positive_setting(path: Path, settings: dict[str, _Row], name: str, default: str) -> float:
    number, value = settings.get(name, (1, default))
    with _at(path, number):
        result = _number(value, name)
        if result <= 0:
            raise ValueError(f"{name} must be positive")
        return result


class _Timing:
    def __init__(self: Self, path: Path, rows: list[_Row], default: _Control) -> None:
        self.default = default
        beats: dict[float, float] = {}
        controls: dict[float, _Control] = {}
        for number, line in rows:
            with _at(path, number):
                fields = line.split(",", 8)
                if not 2 <= len(fields) <= 8:
                    raise ValueError("expected 2 to 8 timing point fields")
                defaults = ("", "", "4", str(default.bank), "0", str(default.volume), "1", "0")
                fields.extend(defaults[len(fields) :])
                time = _number(fields[0], "timing point time")
                if not _MIN_INT <= time <= _MAX_INT:
                    raise ValueError("timing point time is out of range")
                red = _integer(fields[6], "uninherited flag", maximum=1) == 1
                beat = _number(fields[1], "beat length", allow_nan=not red)
                if red and beat <= 0:
                    raise ValueError("uninherited beat length must be positive")
                _integer(fields[2], "meter", minimum=1)
                bank = _integer(fields[3], "timing sample bank", maximum=3)
                index = _integer(fields[4], "timing sample index")
                volume = _integer(fields[5], "timing sample volume", maximum=100)
                _integer(fields[7], "timing effects")
                sv = min(10.0, max(0.1, -100.0 / beat)) if beat < 0 else 1.0
                # Inherited NaN is the legacy marker for disabled slider ticks.
                scroll = min(10.0, max(0.01, -100.0 / beat)) if beat < 0 else 1.0
                control = _Control(sv, not isnan(beat), bank, index, volume, scroll)
                if red:
                    # At equal offsets the first red supplies tempo and green wins sample/SV.
                    beats.setdefault(time, beat)
                    controls.setdefault(time, control)
                else:
                    controls[time] = control
        self.beats = beats
        self.beat_times = sorted(beats)
        self.controls = controls
        self.times = sorted(controls)

    def motion(self: Self, time: float) -> tuple[float, float, bool]:
        if not self.beat_times:
            raise ValueError("slider requires an uninherited timing point")
        # The first tempo applies before its offset. SV changes only at its authored offset.
        beat_index = max(0, bisect_right(self.beat_times, time) - 1)
        index = bisect_right(self.times, time) - 1
        control = self.controls[self.times[index]] if index >= 0 else self.default
        return self.beats[self.beat_times[beat_index]], control.sv, control.ticks

    def scroll_at(self: Self, time: float) -> float:
        index = bisect_right(self.times, time) - 1
        return self.controls[self.times[index]].scroll if index >= 0 else 1.0

    def sample_at(self: Self, time: float) -> _Control:
        index = max(0, bisect_right(self.times, time + 5.0) - 1)
        return self.controls[self.times[index]] if self.times else self.default


def _sample(value: str) -> _Sample:
    # The legacy reader takes exactly the fifth field as the sample name.
    fields = value.split(":", 5)[:5]
    fields.extend([""] * (5 - len(fields)))
    normal, addition, index, volume, filename = fields
    return _Sample(
        _integer(normal or "0", "normal sample bank", maximum=3),
        _integer(addition or "0", "addition sample bank", maximum=3),
        _integer(index or "0", "sample index"),
        _integer(volume or "0", "sample volume", maximum=100),
        filename,
    )


def _cue(
    object_id: int,
    kind: CueKind,
    time: float,
    point: Point,
    sound: int,
    sample: _Sample,
    timing: _Timing,
) -> Cue:
    return Cue(object_id, kind, time, point, sound, _resolve(sample, timing.sample_at(time)))


def _resolve(sample: _Sample, control: _Control) -> HitSample:
    normal = _BANKS.get(sample.normal or control.bank, "normal")
    return HitSample(
        normal,
        _BANKS.get(sample.addition, normal),
        sample.index or control.index,
        sample.volume or control.volume,
        sample.filename,
    )


def _lerp(a: Point, b: Point, fraction: float) -> Point:
    return a[0] + fraction * (b[0] - a[0]), a[1] + fraction * (b[1] - a[1])


def _halve(points: list[Point]) -> tuple[list[Point], list[Point]]:
    left, right = [], []
    while points:
        left.append(points[0])
        right.append(points[-1])
        points = [_lerp(a, b, 0.5) for a, b in pairwise(points)]
    return left, right[::-1]


def _bezier(controls: list[Point], budget: _Budget) -> list[Point]:
    count = len(controls)
    if count <= 2:
        return controls
    result: list[Point] = []
    pending = [controls]
    # De Casteljau's subdivision is quadratic in the control count.
    work = count * (count - 1) // 2
    while pending:
        budget.curve_work -= work
        if budget.curve_work < 0:
            raise ValueError(
                f"Bézier subdivision exceeds {_MAX_MAP_CURVE_WORK} interpolation steps per map"
            )
        points = pending.pop()
        left, right = _halve(points)
        if any(
            (a[0] - 2 * b[0] + c[0]) ** 2 + (a[1] - 2 * b[1] + c[1]) ** 2 > (2 * 0.25) ** 2
            for a, b, c in zip(points, points[1:], points[2:], strict=False)
        ):
            pending.extend((right, left))
            continue
        if len(result) + count > _MAX_PATH_POINTS:
            raise ValueError(f"slider exceeds {_MAX_PATH_POINTS} flattened path points")
        result.append(points[0])
        polygon = left + right[1:]
        for a, b, c in zip(polygon[1::2], polygon[2::2], polygon[3::2], strict=False):
            result.append(_lerp(_lerp(a, c, 0.5), b, 0.5))
    result.append(controls[-1])
    return result


def _segmented_bezier(controls: list[Point], budget: _Budget) -> list[Point]:
    result: list[Point] = []
    start = 0
    for i in range(1, len(controls) - 1):
        if controls[i] == controls[i - 1]:
            result.extend(_bezier(controls[start:i], budget)[:-1])
            if len(result) >= _MAX_PATH_POINTS:
                raise ValueError(f"slider exceeds {_MAX_PATH_POINTS} flattened path points")
            start = i
    return result + _bezier(controls[start:], budget)


def _arc(controls: list[Point], budget: _Budget) -> list[Point]:
    if len(controls) != 3:
        return _segmented_bezier(controls, budget)
    a, b, c = controls
    bx, by = b[0] - a[0], b[1] - a[1]
    cx, cy = c[0] - a[0], c[1] - a[1]
    cross = bx * cy - by * cx
    if cross == 0:
        return controls
    b_sq, c_sq = bx * bx + by * by, cx * cx + cy * cy
    ox = (b_sq * cy - c_sq * by) / (2 * cross)
    oy = (c_sq * bx - b_sq * cx) / (2 * cross)
    radius = dist((0, 0), (ox, oy))
    start = atan2(-oy, -ox)
    end = atan2(cy - oy, cx - ox)
    direction = 1 if cross > 0 else -1
    sweep = (direction * (end - start)) % tau
    step = 2 * acos(1 - 0.1 / radius) if 2 * radius > 0.1 else tau
    count = max(2, ceil(sweep / step)) if step else 2
    if count >= 1000:
        return _segmented_bezier(controls, budget)
    points = [a]
    for i in range(1, count - 1):
        angle = start + direction * sweep * i / (count - 1)
        points.append((a[0] + ox + radius * cos(angle), a[1] + oy + radius * sin(angle)))
    points.append(c)
    return points


def _position(points: list[Point], distances: list[float], travelled: float) -> Point:
    i = bisect_left(distances, travelled)
    if i == len(points):
        return points[-1]
    if i == 0 or distances[i] == travelled:
        return points[i]
    fraction = (travelled - distances[i - 1]) / (distances[i] - distances[i - 1])
    return _lerp(points[i - 1], points[i], fraction)


def _played_path(
    curve: str, controls: list[Point], length: float, budget: _Budget
) -> tuple[list[Point], list[float]]:
    if curve == "L":
        points = controls
    elif curve == "B":
        points = _segmented_bezier(controls, budget)
    elif curve == "P":
        points = _arc(controls, budget)
    else:
        raise ValueError(f"unsupported slider curve {curve[:32]!r}, expected L, B or P")
    if len(points) > _MAX_PATH_POINTS:
        raise ValueError(f"slider exceeds {_MAX_PATH_POINTS} flattened path points")
    budget.points -= len(points)
    if budget.points < 0:
        raise ValueError(f"beatmap exceeds {_MAX_MAP_PATH_POINTS} flattened path points")
    distances = [0.0]
    for a, b in pairwise(points):
        distances.append(distances[-1] + dist(a, b))
    if length == 0 or length == distances[-1] or len(points) == 1:
        return points, distances
    if length < distances[-1]:
        i = bisect_left(distances, length)
        return [*points[:i], _position(points, distances, length)], [*distances[:i], length]
    # A zero-length terminal segment supplies no direction for extension.
    if distances[-1] > distances[-2]:
        fraction = (length - distances[-2]) / (distances[-1] - distances[-2])
        points[-1] = _lerp(points[-2], points[-1], fraction)
        distances[-1] = length
    return points, distances


def _point(x: str, y: str) -> Point:
    return (
        _integer(x, "x coordinate", -_MAX_COORDINATE, _MAX_COORDINATE),
        _integer(y, "y coordinate", -_MAX_COORDINATE, _MAX_COORDINATE),
    )


def _reserve_cues(budget: _Budget, count: int) -> None:
    budget.cues -= count
    if budget.cues < 0:
        raise ValueError(f"beatmap exceeds {_MAX_MAP_CUES} cues")


def _slider(
    object_id: int,
    time: int,
    head: Point,
    sound: int,
    fields: list[str],
    timing: _Timing,
    multiplier: float,
    tick_rate: float,
    budget: _Budget,
) -> HitObject:
    if len(fields) < 2:
        raise ValueError("slider requires a path and span count")
    # A missing declared length has the same meaning as zero in the legacy format.
    if len(fields) == 2:
        fields.append("0")
    fields.extend([""] * (6 - len(fields)))
    path, span_text, length_text, edge_sounds, edge_sets, sample_text = fields
    curve, *anchors = path.split("|", _MAX_CONTROLS)
    if not 1 <= len(anchors) < _MAX_CONTROLS:
        raise ValueError(f"slider requires 2 to {_MAX_CONTROLS} control points including the head")
    controls = [head]
    for anchor in anchors:
        x, separator, y = anchor.partition(":")
        if not separator:
            raise ValueError("expected x:y slider anchor, mixed curves are unsupported")
        controls.append(_point(x, y))
    spans = _integer(span_text, "slider span count", 1, _MAX_SPANS)
    declared = _number(length_text, "slider length")
    if not 0 <= declared <= _MAX_LENGTH:
        raise ValueError(f"slider length must be in [0, {_MAX_LENGTH}]")
    beat, sv, ticks_enabled = timing.motion(time)
    points, distances = _played_path(curve, controls, declared, budget)
    length = distances[-1]
    velocity = 100 * multiplier * sv / beat
    if not isfinite(velocity) or velocity <= 0:
        raise ValueError("slider velocity must be finite and positive")
    duration = length / velocity
    end = time + spans * duration
    if not time <= end <= _MAX_INT or (length > 0 and time + duration == time):
        raise ValueError("slider duration is out of range")
    sounds = edge_sounds.split("|", spans + 1) if edge_sounds else []
    sets = edge_sets.split("|", spans + 1) if edge_sets else []
    if max(len(sounds), len(sets)) > spans + 1:
        raise ValueError("slider has more edge sounds or sets than edges")
    slider_sample = _sample(sample_text)
    # Legacy slider-level hitSample contributes only the bank fields.
    banks = _Sample(slider_sample.normal, slider_sample.addition)
    _reserve_cues(budget, spans + 1)
    cues = []
    for edge in range(spans + 1):
        kind: CueKind = "head" if edge == 0 else "tail" if edge == spans else "repeat"
        edge_sound = (
            _integer(sounds[edge] or "0", "edge sound mask", maximum=15)
            if edge < len(sounds)
            else sound
        )
        sample = banks
        if edge < len(sets) and sets[edge]:
            if ":" not in sets[edge]:
                raise ValueError("expected normal:addition slider edge sample banks")
            sample = _sample(sets[edge])
        point = points[-1] if edge % 2 else points[0]
        cues.append(
            _cue(object_id, kind, time + edge * duration, point, edge_sound, sample, timing)
        )

    if ticks_enabled:
        tick_distance = velocity * beat / tick_rate
        if not isfinite(tick_distance) or tick_distance <= 0:
            raise ValueError("slider tick distance must be finite and positive")
        tick_length = min(length, 100_000.0)
        # Ticks exclude a 10 ms window at the end of the forward span.
        tick_limit = tick_length - velocity * 10.0
        travelled = tick_distance
        count = 0
        while travelled < tick_limit:
            count += spans
            if count > _MAX_SLIDER_TICKS:
                raise ValueError(f"slider exceeds {_MAX_SLIDER_TICKS} ticks across all spans")
            _reserve_cues(budget, spans)
            progress = travelled / tick_length
            point = _position(points, distances, progress * length)
            for span in range(spans):
                fraction = 1 - progress if span % 2 else progress
                cues.append(
                    _cue(
                        object_id,
                        "tick",
                        time + (span + fraction) * duration,
                        point,
                        0,
                        banks,
                        timing,
                    )
                )
            travelled += tick_distance
    cues.sort(key=lambda cue: cue.time)
    return HitObject(
        object_id, "slider", time, tuple(points), end, sv, length, spans, sound, tuple(cues)
    )


def _hit_object(
    object_id: int, line: str, timing: _Timing, multiplier: float, tick_rate: float, budget: _Budget
) -> HitObject:
    fields = line.split(",", 5)
    if len(fields) < 5:
        raise ValueError("expected x, y, time, type flags and sound mask")
    point = _point(fields[0], fields[1])
    time = _integer(fields[2], "object time", _MIN_INT)
    flags = _integer(fields[3], "object type flags", maximum=255)
    sound = _integer(fields[4], "sound mask", maximum=15)
    base = flags & (1 | 2 | 8 | 128)
    extra = fields[5] if len(fields) > 5 else ""
    if base == 2:
        return _slider(
            object_id,
            time,
            point,
            sound,
            extra.split(",", 5),
            timing,
            multiplier,
            tick_rate,
            budget,
        )
    if base == 1:
        _reserve_cues(budget, 1)
        cue = _cue(object_id, "circle", float(time), point, sound, _sample(extra), timing)
        return HitObject(
            object_id, "circle", time, (point,), float(time), None, 0.0, 0, sound, (cue,)
        )
    if base == 8:
        end_text, _, sample_text = extra.partition(",")
        end = _number(end_text, "spinner end")
        if not time <= end <= _MAX_INT:
            raise ValueError("spinner end must be at or after its start and within the time range")
        _reserve_cues(budget, 2)
        point = (256, 192)
        cues = (
            _cue(object_id, "spinner_start", float(time), point, 0, _Sample(), timing),
            _cue(object_id, "spinner_end", end, point, sound, _sample(sample_text), timing),
        )
        return HitObject(object_id, "spinner", time, (point,), end, None, 0.0, 0, sound, cues)
    raise ValueError(f"unsupported or ambiguous hit object type flags {flags}")


@dataclass(frozen=True, slots=True)
class _Chart:
    path: Path
    digest: str
    mode: int
    difficulty: dict[str, _Row]
    rows: list[_Row]
    timing: _Timing


def _chart(path: Path, modes: tuple[int, ...]) -> _Chart:
    sections, digest = _sections(path)
    general = _settings(path, sections.get("General", []))
    number, text = general.get("Mode", (1, "0"))
    with _at(path, number):
        mode = _integer(text, "Mode")
        if mode not in modes:
            expected = " or ".join(f"{_NATIVE[m].label} (Mode {m})" for m in modes)
            raise ValueError(f"expected {expected}, got Mode {mode}. Select a native difficulty.")
    number, sample_set = general.get("SampleSet", (1, "Normal"))
    with _at(path, number):
        banks = {"none": 1, "normal": 1, "soft": 2, "drum": 3}
        bank = banks.get(sample_set.lower())
        if bank is None:
            raise ValueError("expected None, Normal, Soft or Drum for SampleSet")
    number, volume = general.get("SampleVolume", (1, "100"))
    with _at(path, number):
        default = _Control(1.0, True, bank, 0, _integer(volume, "SampleVolume", maximum=100))
    difficulty = _settings(path, sections.get("Difficulty", []))

    rows = sections.get("TimingPoints", [])
    if mode in (1, 2, 3) and not rows:
        default = _Control(1.0, True, 1, 0, 100)
    return _Chart(
        path, digest, mode, difficulty, sections["HitObjects"], _Timing(path, rows, default)
    )


def _standard(chart: _Chart) -> Rhythm:
    path, difficulty = chart.path, chart.difficulty
    multiplier = _positive_setting(path, difficulty, "SliderMultiplier", "1.4")
    tick_rate = _positive_setting(path, difficulty, "SliderTickRate", "1")
    budget = _Budget()
    objects = []
    for object_id, (number, line) in enumerate(chart.rows):
        with _at(path, number):
            objects.append(
                _hit_object(object_id, line, chart.timing, multiplier, tick_rate, budget)
            )
    return Rhythm(tuple(objects))


def read_rhythm(path: Path) -> Rhythm:
    """Read standard v14 geometry without accessing its audio or sample files.

    Malformed, unsupported and oversized inputs raise ValueError with the
    source path and the line where available. A slider requires an authored
    tempo. SV and beat length are fixed at its head. Cue samples use timing
    controls at the cue time plus 5 ms.

    Limits include 8 MiB per file, 256 control points and spans per slider,
    16,384 flattened points and 8,192 ticks per slider, and cumulative
    budgets for path points, Bézier subdivisions and cues.
    """
    return _standard(_chart(path, (0,)))


@dataclass(frozen=True, slots=True)
class ManiaNote:
    """One authored note with its head sample and scroll multiplier at onset.

    A hold release is silent. The raw mask on the attack is preserved even
    when a skin suppresses the layered normal sound.
    """

    attack: Attack
    sample: HitSample
    scroll_speed: float


@dataclass(frozen=True, slots=True)
class Mania:
    """Native notes in file order, with zero-based columns across both stages."""

    columns: int
    notes: tuple[ManiaNote, ...]


_FLOAT = Struct("f")


def _single(value: float) -> float:
    # Legacy columns, roll and fruit timing include float32 steps.
    return float(_FLOAT.unpack(_FLOAT.pack(value))[0])


def _mania_note(object_id: int, line: str, timing: _Timing, columns: int) -> ManiaNote:
    fields = line.split(",", 5)
    if len(fields) < 5:
        raise ValueError("expected x, y, time, type flags and sound mask")
    x = _number(fields[0], "x coordinate")
    y = _number(fields[1], "y coordinate")
    if max(abs(x), abs(y)) > _MAX_COORDINATE:
        raise ValueError("mania coordinate out of range")
    position = int(min(512, max(0, _single(x))))
    column = min(columns - 1, int(_single(position / _single(512 / columns))))
    start = _number(fields[2], "object time")
    flags = _integer(fields[3], "object type flags", maximum=255)
    sound = _integer(fields[4], "sound mask", maximum=15)
    base = flags & (1 | 2 | 8 | 128)
    extra = fields[5] if len(fields) > 5 else ""
    end = None
    if base == 128:
        text, _, extra = extra.partition(":")
        end = max(start, _number(text, "hold end")) if text else start
    elif base != 1:
        raise ValueError(f"expected a native mania tap or hold, got type flags {flags}")
    attack = Attack(object_id, start, "tap" if end is None else "hold", sound, end, column)
    # The legacy decoder applies the object's sample point at its end, then
    # mania assigns those samples to the head and leaves the tail silent.
    control = timing.sample_at(start if end is None else end)
    return ManiaNote(attack, _resolve(_sample(extra), control), timing.scroll_at(start))


def _mania(chart: _Chart) -> Mania:
    number, text = chart.difficulty.get("CircleSize", (1, "5"))
    with _at(chart.path, number):
        columns = round(_single(min(18, max(1, _number(text, "CircleSize")))))
    if columns > 10:
        columns = 2 * (columns // 2)
    notes = []
    for object_id, (number, line) in enumerate(chart.rows):
        with _at(chart.path, number):
            notes.append(_mania_note(object_id, line, chart.timing, columns))
    return Mania(columns, tuple(notes))


def read_mania(path: Path) -> Mania:
    """Read native v14 taps and holds without converting standard objects."""
    return _mania(_chart(path, (3,)))


@dataclass(frozen=True, slots=True)
class TaikoObject:
    """One authored drum object, with head samples and generated roll ticks."""

    attack: Attack
    sample: HitSample
    scroll_speed: float
    ticks: tuple[Subdivision, ...] = ()


@dataclass(frozen=True, slots=True)
class Taiko:
    """Native drum objects in file order. Swell counts have no musical clock."""

    objects: tuple[TaikoObject, ...]


@dataclass(frozen=True, slots=True)
class _Drums:
    multiplier: float
    rate: float
    hits_per_second: float


def _bounded_setting(chart: _Chart, name: str, default: str, lower: float, upper: float) -> float:
    number, raw = chart.difficulty.get(name, (1, default))
    with _at(chart.path, number):
        return min(upper, max(lower, _number(raw, name)))


def _drum_settings(chart: _Chart) -> _Drums:
    difficulty = _single(_bounded_setting(chart, "OverallDifficulty", "5", 0, 10))
    scale = 5 + (2.5 if difficulty > 5 else 2) * ((difficulty - 5) / 5)
    return _Drums(
        _bounded_setting(chart, "SliderMultiplier", "1.4", 0.4, 3.6),
        _bounded_setting(chart, "SliderTickRate", "1", 0.5, 8),
        scale * _single(1.65),
    )


def _roll(
    object_id: int,
    start: float,
    sound: int,
    fields: list[str],
    timing: _Timing,
    settings: _Drums,
    budget: _Budget,
) -> TaikoObject:
    if len(fields) < 2 or "|" not in fields[0]:
        raise ValueError("drum roll requires a path and span count")
    fields.extend([""] * (6 - len(fields)))
    path, count, distance, _, _, sample_text = fields
    # A native roll uses the declared length, regardless of the curve family.
    if path.partition("|")[0] not in ("L", "B", "P", "C"):
        raise ValueError("unsupported drum roll path type")
    spans = max(1, _integer(count, "roll spans", maximum=_MAX_SPANS))
    length = _number(distance or "0", "roll distance")
    if not 0 <= length <= _MAX_COORDINATE:
        raise ValueError("invalid drum roll distance")
    beat, speed, _ = timing.motion(start)
    beat = min(60000, max(6, beat))
    # Preserve the converter's intermediate rounding. Cancelling 1.4 or
    # moving the integer cast changes some durations by one millisecond.
    factor = _single(1.4)
    adjusted = beat * (min(10000, max(10, _single(100 / speed))) / 100)
    velocity = 100 * (settings.multiplier * factor) / settings.rate * settings.rate
    duration = int(length * factor * spans / velocity * adjusted)
    end = start + duration
    attack = Attack(object_id, start, "roll", sound, end, drum=Drum(strong=bool(sound & 4)))
    spacing = beat / (3 if settings.rate == 3 else 4)
    ticks: list[Subdivision] = []
    time = start
    # The final tick can land after the release. Repeated addition also
    # preserves the legacy decision at an exact half-spacing boundary.
    while time < end + spacing / 2:
        if len(ticks) >= _MAX_SLIDER_TICKS:
            raise ValueError(f"drum roll exceeds {_MAX_SLIDER_TICKS} ticks")
        _reserve_cues(budget, 1)
        ticks.append(Subdivision(object_id, len(ticks), time, "roll_tick"))
        time += spacing
    # Roll samples use the object's own mask and banks, even when the first
    # slider node has overrides. The decoder gives this lookup an extra ms.
    banks = _sample(":".join(sample_text.split(":", 2)[:2]))
    sample = _resolve(banks, timing.sample_at(start + 1))
    return TaikoObject(attack, sample, timing.scroll_at(start), tuple(ticks))


def _drum_object(
    object_id: int,
    line: str,
    timing: _Timing,
    settings: _Drums,
    budget: _Budget,
) -> TaikoObject:
    fields = line.split(",", 5)
    if len(fields) < 5:
        raise ValueError("expected x, y, time, type flags and sound mask")
    if any(abs(_number(v, "taiko coordinate")) > _MAX_COORDINATE for v in fields[:2]):
        raise ValueError("taiko coordinate out of range")
    start = _number(fields[2], "object time")
    if not _MIN_INT <= start <= _MAX_INT:
        raise ValueError("object time is out of range")
    flags = _integer(fields[3], "object type flags", maximum=255)
    sound = _integer(fields[4], "sound mask", maximum=15)
    base = flags & (1 | 2 | 8 | 128)
    extra = fields[5] if len(fields) > 5 else ""
    _reserve_cues(budget, 1)
    if base == 2:
        return _roll(object_id, start, sound, extra.split(",", 5), timing, settings, budget)
    if base == 1:
        drum = Drum("rim" if sound & 10 else "centre", bool(sound & 4))
        attack = Attack(object_id, start, "hit", sound, drum=drum)
        control = timing.sample_at(start)
    elif base == 8:
        text, _, extra = extra.partition(",")
        end = max(start, _number(text, "swell end"))
        if end > _MAX_INT:
            raise ValueError("swell end is out of range")
        count = max(1, int((end - start) / 1000 * settings.hits_per_second))
        attack = Attack(object_id, start, "swell", sound, end, drum=Drum(required_hits=count))
        control = timing.sample_at(end)
    else:
        raise ValueError(f"expected a native taiko hit, roll or swell, got type flags {flags}")
    return TaikoObject(attack, _resolve(_sample(extra), control), timing.scroll_at(start))


def _taiko(chart: _Chart) -> Taiko:
    settings = _drum_settings(chart)
    budget = _Budget()
    objects = []
    for object_id, (number, line) in enumerate(chart.rows):
        with _at(chart.path, number):
            objects.append(_drum_object(object_id, line, chart.timing, settings, budget))
    return Taiko(tuple(objects))


def read_taiko(path: Path) -> Taiko:
    """Read native v14 drum objects without converting an osu!standard map."""
    return _taiko(_chart(path, (1,)))


@dataclass(frozen=True, slots=True)
class CatchChild:
    """One nested fruit, droplet or banana and its sample source.

    Tiny droplets are silent. A droplet uses the parent banks with slidertick
    names. A banana uses the shower's normal sample with the banana lookup.
    """

    cue: Subdivision
    sound: int
    sample: HitSample | None


@dataclass(frozen=True, slots=True)
class CatchObject:
    """A mapped onset and its generated events in playback order.

    A stream can override the head sound independently of its own sound.
    The attack carries the head mask. The parent fields describe the body.
    """

    attack: Attack
    sound: int
    sample: HitSample
    children: tuple[CatchChild, ...] = ()


@dataclass(frozen=True, slots=True)
class Catch:
    """Native fruit, juice streams and banana showers in source order."""

    objects: tuple[CatchObject, ...]


def _shower(attack: Attack, sample: HitSample, budget: _Budget) -> tuple[CatchChild, ...]:
    # The game truncates the endpoints but halves the original duration.
    assert attack.end_ms is not None
    spacing = _single(attack.end_ms - attack.time_ms)
    while spacing > 100:
        spacing /= 2
    if spacing <= 0:
        return ()
    # Banana lookup inherits the normal bank and volume, never the file.
    if sample.filename:
        sample = HitSample("normal", "normal", 0, sample.volume)
    time = _single(int(attack.time_ms))
    end = _single(int(attack.end_ms))
    children: list[CatchChild] = []
    while time <= end:
        _reserve_cues(budget, 1)
        cue = Subdivision(attack.source_id, len(children), time, "banana")
        children.append(CatchChild(cue, 0, sample))
        following = _single(time + spacing)
        if following <= time:
            raise ValueError("banana spacing is too small for this song time")
        time = following
    return tuple(children)


def _stream_events(
    start: float, length: float, spans: int, velocity: float, tick_distance: float
) -> Iterator[tuple[float, str]]:
    # Reversal mirrors the tick positions, including a short last interval.
    duration = spans * length / velocity / spans
    extent = min(length, 100_000)
    ticks: list[float] = []
    distance = tick_distance
    while distance < extent - velocity * 10:
        if (len(ticks) + 1) * spans > _MAX_SLIDER_TICKS:
            raise ValueError(f"stream exceeds {_MAX_SLIDER_TICKS} droplets")
        ticks.append(distance / extent)
        distance += tick_distance
    yield start, "head_fruit"
    for span in range(spans):
        offset = start + span * duration
        if span % 2:
            for fraction in reversed(ticks):
                yield offset + (1 - fraction) * duration, "droplet"
        else:
            for fraction in ticks:
                yield offset + fraction * duration, "droplet"
        if span + 1 < spans:
            yield offset + duration, "repeat_fruit"

    # This invisible point participates in tiny droplet spacing only.
    last = start + (spans - 1) * duration
    yield max(start + spans * duration / 2, last + duration - 36), "legacy"
    yield start + spans * duration, "tail_fruit"


def _stream_length(path: str, declared: str, head: Point) -> float:
    curve, *nodes = path.split("|", _MAX_CONTROLS)
    if curve not in ("L", "B", "P", "C") or not 1 <= len(nodes) < _MAX_CONTROLS:
        raise ValueError("expected a juice stream path and control points")
    points = [head]
    for node in nodes:
        x, separator, y = node.partition(":")
        if not separator:
            raise ValueError("expected x:y juice stream anchor")
        points.append(_point(x, y))
    length = _number(declared or "0", "stream distance")
    if not 0 <= length <= _MAX_COORDINATE:
        raise ValueError("invalid stream distance")
    # A repeated endpoint prevents extension. Linear paths have an exact
    # fallback using the game's single-precision segment lengths.
    if 0 < length <= dist(head, points[-1]):
        return length
    if length == 0 or points[-1] == points[-2]:
        if curve != "L":
            raise ValueError("a curved stream needs a length and distinct final anchors")
        measured = sum(
            _single(_single(_single((x - a) ** 2) + _single((y - b) ** 2)) ** 0.5)
            for (x, y), (a, b) in pairwise(points)
        )
        length = min(length, measured) if length else measured
    if length <= 0:
        raise ValueError("expected a nonzero juice stream length")
    return length


def _stream(
    object_id: int,
    start: float,
    head: Point,
    sound: int,
    fields: list[str],
    timing: _Timing,
    multiplier: float,
    rate: float,
    budget: _Budget,
) -> CatchObject:
    if len(fields) < 2:
        raise ValueError("juice stream requires a path and span count")
    fields.extend([""] * (6 - len(fields)))
    path, count, distance, edge_sounds, edge_sets, sample_text = fields
    spans = max(1, _integer(count, "stream spans", maximum=_MAX_SPANS))
    length = _stream_length(path, distance, head)
    beat, speed, _ = timing.motion(start)
    beat = min(60000, max(6, beat))
    adjusted = beat * (min(1000, max(10, _single(100 / speed))) / 100)
    velocity = 100 * multiplier / adjusted
    duration = spans * length / velocity
    if not start < start + duration <= _MAX_INT:
        raise ValueError("stream duration out of range")
    sounds = edge_sounds.split("|", spans + 1) if edge_sounds else []
    sets = edge_sets.split("|", spans + 1) if edge_sets else []
    if max(len(sounds), len(sets)) > spans + 1:
        raise ValueError("stream has more edge sounds or sets than nodes")
    banks = _sample(":".join(sample_text.split(":", 2)[:2]))
    body = _resolve(banks, timing.sample_at(start + 1))
    children: list[CatchChild] = []

    def add(time: float, kind: str, mask: int, sample: HitSample | None) -> None:
        _reserve_cues(budget, 1)
        cue = Subdivision(object_id, len(children), time, kind)
        children.append(CatchChild(cue, mask, sample))

    edge = 0
    previous = start
    for time, kind in _stream_events(start, length, spans, velocity, velocity * beat / rate):
        # Truncate both times before subtracting, then add the fractional
        # interval to the unrounded start. Subtracting first shifts real ticks.
        gap = int(time) - int(previous)
        spacing = float(gap)
        while spacing > 100:
            spacing /= 2
        offset = spacing
        while offset < gap:
            add(previous + offset, "tiny_droplet", 0, None)
            offset += spacing
        previous = time
        if kind == "legacy":
            continue
        if kind == "droplet":
            add(time, kind, sound, body)
            continue
        mask = sound
        if edge < len(sounds):
            mask = _integer(sounds[edge] or "0", "fruit sound", maximum=15)
        override = _sample(sets[edge]) if edge < len(sets) and sets[edge] else banks
        node = timing.sample_at(start + edge * duration / spans)
        add(time, kind, mask, _resolve(override, node))
        edge += 1
    attack = Attack(object_id, start, "stream", children[0].sound, start + duration, sv=speed)
    return CatchObject(attack, sound, body, tuple(children))


def _catch_object(
    object_id: int,
    line: str,
    timing: _Timing,
    multiplier: float,
    rate: float,
    budget: _Budget,
) -> CatchObject:
    fields = line.split(",", 5)
    if len(fields) < 5:
        raise ValueError("expected x, y, time, type flags and sound mask")
    head = _point(fields[0], fields[1])
    start = _number(fields[2], "object time")
    if not _MIN_INT <= start <= _MAX_INT:
        raise ValueError("object time is out of range")
    flags = _integer(fields[3], "object type flags", maximum=255)
    sound = _integer(fields[4], "sound mask", maximum=15)
    base = flags & (1 | 2 | 8 | 128)
    extra = fields[5] if len(fields) > 5 else ""
    _reserve_cues(budget, 1)
    if base == 2:
        return _stream(
            object_id, start, head, sound, extra.split(",", 5), timing, multiplier, rate, budget
        )
    if base == 1:
        attack = Attack(object_id, start, "fruit", sound)
        return CatchObject(attack, sound, _resolve(_sample(extra), timing.sample_at(start)))
    if base == 8:
        text, _, extra = extra.partition(",")
        end = max(start, _number(text, "shower end"))
        sample = _resolve(_sample(extra), timing.sample_at(end))
        attack = Attack(object_id, start, "shower", sound, end)
        return CatchObject(attack, sound, sample, _shower(attack, sample, budget))
    raise ValueError(f"expected a fruit, juice stream or banana shower, got type flags {flags}")


def _catch(chart: _Chart) -> Catch:
    multiplier = _bounded_setting(chart, "SliderMultiplier", "1.4", 0.4, 3.6)
    rate = _bounded_setting(chart, "SliderTickRate", "1", 0.5, 8)
    budget = _Budget()
    objects = []
    for object_id, (number, line) in enumerate(chart.rows):
        with _at(chart.path, number):
            objects.append(_catch_object(object_id, line, chart.timing, multiplier, rate, budget))
    return Catch(tuple(objects))


def read_catch(path: Path) -> Catch:
    """Read native v14 catch timing and samples without projecting playfield positions."""
    return _catch(_chart(path, (2,)))


def _standard_events(chart: _Chart) -> Events:
    heads = (
        Attack(
            obj.id,
            obj.time,
            obj.kind,
            obj.cues[0].sound,
            obj.end if obj.kind == "slider" else None,
            sv=obj.sv,
        )
        for obj in _standard(chart).objects
        if obj.kind != "spinner"
    )
    return Events(heads)


def _catch_events(chart: _Chart) -> Events:
    objects = _catch(chart).objects
    return Events(
        (obj.attack for obj in objects), (child.cue for obj in objects for child in obj.children)
    )


def _taiko_events(chart: _Chart) -> Events:
    objects = _taiko(chart).objects
    return Events((obj.attack for obj in objects), (tick for obj in objects for tick in obj.ticks))


def _mania_events(chart: _Chart) -> Events:
    mania = _mania(chart)
    return Events((note.attack for note in mania.notes), columns=mania.columns)


@dataclass(frozen=True, slots=True)
class _Native:
    label: str
    reader: RhythmAdapter[_Chart]
    starter: str
    material: str
    requires_attack: bool = False


_NATIVE = {
    0: _Native(
        "osu!standard",
        RhythmAdapter("osu", "1", "osu-v14", _standard_events, ("circle", "slider"), ("slider",)),
        "orbit",
        "circles or slider heads",
        True,
    ),
    1: _Native(
        "osu!taiko",
        RhythmAdapter(
            "taiko",
            "1",
            "osu-v14",
            _taiko_events,
            ("hit", "roll", "swell"),
            ("roll", "swell"),
            ("roll_tick",),
        ),
        "orbit-taiko",
        "hits, rolls or swells",
    ),
    2: _Native(
        "osu!catch",
        RhythmAdapter(
            "catch",
            "1",
            "osu-v14",
            _catch_events,
            ("fruit", "stream", "shower"),
            ("stream", "shower"),
            ("head_fruit", "repeat_fruit", "tail_fruit", "droplet", "tiny_droplet", "banana"),
        ),
        "orbit-catch",
        "fruit, streams or showers",
    ),
    3: _Native(
        "osu!mania",
        RhythmAdapter(
            "mania", "1", "osu-v14", _mania_events, ("tap", "hold"), ("hold",), columns=True
        ),
        "orbit",
        "taps or holds",
    ),
}


def native_rulesets() -> list[JsonObject]:
    """Describe native v14 readers without opening a map or importing plug-ins."""
    return [
        {
            **entry.reader.describe(),
            "mode": mode,
            "name": entry.label,
            "map_rhythm": {"starter": "map-rhythm", "requires_attack": False},
            "conversion": False,
            "mods": False,
        }
        for mode, entry in _NATIVE.items()
    ]


def _orbit_starter(phrase: Phrase) -> str:
    """Select the Orbit starter for the ruleset if the phrase has the required cues."""
    for entry in _NATIVE.values():
        if entry.reader.ruleset == phrase.ruleset:
            if phrase.attacks or (
                not entry.requires_attack and (phrase.sustains or phrase.subdivisions)
            ):
                return entry.starter
            raise ValueError(f"No {entry.material} in [{phrase.start_ms}, {phrase.end_ms}) ms")
    raise ValueError(f"No Orbit scene for {phrase.ruleset}")


def read_capture(path: Path, start_ms: int, end_ms: int, *, ruleset: str | None = None) -> Capture:
    """Read native cues in a half-open song window and hash the difficulty bytes."""
    chart = _chart(path, tuple(_NATIVE))
    return _NATIVE[chart.mode].reader.select(
        chart, start_ms, end_ms, source_sha256=chart.digest, requested_ruleset=ruleset
    )


def read_phrase(path: Path, start_ms: int, end_ms: int, *, ruleset: str | None = None) -> Phrase:
    """Read a half-open rhythm phrase without opening media files.

    Onsets and generated cues use [start_ms, end_ms). Spans from earlier
    onsets carry in if they reach start_ms. If supplied, ruleset must match
    the difficulty's native mode.
    """
    return read_capture(path, start_ms, end_ms, ruleset=ruleset).phrase
