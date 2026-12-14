"""Capture projected paths at exact song times for the experimental native renderer."""

from __future__ import annotations

import hashlib
import math
from bisect import bisect_right
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from fractions import Fraction
from functools import lru_cache
from struct import Struct
from typing import Literal, Self

from beatwright.author.spatial import (
    Camera3,
    ScreenEdge,
    ScreenPoint,
    _checked_edges,
    _geometry,
)
from beatwright.author.world import WaterPlane as WaterPlane
from beatwright.author.world import WorldBatch as WorldBatch
from beatwright.compiler.path_pages import PathBatch
from beatwright.compiler.path_pages import PathTimeline as PathTimeline
from beatwright.compiler.path_paint import PathCancellation as PathCancellation
from beatwright.compiler.path_paint import Point3, StrokeProjector, Style, camera_view, paint_sample
from beatwright.model.authoring import Canvas
from beatwright.model.ir.curves import identifier
from beatwright.model.path_exposure import Panorama as Panorama
from beatwright.model.path_exposure import PathExposure as PathExposure
from beatwright.model.path_exposure import PathTint as PathTint
from beatwright.model.path_exposure import _alpha
from beatwright.model.temporal import Instant, at_ms

type Vertex = tuple[float, float, float]
type DrawPaths = Callable[[Fraction, PathFrame], None]
_COUNT = Struct("<I")
_HEADER = Struct("<BH")
_POINT = Struct("<3d")
_STAMP = Struct("<4Id")
_FACE = Struct("<Id")
_XY = Struct("<2d")
_EDGE = Struct("<4d")
_PANORAMA = Struct("<19d")
_MAX_FRAME_BYTES = 4 << 20
_MAX_RUNS = 16_384


def _limit(value: int, maximum: int, name: str) -> int:
    if type(value) is not int or not 1 <= value <= maximum:
        raise ValueError(f"{name} must be an integer from 1 to {maximum}")
    return value


@dataclass(frozen=True, slots=True)
class PathLimits:
    """Limit samples and bytes per clip, and vertices and paint work per frame."""

    max_frames: int = 16_384
    max_bytes: int = 256 << 20
    max_vertices: int = 65_536
    max_work: int = 64_000_000

    def __post_init__(self: Self) -> None:
        _limit(self.max_frames, 65_536, "max_frames")
        _limit(self.max_bytes, 1 << 30, "max_bytes")
        _limit(self.max_vertices, 131_072, "max_vertices")
        _limit(self.max_work, 536_870_912, "max_work")


def _gain(value: float) -> None:
    if type(value) not in (int, float) or not 0 <= value <= 1.6:
        raise ValueError("Light gain must be between zero and 1.6")


def _point(point: Vertex) -> None:
    x, y, width = point
    if (
        type(x) not in (float, int)
        or type(y) not in (float, int)
        or type(width) not in (float, int)
        or not -1e7 <= x <= 1e7
        or not -1e7 <= y <= 1e7
        or not 0 <= width <= 16_384
    ):
        raise ValueError("Path coordinates must be within ±1e7 and size in [0, 16384]")


def _unit_axis(vector: Point3) -> Point3:
    x, y, z = vector
    length = math.hypot(x, y, z)
    if not math.isfinite(length) or length < 1e-12:
        raise ValueError("Panorama needs a finite nonzero north axis")
    return (x / length, y / length, z / length)


@dataclass(frozen=True, slots=True)
class _Sample:
    data: bytes
    vertices: int
    digest: bytes


@dataclass(frozen=True, slots=True)
class PathSample:
    """The held sample and its ordered source IDs, including repeated visible runs."""

    time: Fraction
    ids: tuple[str, ...]
    vertices: int
    nbytes: int
    sha256: str


def _encoded_name(name: str) -> bytes:
    if type(name) is not str or len(name) > 256:
        raise ValueError("Path ID must be 1 to 256 UTF-8 bytes")
    return _valid_name(name)


@lru_cache(maxsize=32_768)
def _valid_name(name: str) -> bytes:
    # Repeated light and path IDs are common across frames. Bound both
    # the number and length of retained names before they enter the cache.
    encoded = identifier(name).encode()
    if len(encoded) > 256:
        raise ValueError("Path ID exceeds 256 UTF-8 bytes")
    return encoded


