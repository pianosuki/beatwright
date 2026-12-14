"""Target-aware text preparation uses curve bounds and measures raster allocations first."""

from __future__ import annotations

import math
import sys
from dataclasses import FrozenInstanceError
from fractions import Fraction

import pytest

from beatwright.author import Transform, at_ms, curve, deg, step, tween
from beatwright.model.curves import Ease
from beatwright.render.text_density import (
    DensityDemand,
    StretchBound,
    TextRasterTarget,
    TextSampling,
    density_demand,
    fit_raster,
    transform_stretch,
)
from beatwright.targets.osu.canvas import canvas_projection


def test_projection_roundtrip_and_strict_fields() -> None:
    canvas = TextRasterTarget.canvas(1280, 720)
    video = TextRasterTarget.video(1280, 720, 1920, 2160)
    osu = TextRasterTarget.osu(1280, 720)
    assert (canvas.pixel_scale, video.pixel_scale) == (1, 1.5)
    assert (
        osu.pixel_scale
        == canvas_projection({"canvas": {"width": 1280, "height": 720}})["scale"] * 480 / 540
    )
    for target in (canvas, video, osu):
        assert TextRasterTarget.from_dict(target.to_dict()) == target
        for change in (
            {"version": True},
            {"pixel_scale": True},
            {"pixel_scale": -1},
            {"extra": 0},
            {"canvas_width": True},
        ):
            with pytest.raises(ValueError):
                TextRasterTarget.from_dict(target.to_dict() | change)
    for dims in ((-1, 720), (63, 64), (65, 64), (4098, 2160), (True, 720)):
        with pytest.raises(ValueError):
            TextRasterTarget.video(960, 540, *dims)
    with pytest.raises(ValueError):
        TextRasterTarget("canvas", 960, 540, 1200, 720)
    with pytest.raises(FrozenInstanceError):
        canvas.kind = "video"
    with pytest.raises(TypeError):
        TextSampling(canvas, 2)


@pytest.mark.parametrize("ease", tuple(Ease))
def test_animated_whole_curve_bound_covers_rotated_successive_shears(ease: Ease) -> None:
    scale = curve(
        (1, 2), (tween(at_ms(0), at_ms(5), (-2, 1), (1, -3), ease), step(at_ms(8), (0, -5)))
    )
    shear = curve((-4, 1), (tween(at_ms(0), at_ms(5), (0, -2), (1, 3), ease),))
    local = Transform(
        position=(-2e9, 2e9), pivot=(4, 7), rotation=deg(29), scale=scale, shear=shear
    )
    parent = transform_stretch(Transform(rotation=deg(75), scale=(1, 2)))
    bound = transform_stretch(local, parent)
    assert not bound.saturated
    assert bound.value == pytest.approx(2 * 5 * (math.hypot(1, 2) + 2) * (math.hypot(1, 1.5) + 1.5))
    for sx, sy in ((1, 2), (-2, 1), (-0.5, -1), (1, -3), (0, -5)):
        for hx, hy in ((-4, 1), (0, -2), (0.5, 0.5), (1, 3)):
            # Enumerate directions independently through S, Hx, Hy, R, and the parent scale.
            for theta in (0, math.pi / 11, math.pi / 3, math.pi / 2, math.pi * 3 / 4):
                x, y = sx * math.cos(theta), sy * math.sin(theta)
                x += hx * y
                y += hy * x
                angle = math.radians(29)
                x, y = (
                    math.cos(angle) * x - math.sin(angle) * y,
                    math.sin(angle) * x + math.cos(angle) * y,
                )
                assert math.hypot(x, 2 * y) <= bound.value


def test_overflow_zero_and_small_positive_bounds_are_distinct() -> None:
    maximum = sys.float_info.max
    high = transform_stretch(Transform(scale=(maximum, maximum)), StretchBound(2))
    assert high == StretchBound(maximum, True)
    assert transform_stretch(Transform(shear=(maximum, 0))) == high
    assert transform_stretch(Transform(shear=(maximum, maximum), scale=(0, 0))) == StretchBound(0)
    # The finite marker records the lost magnitude even if a later transform shrinks.
    assert transform_stretch(Transform(scale=(0.125, 0.5)), high) == high
    assert transform_stretch(Transform(scale=(0, 0)), high) == StretchBound(0)
    tiny = transform_stretch(Transform(scale=(0.25, 0.25)), StretchBound(math.ulp(0.0)))
    assert 0 < tiny.value < 1 and not tiny.saturated
    demand = density_demand(maximum, StretchBound(2), TextRasterTarget.canvas(960, 540))
    assert (demand.saturated, demand.bucket_em) == (True, 2048)
    for invalid in ((math.inf, False), (-1, False), (2000, True), (1, 1)):
        with pytest.raises(ValueError):
            StretchBound(*invalid)


def test_shear_and_chain_products_round_outward_at_f64_boundaries() -> None:
    for h in (math.ulp(0.0), 0.1, 1.0, 3.0, 1e140):
        sigma = Fraction(transform_stretch(Transform(shear=(0, h))).value)
        assert sigma * (sigma - Fraction(h)) >= 1
    for parent, local in ((0.1, 0.3), (1.25, 256), (math.ulp(0.0), 0.25)):
        bound = transform_stretch(Transform(scale=(local, local)), StretchBound(parent))
        assert Fraction(bound.value) >= Fraction(parent) * Fraction(local)


def test_bucket_boundary_and_preallocation_reduction() -> None:
    target = TextRasterTarget.video(960, 540, 1920, 1080)
    bound = StretchBound(1)
    assert density_demand(128, bound, target) == DensityDemand(256, 256, False)
    assert density_demand(math.nextafter(128, math.inf), bound, target).bucket_em == 512
    demand = density_demand(2048, bound, target)
    tried = []

    def measure(em: int) -> tuple[int, int]:
        tried.append(em)
        return 32 * em, 4 * em

    fit = fit_raster(demand, measure)
    assert tried == [2048, 1024, 512, 256, 128]
    assert (fit.raster_em, fit.width, fit.height, fit.reasons) == (
        128,
        4096,
        512,
        ("max_em", "allocation"),
    )
    with pytest.raises(ValueError, match="split the phrase"):
        fit_raster(demand, lambda _: (8193, 1))
    with pytest.raises(ValueError, match="positive integers"):
        fit_raster(demand, lambda _: (True, 1))


@pytest.mark.parametrize("width,height", [(8192, 512), (1024, 4096), (2048, 2048)])
def test_exact_raster_limits_fit_without_reduction(width: int, height: int) -> None:
    result = fit_raster(DensityDemand(64, 256, False), lambda _: (width, height))
    assert result.reasons == () and result.raster_em == 256
