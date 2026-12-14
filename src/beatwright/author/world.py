"""Perspective geometry for the native path painter."""

from __future__ import annotations

from dataclasses import dataclass
from struct import Struct
from typing import TYPE_CHECKING, Self

from beatwright.compiler.path_paint import camera_view, pack_segments

if TYPE_CHECKING:
    from beatwright.author.spatial import Camera3
    from beatwright.compiler.path_paint import PathCancellation, Point3

_LENS = Struct("<B17d")
_WATER = Struct("<3d")
_QUAD = Struct("<B14d")
_LINE = Struct("<B8d")
_POINT = Struct("<B6d")
_STAR = Struct("<B5d")
_BLOOM = Struct("<Bd")


def _number(value: float, low: float, high: float, label: str) -> float:
    if type(value) not in (float, int) or not low <= value <= high:
        raise ValueError(f"{label} must be a finite number from {low} to {high}")
    return value


def _position(p: Point3) -> None:
    x, y, z = p
    if not (-1e7 <= x <= 1e7 and -1e7 <= y <= 1e7 and -1e7 <= z <= 1e7):
        raise ValueError("World coordinates must be finite and within ±10000000")


def _size(n: float) -> float:
    return _number(n, 0, 16_384, "World size")


def _power(opacity: float, gain: float) -> float:
    return _number(opacity, 0, 1, "World opacity") * _number(gain, 0, 1.6, "World gain")


@dataclass(frozen=True, slots=True)
class WaterPlane:
    """A horizontal reflective surface at a world y coordinate.

    Set `seconds` to the elapsed time on the wave clock. Pass the original
    camera to the frame. The renderer reflects it across the plane.
    """

    level: float
    seconds: float
    opacity: float = 1.0

    def __post_init__(self: Self) -> None:
        _number(self.level, -1e7, 1e7, "Water level")
        _number(self.seconds, -1e7, 1e7, "Water clock")
        _number(self.opacity, 0, 1, "Water opacity")