@dataclass(frozen=True, slots=True)
class WorldStroke:
    """One named world polyline with full width and constant or per-edge opacity."""

    name: str
    points: tuple[Point3, ...]
    width: float
    closed: bool = False
    opacity: float | tuple[float | None, ...] = 1.0
    gain: float = 1.0

    def __post_init__(self: Self) -> None:
        _encoded_name(self.name)
        _gain(self.gain)
        if type(self.width) not in (float, int) or not math.isfinite(self.width) or self.width <= 0:
            raise ValueError("World width must be positive and finite")
        if not isinstance(self.opacity, tuple):
            _alpha(self.opacity)


@dataclass(frozen=True, slots=True)
class PathMask:
    """One closed, even-odd outline in canvas coordinates for a window pass."""

    points: tuple[tuple[float, float], ...]
    inverted: bool = False

    def __post_init__(self: Self) -> None:
        if type(self.inverted) is not bool:
            raise TypeError("Mask inversion requires a boolean")
        if not isinstance(self.points, tuple) or not 3 <= len(self.points) <= 65_536:
            raise ValueError("A mask needs a tuple of 3 to 65536 corners")
        for pair in self.points:
            if not isinstance(pair, tuple) or len(pair) != 2:
                raise ValueError("A mask corner needs a pair of coordinates")
            _point((pair[0], pair[1], 0))


