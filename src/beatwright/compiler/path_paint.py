"""Send one private stroke packet to the installed Rust evaluator."""

from __future__ import annotations

from concurrent.futures import CancelledError
from typing import NamedTuple, Protocol, Self, cast

from beatwright.runtime.engine import native_module
from beatwright.runtime.path_paint import PathCancellation as PathCancellation
from beatwright.runtime.path_paint import paint_paths as paint_paths
from beatwright.runtime.path_paint import paint_sample as paint_sample

type Point3 = tuple[float, float, float]
type View = tuple[Point3, Point3, Point3, Point3, float, float, bool]
type Geometry = tuple[tuple[tuple[Point3, ...], bool], ...]
type Weights = float | tuple[float | None, ...]
type Style = tuple[float, Weights] | tuple[float, Weights, float]
type Projection = tuple[tuple[float, float], float, float, tuple[float, float] | None]
type Edge = tuple[int, int, tuple[float, float, float, float], tuple[float, float, float, float]]


class Camera3(Protocol):
    """A resolved camera basis in world space, as supplied by a Geomotif Camera."""

    @property
    def eye(self: Self) -> Point3:
        """Camera location in world units."""
        ...

    @property
    def right(self: Self) -> Point3:
        """Unit direction of increasing image x after roll."""
        ...

    @property
    def vertical(self: Self) -> Point3:
        """Unit direction of increasing image y after roll."""
        ...

    @property
    def forward(self: Self) -> Point3:
        """Unit direction of increasing depth."""
        ...

    @property
    def focal(self: Self) -> float:
        """Focal distance, or constant image scale in orthographic mode."""
        ...

    @property
    def near(self: Self) -> float:
        """Inclusive near plane in camera depth units."""
        ...

    @property
    def orthographic(self: Self) -> bool:
        """Whether projected size stays constant with depth."""
        ...


def camera_view(camera: Camera3) -> View:
    """Read a resolved basis for both film and sprite projection."""
    try:
        return (
            camera.eye,
            camera.right,
            camera.vertical,
            camera.forward,
            camera.focal,
            camera.near,
            camera.orthographic,
        )
    except AttributeError as error:
        raise TypeError(
            f"Camera is missing {error.name!r}. Batch projection requires a camera with "
            "public right, vertical and forward axes. For older cameras pass camera.edges "
            "to wireframe instead."
        ) from error


def batch_edges(
    view: View, geometry: Geometry, cancel: PathCancellation | None
) -> tuple[Edge, ...]:
    """Materialize indexed edge records for consumers that need individual endpoints."""
    engine = native_module()
    if not hasattr(engine, "_project_edges"):
        raise ValueError("Update beatwright-engine for batch projection")
    try:
        result = engine._project_edges(view, geometry, None if cancel is None else cancel._token)
    except engine.CancelledError as error:
        raise CancelledError("Projection cancelled") from error
    return tuple(cast(list[Edge], result))


class WireRows(NamedTuple):
    """Parallel rows of edge identities, image poses and probe rectangles."""

    keys: bytes
    poses: bytes
    probes: bytes


class WireProjector:
    """Keep projected camera samples packed until the sampler chooses a view."""

    def __init__(self: Self) -> None:
        self._engine = native_module()
        if not hasattr(self._engine, "_project_wire"):
            raise ValueError("Update beatwright-engine for wireframe projection")

    def project(
        self: Self,
        view: View,
        geometry: Geometry,
        settings: tuple[tuple[float, float], float, int, float],
        cancel: PathCancellation | None,
    ) -> WireRows:
        """Return one view in stable path, edge and piece order."""
        engine = self._engine
        try:
            result = engine._project_wire(
                view, geometry, settings, None if cancel is None else cancel._token
            )
        except engine.CancelledError as error:
            raise CancelledError("Projection cancelled") from error
        return WireRows(*result)


class StrokeProjector:
    """Resolve one verified engine for the lifetime of a frame."""

    def __init__(self: Self) -> None:
        self._engine = native_module()
        if not hasattr(self._engine, "_project_strokes"):
            raise ValueError("Update beatwright-engine for batch projection")

    def batch(
        self: Self,
        view: View,
        geometry: Geometry,
        styles: tuple[Style, ...],
        settings: Projection,
        limits: tuple[int, int],
        cancel: PathCancellation | None,
    ) -> list[tuple[int, int, bytes]]:
        """Return path index, vertex count and packed vertices per visible run."""
        engine = self._engine
        try:
            result = engine._project_strokes(
                view, geometry, styles, settings, limits, None if cancel is None else cancel._token
            )
        except engine.CancelledError as error:
            raise CancelledError("Projection cancelled") from error
        return cast(list[tuple[int, int, bytes]], result)


def pack_segments(records: bytes, cancel: PathCancellation | None) -> bytes:
    """Validate a complete little-endian segment array before recording any of it."""
    engine = native_module()
    if not hasattr(engine, "_world_segments"):
        raise ValueError("Update beatwright-engine for packed world segments")
    try:
        result = engine._world_segments(records, None if cancel is None else cancel._token)
    except engine.CancelledError as error:
        raise CancelledError("Segment capture cancelled") from error
    return cast(bytes, result)
