"""Conservative text sampling demand, independent of frame evaluation and PNG allocation."""

from __future__ import annotations

import math
import sys
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from fractions import Fraction
from typing import TYPE_CHECKING, Self, cast

if TYPE_CHECKING:
    from beatwright.model.animation import Step, Tween

from beatwright.model.curves.values import number
from beatwright.model.text import (
    StretchBound as StretchBound,
)
from beatwright.model.text import (
    TextRasterTarget as TextRasterTarget,
)
from beatwright.model.text import (
    TextSampling as TextSampling,
)
from beatwright.render.images import MAX_PNG_PIXELS
from beatwright.render.typography import GLYPH_SIZE, MAX_GLYPH_SIZE, MAX_MASK_HEIGHT, MAX_MASK_WIDTH

if TYPE_CHECKING:
    from beatwright.model.animation import Curve, Transform, VectorInput


_IDENTITY = StretchBound()


def _multiply(bound: StretchBound, *factors: float | Fraction) -> StretchBound:
    if bound.value == 0 or 0 in factors:
        return StretchBound(0)
    if bound.saturated:
        return bound
    product = Fraction.from_float(bound.value)
    for factor in factors:
        if not isinstance(factor, Fraction) and not math.isfinite(factor):
            return StretchBound(sys.float_info.max, True)
        if factor != 1.0:
            product *= factor if isinstance(factor, Fraction) else Fraction.from_float(factor)
    if product > sys.float_info.max:
        return StretchBound(sys.float_info.max, True)
    value = float(product)
    # Round outward when needed. Identity and exact power-of-two boundaries stay exact, and
    # positive underflow never becomes a zero scale.
    if value < product:
        value = math.nextafter(value, math.inf)
    return StretchBound(value)


def _shear_norm(magnitude: float) -> float:
    if magnitude == 0:
        return 1.0
    value = math.hypot(1, magnitude / 2) + magnitude / 2
    # The positive root solves s * (s - |h|) = 1. Verify the rounded
    # candidate against that equation exactly before using it as a bound.
    h = Fraction.from_float(magnitude)
    while math.isfinite(value):
        s = Fraction.from_float(value)
        if s * (s - h) >= 1:
            break
        value = math.nextafter(value, math.inf)
    return value


def _vectors(spec: VectorInput | Curve | Tween | Step) -> Iterator[tuple[float, float]]:
    from beatwright.model.animation import Curve, Step

    if not isinstance(spec, Curve):
        yield cast("tuple[float, float]", spec)
        return
    yield cast("tuple[float, float]", spec.default)
    for segment in spec.segments:
        if isinstance(segment, Step):
            yield cast("tuple[float, float]", segment.value)
        else:
            yield cast("tuple[float, float]", segment.from_value)
            yield cast("tuple[float, float]", segment.to_value)


def transform_stretch(transform: Transform, parent: StretchBound = _IDENTITY) -> StretchBound:
    """Bound the operator norm over all authored times, including inactive segments.

    Every admitted easing is monotone between its endpoints. Position and pivot affect
    translation only. Rotation has norm one and each component shear has norm hypot(1, h/2) +
    abs(h)/2. During preparation, products bound nested, noncommuting transforms in real
    arithmetic. Each computed bound rounds outward to a finite f64 or carries an explicit
    saturation flag.
    """
    from beatwright.model.animation import Transform

    if type(transform) is not Transform or type(parent) is not StretchBound:
        raise TypeError("Text stretch requires Transform and a parent StretchBound")
    scale = max(max(abs(x), abs(y)) for x, y in _vectors(transform.scale))
    hx = hy = 0.0
    for x, y in _vectors(transform.shear):
        hx = max(hx, abs(x))
        hy = max(hy, abs(y))
    return _multiply(parent, scale, _shear_norm(hx), _shear_norm(hy))


def _bucket(desired_em: float) -> int:
    em = GLYPH_SIZE
    while em < desired_em and em < MAX_GLYPH_SIZE:
        em *= 2
    return em


@dataclass(frozen=True, slots=True)
class DensityDemand:
    """The requested pixels per em, selected bucket, and saturation flag."""

    desired_em: float
    bucket_em: int
    saturated: bool

    def __post_init__(self: Self) -> None:
        bound = StretchBound(self.desired_em, self.saturated)
        if type(self.bucket_em) is not int or self.bucket_em != _bucket(bound.value):
            raise ValueError("Text density bucket disagrees with demand")
        object.__setattr__(self, "desired_em", bound.value)


def density_demand(
    font_size: float, bound: StretchBound, target: TextRasterTarget
) -> DensityDemand:
    """Estimate text density after transform stretch and output fit."""
    size = number(font_size, "Text font_size")
    if size <= 0 or type(bound) is not StretchBound or type(target) is not TextRasterTarget:
        raise ValueError("Text density requires positive font_size, stretch bound and target")
    value = _multiply(bound, size, target.pixel_ratio)
    return DensityDemand(value.value, _bucket(value.value), value.saturated)


@dataclass(frozen=True, slots=True)
class RasterFit:
    """An admitted raster size and the limits that reduced its density."""

    raster_em: int
    width: int
    height: int
    reasons: tuple[str, ...]


def fit_raster(
    demand: DensityDemand, dimensions_at_em: Callable[[int], tuple[int, int]]
) -> RasterFit:
    """Measure candidate extents before allocating pixels, including intermediate crops.

    Width and height are the measured admission extent supplied by the caller.
    They can exceed the emitted PNG dimensions when a tight scratch mask and
    a baseline-registered destination both need admission.
    """
    if type(demand) is not DensityDemand:
        raise TypeError("Text raster fitting requires DensityDemand")
    em = demand.bucket_em
    reasons = []
    if demand.desired_em > MAX_GLYPH_SIZE:
        reasons.append("max_em")
    while em:
        width, height = dimensions_at_em(em)
        if any(type(n) is not int or n < 1 for n in (width, height)):
            raise ValueError("Measured text raster dimensions must be positive integers")
        if (
            width <= MAX_MASK_WIDTH
            and height <= MAX_MASK_HEIGHT
            and width * height <= MAX_PNG_PIXELS
        ):
            return RasterFit(em, width, height, tuple(reasons))
        if em == demand.bucket_em:
            reasons.append("allocation")
        em //= 2
    raise ValueError(
        "Text exceeds shared raster dimensions or 4 Mi-pixels at 1 em. To fit the limit, split the phrase"
    )
