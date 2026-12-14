"""Independent geometry and arithmetic checks for the affine value layer."""

from __future__ import annotations

import math
import sys
from fractions import Fraction

import pytest

from beatwright.model.affine import Affine, AffineError, Point, Space, SpaceMap, Vector


def full(matrix: Affine) -> tuple[tuple[float, ...], ...]:
    return ((matrix.a, matrix.c, matrix.tx), (matrix.b, matrix.d, matrix.ty), (0, 0, 1))


def multiply(
    left: tuple[tuple[float, float, float], tuple[float, float, float], tuple[int, int, int]],
    right: tuple[tuple[float, float, float], tuple[float, float, float], tuple[int, int, int]],
) -> tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]]:
    return tuple(
        tuple(sum(left[row][k] * right[k][column] for k in range(3)) for column in range(3))
        for row in range(3)
    )


def assert_matrix_matches(
    actual: tuple[tuple[float, float, float], tuple[float, float, float], tuple[int, int, int]],
    expected: tuple[
        tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]
    ],
) -> None:
    for row, expected_row in zip(actual, expected, strict=True):
        assert row == pytest.approx(expected_row)


def test_order_rotation_and_shear() -> None:
    rotate = Affine.rotation_degrees(90)
    move = Affine.translation(4, 5)
    assert rotate.apply_vector(1, 0) == pytest.approx((0, 1))
    assert rotate.compose(move).apply_point(1, 0) == pytest.approx((-5, 5))
    assert move.compose(rotate).apply_point(1, 0) == pytest.approx((4, 6))
    assert Affine.shear(2, 3).apply_point(1, 1) == (3, 10)
    assert_matrix_matches(full(move.compose(rotate)), multiply(full(move), full(rotate)))


def test_components_pivot_and_nonorthogonal_parent() -> None:
    pivot = (3, -2)
    position = (7, 9)
    component = Affine.components(
        position=position, pivot=pivot, angle_radians=0.4, shear=(0.3, -0.2), scale=(2, 3)
    )
    assert component.apply_point(*pivot) == pytest.approx((10, 7))
    parent = Affine.scale(2, 1)
    child = Affine.rotation_degrees(45)
    world = parent.compose(child)
    assert world.a * world.c + world.b * world.d != pytest.approx(0)
    assert_matrix_matches(full(world), multiply(full(parent), full(child)))


def test_zero_scales_mirrors_bounds_and_space_tags() -> None:
    local, parent, world = Space("local"), Space("parent"), Space("world")
    collapse = SpaceMap(Affine.scale(-2, 0), local, parent)
    move = SpaceMap(Affine.translation(3, 4), parent, world)
    combined = move.compose(collapse)
    assert combined.apply_point(Point(2, 5, local)) == Point(-1, 4, world)
    assert combined.apply_vector(Vector(2, 5, local)) == Vector(-4, 0, world)
    assert combined.matrix.bounds(0, 0, 2, 5) == (-1, 4, 3, 4)
    with pytest.raises(AffineError):
        combined.inverse()
    with pytest.raises(ValueError):
        move.compose(move)
    with pytest.raises(ValueError):
        combined.apply_point(Point(0, 0, parent))


def test_inverse_scale_conditioning_and_translation_overflow() -> None:
    for magnitude in (1e-200, 1e200):
        matrix = Affine.scale(magnitude, magnitude)
        inverse = matrix.inverse()
        assert inverse.a == pytest.approx(1 / magnitude)
        assert inverse.d == pytest.approx(1 / magnitude)
    assert Affine.scale(1, 2e-12).inverse().d == pytest.approx(5e11)
    with pytest.raises(AffineError, match="ill_conditioned"):
        Affine.scale(1, 5e-13).inverse()
    with pytest.raises(AffineError, match="structural_singular"):
        Affine(0, 0, 0, 0, 2, 3).inverse()
    with pytest.raises(AffineError) as error:
        Affine(1e-200, 0, 0, 1e-200, 1e200, 0).inverse()
    assert error.value.code == "nonfinite_result"
    assert error.value.operation.startswith("inverse")
    with pytest.raises(AffineError) as coefficient_error:
        Affine.scale(1e308, 1e-10).inverse(minimum_rcond=0)
    assert coefficient_error.value.code == "nonfinite_result"


def test_checked_conservative_product_and_exact_finite_cancellation() -> None:
    maximum = sys.float_info.max
    matrix = Affine(maximum, 0, -maximum, 1, 0, 0)
    exact = Fraction.from_float(maximum) * 2 + Fraction.from_float(-maximum) * 2
    assert exact == 0
    with pytest.raises(AffineError) as error:
        matrix.apply_vector(2, 2)
    assert error.value.code == "nonfinite_result"
    with pytest.raises(AffineError, match=r"compose\.tx"):
        Affine.translation(maximum, 0).compose(Affine.translation(maximum, 0))
    for invalid in (math.inf, math.nan, True):
        with pytest.raises((TypeError, ValueError)):
            Affine.translation(invalid, 0)


def test_matrix_mix_and_component_angle_midpoint_differ() -> None:
    start = Affine.rotation_degrees(0)
    end = Affine.rotation_degrees(180)
    midpoint = start.mix(end, 0.5)
    assert midpoint.apply_vector(1, 0) == pytest.approx((0, 0), abs=1e-15)
    assert Affine.components(angle_radians=math.pi / 2).apply_vector(1, 0) == pytest.approx((0, 1))
    with pytest.raises(ValueError):
        start.mix(end, 1.1)