class WorldBatch:
    """World-space surfaces and details for one frame.

    `PathFrame.world` passes this batch to your draw callback. Projected widths
    and radii scale the same way with distance. The renderer paints quads first,
    then lines, disks and stars in the order you added them.
    """

    def __init__(
        self: Self,
        camera: Camera3,
        *,
        depth: bool,
        water: WaterPlane | None,
        reference_scale: float,
        width_bounds: tuple[float, float],
        vertices: int,
        remaining: int,
        cancel: PathCancellation | None,
    ) -> None:
        if type(depth) is not bool:
            raise TypeError("Depth testing requires a boolean")
        if water is not None and (not depth or not isinstance(water, WaterPlane)):
            raise ValueError("Use a WaterPlane and enable depth testing for reflections")
        eye, right, vertical, forward, focal, near, orthographic = camera_view(camera)
        if orthographic:
            raise ValueError("World batches require a perspective camera")
        _position(eye)
        axes = (right, vertical, forward)
        for i, axis in enumerate(axes):
            _position(axis)
            other = axes[i - 1]
            square = sum(a * a for a in axis)
            dot = sum(a * b for a, b in zip(axis, other, strict=True))
            if abs(square - 1) > 1e-8 or abs(dot) > 1e-8:
                raise ValueError("Camera needs three orthogonal unit vectors")
        _number(focal, 1e-6, 1e7, "Focal length")
        _number(near, 1e-6, 1e7, "Near plane")
        _number(reference_scale, 1e-6, 1e7, "Reference scale")
        low, high = width_bounds
        _size(low)
        _number(high, max(low, 1e-6), 16_384, "Upper width bound")
        mode = 2 if water is not None else int(depth)
        self._faces = bytearray(
            _LENS.pack(
                mode, *eye, *right, *vertical, *forward, focal, near, reference_scale, low, high
            )
        )
        if water is not None:
            self._faces.extend(_WATER.pack(water.level, water.seconds, water.opacity))
        self._details = bytearray()
        self._remaining = remaining
        self._vertices = 0
        self._limit = vertices
        self._cancel = cancel
        self._depth = depth
        self._bloom = False
        self._reserve(0, 0)

    def _check_space(self: Self, size: int, count: int) -> None:
        if self._cancel is not None:
            self._cancel.check()
        if self._vertices + count > self._limit:
            raise ValueError("Path frame vertex limit exceeded")
        if len(self._faces) + len(self._details) + size > self._remaining:
            raise ValueError("Path frame or clip byte limit exceeded")

    def _reserve(self: Self, size: int, count: int) -> None:
        self._check_space(size, count)
        self._vertices += count

    def _require_depth(self: Self) -> None:
        if not self._depth:
            raise ValueError("Enable depth testing for surfaces, lights and bloom")

    def _finish(self: Self, block: bytearray) -> int:
        block.extend(self._faces)
        block.extend(self._details)
        return self._vertices

    def quad(
        self: Self,
        corners: tuple[Point3, Point3, Point3, Point3],
        *,
        level: float = 0.0,
        depth_bias: float = 0.0,
    ) -> None:
        """Paint two triangles sharing the diagonal from corner zero to two.

        A small positive depth bias brings the face toward the camera. The
        units approximate world distance for small offsets relative to depth.
        """
        self._require_depth()
        a, b, c, d = corners
        for corner in corners:
            _position(corner)
        _number(level, 0, 1, "Face level")
        _number(depth_bias, -1e4, 1e4, "Depth bias")
        data = _QUAD.pack(0, *a, *b, *c, *d, level, depth_bias)
        self._reserve(len(data), 4)
        self._faces.extend(data)

    def line(
        self: Self, a: Point3, b: Point3, width: float, *, opacity: float = 1.0, gain: float = 1.0
    ) -> None:
        """Taper one bright line between two world positions."""
        _position(a)
        _position(b)
        data = _LINE.pack(1, *a, *b, _size(width), _power(opacity, gain))
        self._reserve(len(data), 2)
        self._details.extend(data)

    def segments(self: Self, records: bytes) -> None:
        """Append independent lines supplied by an author extension.

        Each 64-byte row is eight little-endian double-precision numbers.
        Supply x, y, z for each endpoint, then the full width and opacity.
        Each row draws a line with gain 1. An invalid row rejects the whole batch.
        """
        if type(records) is not bytes:
            raise TypeError("Segment records must be immutable bytes")
        count, tail = divmod(len(records), 64)
        if tail:
            raise ValueError("Each segment needs eight little-endian float64 values")
        self._check_space(count * _LINE.size, count * 2)
        if not count:
            return
        encoded = pack_segments(records, self._cancel)
        self._details.extend(encoded)
        self._vertices += count * 2

    def point(
        self: Self,
        center: Point3,
        radius: float,
        *,
        opacity: float = 1.0,
        gain: float = 1.0,
        halo: float = 0.0,
    ) -> None:
        """Draw a disk with an optional diffuse halo at the same depth."""
        self._require_depth()
        _position(center)
        data = _POINT.pack(2, *center, _size(radius), _power(opacity, gain), _size(halo))
        self._reserve(len(data), 1)
        self._details.extend(data)

    def star(
        self: Self, center: Point3, radius: float, *, opacity: float = 1.0, gain: float = 1.0
    ) -> None:
        """Draw a disk with three bands of glow and four tapered rays."""
        self._require_depth()
        _position(center)
        data = _STAR.pack(3, *center, _size(radius), _power(opacity, gain))
        self._reserve(len(data), 1)
        self._details.extend(data)

    def bloom(self: Self, strength: float) -> None:
        """Apply bloom to the visible highlights drawn so far, at most once per batch."""
        self._require_depth()
        if self._bloom:
            raise ValueError("Use at most one bloom pass per batch")
        data = _BLOOM.pack(4, _number(strength, 0, 1, "Bloom strength"))
        self._reserve(len(data), 0)
        self._details.extend(data)
        self._bloom = True
