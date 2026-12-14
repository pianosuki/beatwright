"""Project a batch of 3D lines to directed sprite poses with perspective taper."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Protocol, Self

from beatwright.compiler.path_paint import Point3, camera_view
from beatwright.runtime.engine import native_module

if TYPE_CHECKING:
    from beatwright.compiler.path_paint import Camera3, View


type Beam = tuple[int, Point3, Point3, float, float]


class _Kernel(Protocol):
    def __call__(
        self: Self, view: View, style: BeamProjector, rows: list[Beam], gain: float, /
    ) -> bytes: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class BeamProjector:
    """Turn named world lines into packed rows for a sprite Collector.

    Divide the local camera scale by reference_scale to get the multiplier
    on stroke width, then clamp it to the weights interval. Width below
    minimum[1] fades as a power of its fraction of that width. Drop lines
    shorter than minimum[0] pixels. Extend their length at joints by the
    smaller of overlap[0] pixels and overlap[1] times the mean width.

    Overscan extends the clipping rectangle. Margin expands the visibility
    test on the final rotated rectangle. Both use canvas pixels.
    """

    texture: int
    canvas: tuple[int, int] = (1280, 720)
    reference_scale: float = 1.0
    weights: tuple[float, float] = (1e-7, 1e7)
    overscan: float = 0.0
    margin: float = 0.0
    minimum: tuple[float, float] = (0.01, 0.01)
    overlap: tuple[float, float] = (0.0, 0.0)
    attenuation: float = 1.0
    opacity_cutoff: float = 0.0
    max_dimension: float = 1e7
    _kernel: _Kernel = field(init=False, repr=False, compare=False)

    def __post_init__(self: Self) -> None:
        if type(self.texture) is not int or not 0 <= self.texture < 2**32:
            raise ValueError("Beam texture must be an unsigned 32-bit integer")
        kernel = getattr(native_module(), "_project_beams", None)
        if kernel is None:
            raise ValueError("Update beatwright-engine to project tapered lines")
        object.__setattr__(self, "_kernel", kernel)

    def project(self: Self, camera: Camera3, lines: list[Beam], *, gain: float = 1.0) -> bytes:
        """Clip up to 32,768 lines, preserving input order and feature IDs.

        Supply (key, start_xyz, end_xyz, width, opacity) for each line.
        The packed output holds full dimensions, clockwise angle and the
        signed difference of the endpoint widths divided by their sum.
        """
        return self._kernel(camera_view(camera), self, lines, gain)
