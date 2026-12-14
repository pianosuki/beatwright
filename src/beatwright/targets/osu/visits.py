"""Fit motion for one continuously visible sprite at a time.

A visit starts at its first millisecond and ends with its last. Callers own
feature identity, draw order, texture choice, colour and visibility cuts.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from math import isfinite
from struct import Struct
from typing import TYPE_CHECKING, NamedTuple, Protocol, Self

from beatwright.runtime.engine import native_module

if TYPE_CHECKING:
    from collections.abc import Iterable
    from types import ModuleType

_POSE = Struct("<i7f")
_WINDOW = Struct("<iid")
_MAX_POSES = 32768


class Pose(NamedTuple):
    """A projected center, full dimensions, clockwise radians and opacity.

    Unwrap angles before fitting. A positive taper widens the left endpoint.
    """

    time_ms: int
    x: float
    y: float
    width: float
    height: float
    angle: float = 0.0
    opacity: float = 1.0
    taper: float = 0.0


class VisitSummary(NamedTuple):
    """Width and opacity are arithmetic means. Taper uses width times opacity as weight."""

    start_ms: int
    end_ms: int
    mean_width: float
    mean_opacity: float
    peak_opacity: float
    peak_coverage: float
    taper: float


class Residual(NamedTuple):
    """Largest absolute deviation at the supplied samples after decimal formatting."""

    x: float
    y: float
    width: float
    height: float
    radians: float
    opacity: float


class Counts(NamedTuple):
    """Number of emitted linear commands for each channel."""

    move: int
    scale: int
    rotate: int
    fade: int


@dataclass(frozen=True, slots=True)
class FittedVisit:
    """CRLF-terminated command rows, measured sample deviations and exact counts."""

    commands: bytes
    counts: Counts
    error: Residual

    def require(self: Self, maximum: Residual) -> Self:
        """Reject this candidate if any measured channel exceeded the delivery limit."""
        for name, actual, limit in zip(Residual._fields, self.error, maximum, strict=True):
            if type(limit) not in (int, float) or not 0 <= limit < float("inf"):
                raise ValueError(f"Expected a finite nonnegative maximum for {name}")
            if not isfinite(actual) or actual > limit:
                raise ValueError(f"Sprite {name} deviation {actual:g} exceeds {limit:g}")
        return self


@dataclass(frozen=True, slots=True, kw_only=True)
class Tolerance:
    """Set error limits and search options for fitting sprite motion.

    Use pixels for the center and the tip of the rotating sprite. Width
    and height pairs multiply this budget and the dimension itself.
    For a tighter interval supply (start_ms, exclusive_end_ms, pixels).
    Coverage caps pixel error by a factor divided by the square root of
    visible area, down to a floor. Its pair is (floor, factor).

    With movable keys, guard_rounding checks that rounding each candidate
    to float32 preserves the search limits. Check the formatted commands
    against the delivery limits with FittedVisit.require.
    """

    pixels: float = 0.5
    opacity: float = 0.03
    width: tuple[float, float] = (1.0, 0.0)
    height: tuple[float, float] = (1.0, 0.0)
    windows: tuple[tuple[int, int, float], ...] = ()
    coverage: tuple[float, float] | None = None
    ellipse: bool = False
    tighten: bool = True
    tighten_fade: bool = True
    movable: bool = False
    guard_rounding: bool = True
    smooth: bool = False
    smooth_height: bool = True


@dataclass(frozen=True, slots=True, kw_only=True)
class SpriteFormat:
    """Convert a centered canvas and padded texture to osu! position and scale.

    Compact reduces decimal places according to the search tolerance.
    Trim tries successively shorter decimal representations. Shorten drops
    redundant final values on constant fade and rotation commands.
    """

    texture: tuple[int, int]
    canvas: tuple[int, int] = (1280, 720)
    padding: tuple[float, float] = (1.0, 1.0)
    compact: bool = False
    trim: bool = False
    shorten: bool = False

    def __post_init__(self: Self) -> None:
        for size in (self.texture, self.canvas):
            if (
                type(size) is not tuple
                or len(size) != 2
                or any(type(v) is not int or not 1 <= v <= 65536 for v in size)
            ):
                raise ValueError("Use two integer dimensions between 1 and 65536")


def _engine() -> ModuleType:
    module = native_module()
    if not hasattr(module, "_summarize_visit") or not hasattr(module, "_fit_visit"):
        raise ValueError("Update beatwright-engine to fit sprite visits")
    return module


@dataclass(frozen=True, slots=True)
class Visit:
    """Hold up to 32,768 samples in strictly increasing song time.

    Construct from immutable bytes with one little-endian signed int32
    followed by seven float32 fields per row, in Pose order. A visit with
    just one sample can be inspected and needs a second sample for fitting.
    """

    data: bytes = field(repr=False)
    summary: VisitSummary = field(init=False)

    def __post_init__(self: Self) -> None:
        if type(self.data) is not bytes:
            raise TypeError("A sprite visit requires immutable bytes")
        object.__setattr__(self, "summary", VisitSummary(*_engine()._summarize_visit(self.data)))

    @classmethod
    def from_poses(cls: type[Self], poses: Iterable[Pose]) -> Self:
        """Convert Python samples to the same bounded format used by native producers."""
        data = bytearray()
        for pose in poses:
            if len(data) >= _POSE.size * _MAX_POSES:
                raise ValueError("Use at most 32768 poses in one sprite visit")
            if not isinstance(pose, Pose):
                raise TypeError("Expected Pose values")
            if type(pose.time_ms) is not int or not 0 <= pose.time_ms < 2**31:
                raise ValueError("Pose time must be a nonnegative signed int32")
            if not all(type(v) in (float, int) and -1e30 <= v <= 1e30 for v in pose[1:]):
                raise ValueError("Expected finite pose values in float32 range")
            data.extend(_POSE.pack(*pose))
        return cls(bytes(data))

    def fit(self: Self, output: SpriteFormat, *, tolerance: Tolerance = Tolerance()) -> FittedVisit:
        """Return a candidate with four independent channels and sampled errors.

        The search tolerance applies before serialization. Check the final
        deviations with FittedVisit.require when enforcing a delivery budget.
        """
        if not isinstance(output, SpriteFormat) or not isinstance(tolerance, Tolerance):
            raise TypeError("Expected SpriteFormat and Tolerance")
        if type(tolerance.windows) is not tuple or len(tolerance.windows) > 64:
            raise ValueError("Use a tuple of at most 64 tolerance windows")
        bounds = bytearray()
        for start, end, pixels in tolerance.windows:
            if type(start) is not int or type(end) is not int or not 0 <= start < end < 2**31:
                raise ValueError(
                    "Expected a nonempty tolerance window in signed int32 milliseconds"
                )
            bounds.extend(_WINDOW.pack(start, end, pixels))
        commands, counts, errors = _engine()._fit_visit(self.data, tolerance, output, bytes(bounds))
        return FittedVisit(commands, Counts(*counts), Residual(*errors))


class Feature(NamedTuple):
    """One feature in a frame, before rotation is unwrapped across samples."""

    key: int
    texture: int
    period: float
    x: float
    y: float
    width: float
    height: float
    angle: float = 0.0
    opacity: float = 1.0
    taper: float = 0.0


class Completed(NamedTuple):
    """One completed visit. Sort by order to recover the original paint order."""

    order: int
    key: int
    texture: int
    visit: Visit


_FRAME_ROW = Struct("<II8d")


class _Assembler(Protocol):
    @property
    def peak_samples(self: Self) -> int: ...
    def accept(self: Self, time: int, rows: bytes) -> list[tuple[int, int, int, bytes]]: ...
    def finish(self: Self) -> list[tuple[int, int, int, bytes]]: ...


def _completed(rows: list[tuple[int, int, int, bytes]]) -> tuple[Completed, ...]:
    return tuple(Completed(order, key, texture, Visit(data)) for order, key, texture, data in rows)


class Collector:
    """Group recurring sprite features into visits, retaining samples for active visits.

    Every call consumes a later frame. A change of texture or symmetry period
    begins a new visit. Long gaps, jumps, large turns and angles beyond the
    supported unwrapped range can also split it. Use a period of pi for an
    ellipse and tau for a directional texture.
    """

    def __init__(
        self: Self,
        *,
        gap_ms: int = 50,
        jump: float = 450,
        turn: float = 1.45,
        turn_size: float = 50,
        max_live_samples: int = 2_097_152,
    ) -> None:
        if type(gap_ms) is not int or type(max_live_samples) is not int:
            raise TypeError("Gap and sample budget must be integers")
        if not 1 <= gap_ms <= 127 or not 1 <= max_live_samples <= 8_388_608:
            raise ValueError("Use a gap of 1 to 127 ms and a budget of 1 to 8388608 samples")
        module = _engine()
        if not hasattr(module, "_VisitCollector"):
            raise ValueError("Update beatwright-engine to collect sprite visits")
        self._collector: _Assembler = module._VisitCollector(
            gap_ms, jump, turn, turn_size, max_live_samples
        )

    def frame(self: Self, time_ms: int, features: Iterable[Feature]) -> tuple[Completed, ...]:
        """Submit visible features at one instant, in draw order."""
        data = bytearray()
        for row in features:
            if len(data) >= _FRAME_ROW.size * 32_768:
                raise ValueError("A sprite frame accepts at most 32768 features")
            if not isinstance(row, Feature):
                raise TypeError("Expected Feature values")
            if any(type(v) is not int or not 0 <= v < 2**32 for v in row[:2]):
                raise ValueError("Feature and texture ids must fit in unsigned 32-bit integers")
            if not all(type(v) in (float, int) and -1e30 <= v <= 1e30 for v in row[2:]):
                raise ValueError("Expected finite feature values")
            data.extend(_FRAME_ROW.pack(*row))
        return self.packed(time_ms, bytes(data))

    def packed(self: Self, time_ms: int, rows: bytes) -> tuple[Completed, ...]:
        """Submit little-endian rows of two uint32s and eight float64s in Feature order.

        Give the same feature at most once per time. A rejected native sample
        discards the incomplete stream. Start a fresh collector before retrying.
        """
        if type(time_ms) is not int or not 0 <= time_ms < 2**31:
            raise ValueError("Frame time must be a nonnegative signed int32")
        if type(rows) is not bytes:
            raise TypeError("Use immutable bytes for packed features")
        return _completed(self._collector.accept(time_ms, rows))

    def finish(self: Self) -> tuple[Completed, ...]:
        """Return the remaining visits and close the collector to further input."""
        return _completed(self._collector.finish())

    @property
    def peak_samples(self: Self) -> int:
        """Largest number of samples retained by the active visits."""
        return self._collector.peak_samples
