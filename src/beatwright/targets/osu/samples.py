"""Query a flat Beatwright storyboard without opening its artwork or a renderer."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from beatwright.runtime.engine import native_module

if TYPE_CHECKING:
    from pathlib import Path


@dataclass(frozen=True, slots=True)
class SpriteSample:
    """One drawable in source order, with its one-based declaration line."""

    line: int
    name: str
    x: float
    y: float
    w_scale: float
    h_scale: float
    angle: float
    opacity: float
    red: float
    green: float
    blue: float


@dataclass(frozen=True, slots=True)
class FrameSample:
    """Alpha-positive sprites at one millisecond."""

    time_ms: int
    sprites: tuple[SpriteSample, ...]


@dataclass(frozen=True, slots=True)
class SampleReport:
    """Source byte count, hex SHA-256 and frames in query order."""

    source_bytes: int
    sha256: str
    frames: tuple[FrameSample, ...]


def sample_storyboard(path: Path, times: tuple[int, ...]) -> SampleReport:
    """Sample up to 1,024 nondecreasing signed 32-bit millisecond timestamps.

    Positions use storyboard pixels, angles use radians and colour channels
    use the source's 0 to 255 scale. An empty query validates and hashes the input.

    Include both ends of the sprite lifetime. Within one property, the
    latest command to start wins and the later row breaks ties. Hold
    endpoint values across gaps. Unsupported input raises an exception.
    """
    sample = getattr(native_module(), "_sample_storyboard", None)
    if sample is None:
        raise ValueError("Update beatwright-engine to read back sprite samples")
    source_bytes, sha256, frames = sample(path.expanduser(), times)
    return SampleReport(
        source_bytes,
        sha256,
        tuple(
            FrameSample(
                time, tuple(SpriteSample(line, name, *values) for line, name, values in rows)
            )
            for time, rows in frames
        ),
    )