class PathFrame:
    """Record ordered strokes, disks and glows in logical canvas coordinates."""

    def __init__(
        self: Self,
        canvas: Canvas,
        now: Fraction,
        limits: PathLimits,
        remaining: int,
        cancel: PathCancellation | None,
        panorama: Panorama | None = None,
    ) -> None:
        self._limits = limits
        self._window_child = False
        self._projector: StrokeProjector | None = None
        self._panorama = panorama
        self.canvas = canvas
        self.time = now
        self._data = bytearray(b"BWP1\0\0\0\0")
        self._vertices = 0
        self._runs = 0
        self._max_vertices = limits.max_vertices
        self._max_bytes = min(remaining, _MAX_FRAME_BYTES)
        self._cancel = cancel
        if self._max_bytes < len(self._data):
            raise ValueError("Path clip byte limit exceeded")

    def _header(self: Self, name: str, kind: int) -> bytearray:
        if self._cancel is not None:
            self._cancel.check()
        if self._runs >= _MAX_RUNS:
            raise ValueError("Path frame exceeds 16384 runs")
        encoded = _encoded_name(name)
        return bytearray(_HEADER.pack(kind, len(encoded)) + encoded)

    def _append(self: Self, block: bytearray, count: int) -> None:
        # Recheck the run limit because a callback or vertex iterator can add
        # runs after the header is built.
        if self._runs >= _MAX_RUNS:
            raise ValueError("Path frame exceeds 16384 runs")
        if len(self._data) + len(block) > self._max_bytes:
            raise ValueError("Path frame or clip byte limit exceeded")
        if self._vertices + count > self._max_vertices:
            raise ValueError("Path frame vertex limit exceeded")
        self._data.extend(block)
        self._vertices += count
        self._runs += 1

    @staticmethod
    def _stroke_kind(response: Literal["linear", "bright"]) -> int:
        if response == "linear":
            return 3
        if response == "bright":
            return 0
        raise ValueError("Stroke response must be linear or bright")

    def stroke(
        self: Self,
        name: str,
        points: Iterable[Vertex],
        *,
        opacity: float | Iterable[float] = 1.0,
        gain: float = 1.0,
        response: Literal["linear", "bright"] = "linear",
    ) -> None:
        """Draw one connected run with (x, y, full width) per point and opacity per edge.

        Use the bright response to lift thin lines and translucent edges.
        Repeat a name on a separate call to leave a gap after clipping.
        """
        _gain(gain)
        if gain != 1 and response != "bright":
            raise ValueError("Stroke gain requires the bright response")
        block = self._header(name, self._stroke_kind(response))
        offset = len(block)
        block.extend(_COUNT.pack(0))
        weights = None if isinstance(opacity, (int, float)) else iter(opacity)
        constant = _alpha(opacity) if isinstance(opacity, (int, float)) else 0.0
        count = 0
        for point in points:
            if self._vertices + count >= self._max_vertices:
                raise ValueError(f"Path frame vertex limit exceeded at {name}")
            if self._cancel is not None and count % 256 == 0:
                self._cancel.check()
            _point(point)
            if count == 0:
                block.extend(_POINT.pack(*point))
            else:
                try:
                    alpha = constant if weights is None else _alpha(next(weights))
                except StopIteration as error:
                    raise ValueError(f"Missing edge opacity at {name}") from error
                block.extend(_EDGE.pack(*point, alpha * gain))
            count += 1
        if count < 2:
            raise ValueError(f"Stroke {name} needs at least two vertices")
        if weights is not None:
            for _ in weights:
                raise ValueError(f"Extra edge opacity at {name}")
        _COUNT.pack_into(block, offset, count)
        self._append(block, count)

    def wireframe(
        self: Self,
        name: str,
        edges: Iterable[ScreenEdge],
        *,
        width: float,
        opacity: float = 1.0,
        response: Literal["linear", "bright"] = "linear",
    ) -> None:
        """Join consecutive projected edges, leaving a break at every missing edge.

        Pass a camera's centered, y-up edges. Width is in world units.
        """
        identifier(name)
        if type(width) not in (float, int) or not math.isfinite(width) or width <= 0:
            raise ValueError("wireframe width must be positive and finite")
        _alpha(opacity)
        self._stroke_kind(response)
        with self._transaction():
            self._wireframe(name, edges, width, opacity, response)

    @contextmanager
    def _transaction(self: Self) -> Iterator[None]:
        start, vertices, runs = len(self._data), self._vertices, self._runs
        try:
            yield
        except BaseException:
            # A caller can catch a projection error and draw a fallback.
            del self._data[start:]
            self._vertices, self._runs = vertices, runs
            raise

    def project(
        self: Self,
        camera: Camera3,
        strokes: Iterable[WorldStroke],
        *,
        scale: float = 1.0,
        reference_scale: float = 1.0,
        width_bounds: tuple[float, float] | None = None,
        response: Literal["linear", "bright"] = "linear",
    ) -> None:
        """Project one batch directly into the frame, preserving clipping gaps.

        Scale converts camera units to canvas units. At each endpoint the
        width multiplier is projected scale divided by reference_scale, clamped
        to width_bounds. The painter interpolates the resulting endpoint widths.
        Use None for a missing edge in an opacity tuple. A failed batch rolls back.
        """
        if self._cancel is not None:
            self._cancel.check()
        kind = self._stroke_kind(response)
        if any(
            type(v) not in (float, int) or not math.isfinite(v) or v <= 0
            for v in (scale, reference_scale)
        ):
            raise ValueError("Projection scales must be positive and finite")
        if width_bounds is not None and (
            not isinstance(width_bounds, tuple)
            or len(width_bounds) != 2
            or any(type(v) not in (float, int) or not math.isfinite(v) for v in width_bounds)
            or not 0 <= width_bounds[0] <= width_bounds[1]
            or width_bounds[1] <= 0
        ):
            raise ValueError(
                "Width bounds require two finite multipliers with 0 <= low <= high and high > 0"
            )
        names: list[str] = []
        styles: list[Style] = []

        def collect() -> Iterator[WorldStroke]:
            for stroke in strokes:
                if not isinstance(stroke, WorldStroke):
                    raise TypeError("Projection requires WorldStroke records")
                names.append(stroke.name)
                if stroke.gain == 1:
                    styles.append((stroke.width, stroke.opacity))
                elif kind == 0:
                    styles.append((stroke.width, stroke.opacity, stroke.gain))
                else:
                    raise ValueError("Stroke gain requires the bright response")
                yield stroke

        with self._transaction():
            view = camera_view(camera)
            geometry = _geometry(collect(), self._cancel)
            if self._projector is None:
                self._projector = StrokeProjector()
            runs = self._projector.batch(
                view,
                geometry,
                tuple(styles),
                (self.canvas.center, scale, reference_scale, width_bounds),
                (self._max_vertices - self._vertices, _MAX_RUNS - self._runs),
                self._cancel,
            )
            for path, count, vertices in runs:
                block = self._header(names[path], kind)
                block.extend(_COUNT.pack(count))
                block.extend(vertices)
                self._append(block, count)
            if self._cancel is not None:
                self._cancel.check()

    def _wireframe(
        self: Self,
        name: str,
        edges: Iterable[ScreenEdge],
        width: float,
        opacity: float,
        response: Literal["linear", "bright"],
    ) -> None:
        cx, cy = self.canvas.center

        def vertex(point: ScreenPoint) -> Vertex:
            x, y, _, scale = point
            return cx + x, cy - y, width * scale

        current: int | None = None
        next_edge = -1
        previous: ScreenPoint | None = None
        points: list[Vertex] = []
        for path, edge, a, b in _checked_edges(edges, self.time):
            if path != current or edge != next_edge or a != previous:
                if current is not None:
                    self.stroke(f"{name}/{current}", points, opacity=opacity, response=response)
                current = path
                points = [vertex(a)]
            if self._vertices + len(points) >= self._max_vertices:
                raise ValueError(f"Path frame vertex limit exceeded at {name}/{path}")
            if self._cancel is not None and len(points) % 256 == 0:
                self._cancel.check()
            points.append(vertex(b))
            next_edge = edge + 1
            previous = b
        if current is not None:
            self.stroke(f"{name}/{current}", points, opacity=opacity, response=response)

    def face(
        self: Self,
        name: str,
        points: Iterable[tuple[float, float]],
        *,
        level: float = 0.0,
    ) -> None:
        """Replace coverage inside one projected polygon with a level from 0 to 1.

        Draw distant work first, cover it with a face, then add the nearer
        strokes. The outline closes automatically. An even-odd fill includes
        the top and left edges of a rectangle and excludes the other two.
        """
        block = self._header(name, 5)
        offset = len(block)
        block.extend(_FACE.pack(0, _alpha(level)))
        count = 0
        for x, y in points:
            if self._vertices + count >= self._max_vertices:
                raise ValueError(f"Path frame vertex limit exceeded at {name}")
            if self._cancel is not None and count % 256 == 0:
                self._cancel.check()
            _point((x, y, 0))
            block.extend(_XY.pack(x, y))
            count += 1
        if count < 3:
            raise ValueError(f"Face {name} needs at least three vertices")
        _COUNT.pack_into(block, offset, count)
        self._append(block, count)

    def window(self: Self, name: str, draw: DrawPaths, *, masks: Iterable[PathMask]) -> None:
        """Show a second drawing through one or more outlines.

        Draw the view beyond the glass once at the same song time. Each mask
        reveals that view, optionally inverted, over the previous result.
        Exposure and glow apply after compositing. The window counts as one
        editable run. Nested windows are unsupported.
        """
        if self._window_child:
            raise ValueError("Windows cannot be nested")
        block = self._header(name, 6)
        offset = len(block)
        block.extend(bytes(3 * _COUNT.size))
        count = 0
        vertices = 0
        for mask in masks:
            if not isinstance(mask, PathMask):
                raise TypeError("A window needs PathMask outlines")
            count += 1
            vertices += len(mask.points)
            if vertices + self._vertices > self._max_vertices:
                raise ValueError(f"Path frame vertex limit exceeded at {name}")
            block.append(int(mask.inverted))
            block.extend(_COUNT.pack(len(mask.points)))
            for j, point in enumerate(mask.points):
                if self._cancel is not None and j % 256 == 0:
                    self._cancel.check()
                block.extend(_XY.pack(*point))
        if count == 0:
            raise ValueError("A window needs at least one mask")
        room = self._max_bytes - len(self._data) - len(block)
        view = PathFrame(self.canvas, self.time, self._limits, room, self._cancel, self._panorama)
        view._window_child = True
        view._max_vertices = self._max_vertices - self._vertices - vertices
        draw(self.time, view)
        if self._cancel is not None:
            self._cancel.check()
        child = view._freeze()
        vertices += child.vertices
        block.extend(child.data)
        _COUNT.pack_into(block, offset, vertices)
        _COUNT.pack_into(block, offset + 4, len(block) - offset - 8)
        _COUNT.pack_into(block, offset + 8, count)
        self._append(block, vertices)

    def world(
        self: Self,
        name: str,
        camera: Camera3,
        draw: Callable[[WorldBatch], None],
        *,
        depth: bool = True,
        reference_scale: float = 1.0,
        width_bounds: tuple[float, float] = (0.0, 16_384.0),
        water: WaterPlane | None = None,
    ) -> None:
        """Project the group's world coordinates at playback time.

        A group owns one depth buffer. Paint its dark surfaces and bright
        details together so nearer surfaces hide more distant lights. Use
        depth=False for a group of unoccluded lines. A WaterPlane draws a
        reflected group as a rippling background, replacing prior ink.
        """
        block = self._header(name, 7)
        offset = len(block)
        room = self._max_bytes - len(self._data) - offset - 8
        batch = WorldBatch(
            camera,
            depth=depth,
            water=water,
            reference_scale=reference_scale,
            width_bounds=width_bounds,
            vertices=self._max_vertices - self._vertices,
            remaining=room,
            cancel=self._cancel,
        )
        draw(batch)
        if self._cancel is not None:
            self._cancel.check()
        block.extend(bytes(8))
        count = batch._finish(block)
        _COUNT.pack_into(block, offset, count)
        _COUNT.pack_into(block, offset + 4, len(block) - offset - 8)
        self._append(block, count)

    def overlay(self: Self, name: str, draw: DrawPaths) -> None:
        """Draw on a blank layer and keep the brighter of each pair of pixels.

        Faces can cover detail within the layer while preserving work behind
        it. The layer shares the time and budgets of the parent. Like a
        window, it counts as one editable run and cannot contain another layer.
        """
        if self._window_child:
            raise ValueError("Windows and layers cannot be nested")
        block = self._header(name, 8)
        room = self._max_bytes - len(self._data) - len(block) - 8
        view = PathFrame(self.canvas, self.time, self._limits, room, self._cancel, self._panorama)
        view._window_child = True
        view._max_vertices = self._max_vertices - self._vertices
        draw(self.time, view)
        if self._cancel is not None:
            self._cancel.check()
        child = view._freeze()
        block.extend(_COUNT.pack(child.vertices))
        block.extend(_COUNT.pack(len(child.data)))
        block.extend(child.data)
        self._append(block, child.vertices)

    def stamp(
        self: Self,
        name: str,
        pixels: bytes,
        *,
        left: int,
        top: int,
        width: int,
        height: int,
        opacity: float = 1.0,
        density: int = 1,
    ) -> None:
        """Place a grayscale stamp in canvas units, keeping the brighter pixel.

        Each row has width * density unsigned bytes. Supply height * density
        rows, top to bottom. A threefold export can use density=3 to preserve
        fine lettering. Other output sizes use nearest sampling.
        """
        if any(type(v) is not int or not 0 <= v <= 16_384 for v in (left, top)):
            raise ValueError("Stamp offsets must be integers from 0 to 16384")
        _limit(density, 16, "Stamp density")
        _limit(width, 16_384 // density, "Stamp width")
        _limit(height, 16_384 // density, "Stamp height")
        if type(pixels) is not bytes or len(pixels) != width * height * density**2:
            raise ValueError("A stamp needs one byte per pixel")
        block = self._header(name, 9 if density == 1 else 11)
        block.extend(_COUNT.pack(1))
        extra = b"" if density == 1 else _COUNT.pack(density)
        block.extend(_COUNT.pack(len(pixels) + _STAMP.size + len(extra)))
        block.extend(extra)
        block.extend(_STAMP.pack(left, top, width, height, _alpha(opacity)))
        if len(self._data) + len(block) + len(pixels) > self._max_bytes:
            raise ValueError("Path frame or clip byte limit exceeded")
        block.extend(pixels)
        self._append(block, 1)

    def _spot(
        self: Self,
        kind: int,
        name: str,
        x: float,
        y: float,
        radius: float,
        opacity: float,
        gain: float = 1.0,
    ) -> None:
        block = self._header(name, kind)
        _point((x, y, radius))
        block.extend(_COUNT.pack(1))
        block.extend(_EDGE.pack(x, y, radius, _alpha(opacity) * gain))
        self._append(block, 1)

    def disk(
        self: Self,
        name: str,
        x: float,
        y: float,
        radius: float,
        *,
        opacity: float = 1.0,
        gain: float = 1.0,
    ) -> None:
        """Draw a disk. Gain brightens its partially covered edges before exposure."""
        _gain(gain)
        self._spot(1, name, x, y, radius, opacity, gain)

    def glow(
        self: Self, name: str, x: float, y: float, radius: float, *, opacity: float = 1.0
    ) -> None:
        """Brighten the drawing so far with a soft radial falloff."""
        self._spot(2, name, x, y, radius, opacity)

    def panorama(
        self: Self,
        name: str,
        camera: Camera3,
        *,
        north: Point3 = (0.0, 1.0, 0.0),
        rotation: float = 0.0,
        vertical_scale: float = 0.5,
        sample_step: int | None = None,
        scale: float = 1.0,
        opacity: float = 1.0,
    ) -> None:
        """Sample the clip's panorama here in paint order, ignoring camera translation.

        Longitude wraps in radians. Vertical texture position is one half minus
        vertical_scale times the sine of latitude. Outside the band no ink is added.
        Scale converts the focal distance into canvas units. By default the
        lens sets the spacing of exact ray samples. Set sample_step to 1
        through 16 output pixels for fixed spacing as the lens moves.
        """
        if self._panorama is None:
            raise ValueError("Pass a Panorama to capture_paths before drawing the sky")
        _, right, up, forward, focal, _, orthographic = camera_view(camera)
        if orthographic:
            raise ValueError("Panoramas require a perspective camera")
        if not math.isfinite(rotation) or not 1e-6 <= vertical_scale <= 1e6:
            raise ValueError("Panorama needs finite rotation and positive vertical scale")
        if not math.isfinite(scale) or scale <= 0 or not 1e-6 <= focal * scale <= 1e7:
            raise ValueError("Panorama needs a positive scale and focal distance")
        normal = _unit_axis(north)
        x, y, _ = normal
        across = _unit_axis((y, -x, 0.0)) if math.hypot(x, y) > 1e-10 else (1.0, 0.0, 0.0)
        block = self._header(name, 4 if sample_step is None else 10)
        block.extend(_COUNT.pack(1))
        if sample_step is not None:
            block.append(_limit(sample_step, 16, "Panorama sample step"))
        block.extend(
            _PANORAMA.pack(
                *right,
                *up,
                *forward,
                *normal,
                *across,
                focal * scale,
                math.remainder(rotation, math.tau),
                vertical_scale,
                _alpha(opacity),
            )
        )
        self._append(block, 1)

    def _freeze(self: Self) -> _Sample:
        _COUNT.pack_into(self._data, 4, self._runs)
        data = bytes(self._data)
        return _Sample(data, self._vertices, hashlib.sha256(data).digest())


def _runs(data: bytes) -> Iterator[tuple[str, int, int, int]]:
    offset = 8
    while offset < len(data):
        start = offset
        kind, size = _HEADER.unpack_from(data, offset)
        offset += _HEADER.size
        name = data[offset : offset + size].decode()
        offset += size
        (count,) = _COUNT.unpack_from(data, offset)
        offset += _COUNT.size
        if kind in (0, 3):
            offset += _POINT.size + (count - 1) * _EDGE.size
        elif kind in (6, 7, 8, 9, 11):
            (payload,) = _COUNT.unpack_from(data, offset)
            offset += _COUNT.size + payload
        elif kind == 10:
            offset += 1 + _PANORAMA.size
        elif kind == 5:
            offset += _FACE.size - _COUNT.size + count * _XY.size
        else:
            offset += _PANORAMA.size if kind == 4 else _EDGE.size
        yield name, start, offset, count


def _patch(source: _Sample, changes: _Sample, limits: PathLimits, remaining: int) -> _Sample:
    # Replace every run of each selected ID in paint order. Clipping can split
    # one path into runs with other layers between them.
    edits = list(_runs(changes.data))
    if not edits:
        raise ValueError("A path edit must draw at least one run")
    selected = {name for name, _, _, _ in edits}
    index = 0
    cursor = 0
    vertices = source.vertices
    pieces: list[bytes] = []
    for name, begin, end, count in _runs(source.data):
        if name not in selected:
            continue
        if index >= len(edits) or edits[index][0] != name:
            raise ValueError(f"Replace all runs of {name} in paint order or use with_frame")
        _, left, right, new_count = edits[index]
        pieces.extend((source.data[cursor:begin], changes.data[left:right]))
        vertices += new_count - count
        cursor = end
        index += 1
    if index != len(edits):
        raise ValueError(f"No matching run for {edits[index][0]}, use with_frame for new paths")
    pieces.append(source.data[cursor:])
    if vertices > limits.max_vertices:
        raise ValueError("Edited path frame exceeds the vertex limit")
    if sum(map(len, pieces)) > min(remaining, _MAX_FRAME_BYTES):
        raise ValueError("Edited path frame exceeds the byte limit")
    data = b"".join(pieces)
    return _Sample(data, vertices, hashlib.sha256(data).digest())


def _record(
    draw: DrawPaths,
    canvas: Canvas,
    now: Fraction,
    limits: PathLimits,
    remaining: int,
    cancel: PathCancellation | None,
    panorama: Panorama | None,
) -> _Sample:
    if cancel is not None:
        cancel.check()
    frame = PathFrame(canvas, now, limits, remaining, cancel, panorama)
    try:
        draw(now, frame)
        if cancel is not None:
            cancel.check()
        return frame._freeze()
    except Exception as error:
        error.add_note(f"Capturing paths at {now} ms")
        raise


@dataclass(frozen=True, slots=True)
class PathClip:
    """An immutable sequence of sampled monochrome frames for native rendering."""

    canvas: Canvas
    times: tuple[Fraction, ...]
    end: Fraction
    fps: int
    limits: PathLimits
    _samples: tuple[_Sample, ...] = field(repr=False)
    panorama: Panorama | None = field(default=None, repr=False)
    nbytes: int = field(init=False)
    sha256: str = field(init=False)

    def __post_init__(self: Self) -> None:
        digest = hashlib.sha256(b"beatwright.path_clip.v1\0")
        digest.update(f"{self.canvas.width}/{self.canvas.height}/{self.fps}/{self.end}\0".encode())
        digest.update(self.canvas.space.encode() + b"\0")
        size = 0
        if self.panorama is not None:
            digest.update(self.panorama._digest)
            size += len(self.panorama.pixels)
        for time, sample in zip(self.times, self._samples, strict=True):
            digest.update(str(time).encode() + b"\0" + sample.digest)
            size += len(sample.data)
        object.__setattr__(self, "nbytes", size)
        object.__setattr__(self, "sha256", digest.hexdigest())

    def __len__(self: Self) -> int:
        return len(self.times)

    def _index(self: Self, now: int | Fraction) -> int:
        t = at_ms(now).resolve()
        if t < self.times[0] or t >= self.end:
            raise ValueError("Time outside the half-open path clip")
        return bisect_right(self.times, t) - 1

    def inspect(self: Self, now: int | Fraction) -> PathSample:
        """Report the actual sample time and ordered runs without painting."""
        index = self._index(now)
        item = self._samples[index]
        return PathSample(
            self.times[index],
            tuple(run[0] for run in _runs(item.data)),
            item.vertices,
            len(item.data),
            item.digest.hex(),
        )

    def render(
        self: Self,
        now: int | Fraction,
        *,
        width: int,
        cancel: PathCancellation | None = None,
        exposure: PathExposure | None = None,
        format: Literal["gray8", "yuv420p", "rgb24"] = "gray8",
    ) -> bytes:
        """Paint one sample as gray8, planar yuv420p or packed rgb24.

        Both color formats need even dimensions. Set levels explicitly.
        RGB expands limited-range BT.601 video, with each two-by-two block
        sharing a chroma sample. Use gray8 to inspect the luma codes.
        """
        if format not in ("gray8", "yuv420p", "rgb24"):
            raise ValueError("Path output format must be gray8, yuv420p or rgb24")
        if exposure is not None and not isinstance(exposure, PathExposure):
            raise ValueError("Use a PathExposure to set the output levels")
        _limit(width, 16_384, "width")
        item = self._samples[self._index(now)]
        texture = self.panorama
        return paint_sample(
            item.data,
            (self.canvas.width, self.canvas.height),
            width,
            self.limits.max_work,
            cancel,
            texture,
            exposure,
            format,
        )

    def video_frames(
        self: Self, *, width: int, cancel: PathCancellation | None = None
    ) -> Iterator[bytes]:
        """Yield gray8 frames at the video frame rate. Skip samples between frame times."""
        step = Fraction(1000, self.fps)
        for i in range(math.ceil(self.times[0] / step), math.ceil(self.end / step)):
            yield self.render(i * step, width=width, cancel=cancel)

    def with_frame(
        self: Self, now: int | Fraction, draw: DrawPaths, *, cancel: PathCancellation | None = None
    ) -> Self:
        """Replace one exact sample while sharing every untouched frame with this clip."""
        return self._edit(now, draw, cancel, partial=False)

    def with_paths(
        self: Self, now: int | Fraction, draw: DrawPaths, *, cancel: PathCancellation | None = None
    ) -> Self:
        """Redraw selected IDs in place at one sample, keeping every other run.

        Supply every occurrence of each selected ID in original paint order.
        Use with_frame when a change adds, removes or reorders runs.
        """
        return self._edit(now, draw, cancel, partial=True)

    def _edit(
        self: Self,
        now: int | Fraction,
        draw: DrawPaths,
        cancel: PathCancellation | None,
        *,
        partial: bool,
    ) -> Self:
        i = self._index(now)
        if self.times[i] != now:
            raise ValueError("A path edit must name an exact sample time")
        remaining = self.limits.max_bytes - self.nbytes + len(self._samples[i].data)
        updated = _record(
            draw, self.canvas, self.times[i], self.limits, remaining, cancel, self.panorama
        )
        if partial:
            updated = _patch(self._samples[i], updated, self.limits, remaining)
        if cancel is not None:
            cancel.check()
        if self._samples[i].data == updated.data:
            return self
        samples = (*self._samples[:i], updated, *self._samples[i + 1 :])
        return type(self)(
            self.canvas, self.times, self.end, self.fps, self.limits, samples, self.panorama
        )


def capture_paths(
    draw: DrawPaths,
    *,
    canvas: Canvas,
    during: tuple[Instant, Instant],
    fps: int,
    anchors: Iterable[Instant] = (),
    limits: PathLimits = PathLimits(),
    panorama: Panorama | None = None,
    cancel: PathCancellation | None = None,
) -> PathClip:
    """Sample at the start, then at global frame ticks and exact anchors before the end."""
    _limit(fps, 1000, "fps")
    if not isinstance(canvas, Canvas) or not isinstance(limits, PathLimits):
        raise TypeError("Path capture requires Canvas and PathLimits")
    if not callable(draw) or len(during) != 2 or not all(isinstance(t, Instant) for t in during):
        raise TypeError("Path capture requires a drawing callback and two Instant bounds")
    start, end = (time.resolve() for time in during)
    if start < 0 or end <= start:
        raise ValueError("Path capture needs an increasing nonnegative time window")
    step = Fraction(1000, fps)
    first, last = math.floor(start / step) + 1, math.ceil(end / step)
    if last - first + 1 > limits.max_frames:
        raise ValueError("Path clip frame limit exceeded")
    times = {start}
    times.update(i * step for i in range(first, last))
    for index, anchor in enumerate(anchors):
        if index >= limits.max_frames:
            raise ValueError("Too many path anchors")
        if not isinstance(anchor, Instant):
            raise TypeError("A path anchor must be an Instant")
        if start < (t := anchor.resolve()) < end:
            times.add(t)
            if len(times) > limits.max_frames:
                raise ValueError("Path clip frame limit exceeded including anchors")
    clock = tuple(sorted(times))
    if panorama is not None and not isinstance(panorama, Panorama):
        raise TypeError("Expected a Panorama for the clip texture")
    remaining = limits.max_bytes - (len(panorama.pixels) if panorama is not None else 0)
    if remaining < 8:
        raise ValueError("Path clip byte limit exceeded")
    records = []
    for time in clock:
        sample = _record(draw, canvas, time, limits, remaining, cancel, panorama)
        remaining -= len(sample.data)
        records.append(sample)
    return PathClip(canvas, clock, end, fps, limits, tuple(records), panorama)


def path_timeline(
    clips: PathClip | Iterable[PathClip],
    *,
    exposure: Callable[[Fraction], PathExposure] | None = None,
) -> PathTimeline:
    """Compile contiguous captures on one song clock for preview and video.

    Return this from build_timeline(ctx). A generator can release old captures
    as the compiler writes pages. Use one canvas, rate, work limit and panorama
    throughout. Exposure receives exact sample times in milliseconds, including
    anchors. Default video levels are 16 and 235.
    """

    def batches() -> Iterator[PathBatch]:
        for clip in (clips,) if isinstance(clips, PathClip) else clips:
            if not isinstance(clip, PathClip):
                raise TypeError("path_timeline expects PathClip captures")
            yield PathBatch(
                clip.canvas,
                clip.fps,
                clip.end,
                clip.limits.max_work,
                clip.panorama,
                ((t, row.data) for t, row in zip(clip.times, clip._samples, strict=True)),
            )

    return PathTimeline(batches(), exposure)
