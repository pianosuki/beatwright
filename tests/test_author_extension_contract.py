"""Check the author extension's byte handoff through the public capture API."""

from collections.abc import Callable
from dataclasses import dataclass
from fractions import Fraction
from typing import cast

import pytest

from beatwright.author import Canvas, at_ms
from beatwright.author.paths import PathClip, PathFrame, PathLimits, WorldBatch, capture_paths

type Point = tuple[float, float, float]


@dataclass(frozen=True)
class Lens:
    eye: Point = (0, 0, 0)
    right: Point = (1, 0, 0)
    vertical: Point = (0, 1, 0)
    forward: Point = (0, 0, 1)
    focal: float = 20
    near: float = 1
    orthographic: bool = False


# Use fixed bytes to check the wire format independently of Beatwright's packer.
LINE = bytes.fromhex(
    "00000000000018c0 0000000000000000 0000000000002440 "
    "0000000000001840 0000000000000000 0000000000002440 "
    "0000000000000040 000000000000e83f"
)
DEFAULT_LIMITS = PathLimits()


def record(draw: Callable[[WorldBatch], None], limits: PathLimits = DEFAULT_LIMITS) -> PathClip:
    def frame(t: Fraction, sample: PathFrame) -> None:
        sample.world("architecture", Lens(), draw)

    return capture_paths(
        frame, canvas=Canvas(32, 20), during=(at_ms(0), at_ms(1)), fps=60, limits=limits
    )


def test_extension_record_keeps_paint_order_and_rejected_calls_leave_budget() -> None:
    def before_line(batch: WorldBatch) -> None:
        batch.point((0, 3, 10), 1, opacity=0.5)
        batch.bloom(0.5)

    def plain(batch: WorldBatch) -> None:
        before_line(batch)
        batch.line((-6, 0, 10), (6, 0, 10), 2, opacity=0.75)

    def extension(batch: WorldBatch) -> None:
        before_line(batch)
        for buffer in (bytearray(LINE), memoryview(LINE)):
            with pytest.raises(TypeError):
                batch.segments(cast(bytes, buffer))
        with pytest.raises(ValueError, match="byte limit"):
            batch.segments(LINE * 2)
        batch.segments(LINE)

    expected = record(plain)
    actual = record(extension, PathLimits(max_bytes=expected.nbytes))
    assert actual.inspect(0).ids == ("architecture",)
    assert actual.inspect(0).vertices == 3
    assert actual.render(0, width=32) == expected.render(0, width=32)
