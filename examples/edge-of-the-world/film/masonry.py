"""Use the optional Rust painter for sanctuary lines."""

from __future__ import annotations

import importlib
from functools import cache
from typing import TYPE_CHECKING, Protocol, Self, cast

from beatwright.author.paths import WorldBatch

from . import basin, sanctuary
from .space import add, scale

if TYPE_CHECKING:
    from geomotif.spatial import CameraPose, Point3

    from .sanctuary import MasonryLight, Segment

type _Windows = tuple[tuple[Point3, ...], ...]
type _Floor = tuple[tuple[int, float], ...]
type _Source = tuple[
    Point3, Point3, Point3, Point3, float, float, float, int, float, float, bool, float
]


class _Extension(Protocol):
    def records(
        self: Self,
        eye: Point3,
        forward: Point3,
        windows: _Windows,
        reflected: tuple[Point3, _Windows] | None,
        floor: _Floor | None,
        light: MasonryLight,
        phase: float,
        /,
    ) -> bytes: ...


class _Factory(Protocol):
    def __call__(
        self: Self,
        stone: tuple[_Source, ...],
        pendant: tuple[_Source, ...],
        water: float,
        radius: float,
        width_scale: float,
        /,
    ) -> _Extension: ...


def _source(segments: tuple[Segment, ...]) -> tuple[_Source, ...]:
    return tuple(
        (
            e.a,
            e.b,
            e.normal,
            mid,
            e.width,
            e.light,
            e.reflection,
            e.window_bay,
            grazing,
            pool,
            rim,
            sanctuary._wake_light(mid),
        )
        for e, mid, grazing, pool, rim in segments
    )


class RustMasonry:
    """Reuse prepared geometry and send one byte block to each world batch."""

    def __init__(self: Self, extension: _Extension, stone: tuple[Segment, ...]) -> None:
        self._extension = extension
        self._floor = tuple(
            (i, part)
            for i, part in enumerate(stone)
            if not part.rim
            and (
                part.mid[1] < 0.31
                if part.edge.window_bay < 0
                else min(part.edge.a[1], part.edge.b[1]) < 0.31
            )
        )

    def records(
        self: Self, view: CameraPose, t: float, join: basin.Join | None, light: MasonryLight
    ) -> bytes:
        """Paint packed little-endian <8d lines using the authored view and gains."""
        eye = view.eye
        windows = sanctuary._windows(eye)
        reflected = None
        if light.stone.power >= 0.004 or light.pendant.power >= 0.004:
            reflected_eye = basin.mirror(eye)
            reflected = (reflected_eye, sanctuary._windows(reflected_eye))

        floor: _Floor | None = None
        if join is not None and join.carrying():
            gains: list[tuple[int, float]] = []
            for i, part in self._floor:
                mid = part.mid
                e = part.edge
                if e.window_bay >= 0:
                    ends = sanctuary._through(windows[e.window_bay], eye, e.a, e.b)
                    if ends is None:
                        continue
                    mid = scale(add(*ends), 0.5)
                    if mid[1] >= 0.31:
                        continue
                gains.append((i, 1.05 * join.tile(mid)))
            floor = tuple(gains)

        return self._extension.records(
            eye, view.forward, windows, reflected, floor, light, t * 0.001
        )

    def __call__(
        self: Self,
        batch: WorldBatch,
        view: CameraPose,
        t: float,
        join: basin.Join | None,
        light: MasonryLight,
    ) -> None:
        """Append the full masonry block through the public WorldBatch API."""
        batch.segments(self.records(view, t, join, light))


@cache
def rust_masonry() -> RustMasonry:
    """Load the optional wheel and prepare both sets of geometry once."""
    try:
        extension = importlib.import_module("wake_rails")
    except ModuleNotFoundError as exc:
        if exc.name != "wake_rails":
            raise
        raise RuntimeError("Build the example's river wheel or run without --rust") from exc
    factory = getattr(extension, "Masonry", None)
    if getattr(extension, "MASONRY_VERSION", None) != 1 or not callable(factory):
        raise RuntimeError("Expected wake_rails masonry interface version 1")
    if not callable(getattr(WorldBatch, "segments", None)):
        raise RuntimeError("The masonry extension requires Beatwright WorldBatch.segments")
    stone = sanctuary._structure(False)
    native = cast(_Factory, factory)(
        _source(stone),
        _source(sanctuary._structure(True)),
        basin.WATER,
        basin.NAVE_RADIUS,
        basin.STONE_WIDTH_SCALE,
    )
    return RustMasonry(native, stone)
