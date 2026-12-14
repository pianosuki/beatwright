"""Check clipping and taper analytically at the projected endpoints."""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass, replace

import pytest

from beatwright.targets.osu.beams import BeamProjector
from beatwright.targets.osu.visits import Collector, Feature


@dataclass(frozen=True)
class _Camera:
    eye: tuple[float, float, float] = (0.0, 0.0, 0.0)
    right: tuple[float, float, float] = (1.0, 0.0, 0.0)
    vertical: tuple[float, float, float] = (0.0, 1.0, 0.0)
    forward: tuple[float, float, float] = (0.0, 0.0, 1.0)
    near: float = 0.25
    focal: float = 100.0
    orthographic: bool = False


def test_perspective_width_is_interpolated_in_reciprocal_depth() -> None:
    lines = BeamProjector(texture=7, canvas=(200, 100), reference_scale=100)
    # x goes from -100 to +100. Clip at the midpoint. The new near
    # endpoint has inverse depth 0.625 and the far endpoint 0.25.
    start = (-2.0, 0.0, 1.0)
    end = (0.0, 0.0, 4.0)
    packed = lines.project(_Camera(), [(5, start, end, 8, 0.8), (8, end, start, 8, 0.4)], gain=0.5)
    a, b = (Feature(*r) for r in struct.iter_unpack("<II8d", packed))
    assert (a.key, a.texture, a.x, a.y, a.width, a.height) == (5, 7, 50, 50, 100, 3.5)
    assert a.taper == pytest.approx(3 / 7)
    assert b.taper == -a.taper
    assert (a.opacity, b.opacity) == (0.4, 0.2)
    assert a.angle == 0 and abs(b.angle) == math.pi
    bank = Collector()
    bank.packed(0, packed)
    assert [r.key for r in bank.finish()] == [5, 8]


def test_beam_width_at_the_far_endpoint_is_independent_of_direction() -> None:
    camera = _Camera(focal=1.0, near=1e-9)
    lines = BeamProjector(texture=7, weights=(1e-9, 1.0), minimum=(0.01, 1e-9))
    near, far = (0.0, 0.0, 1e-9), (1e7, 0.0, 1e7)
    packed = lines.project(camera, [(0, near, far, 1, 1), (1, far, near, 1, 1)])
    a, b = (Feature(*r) for r in struct.iter_unpack("<II8d", packed))
    assert a.height == pytest.approx(0.50000005, abs=1e-12, rel=0)
    assert b.height == pytest.approx(a.height, abs=1e-12, rel=0)
    assert b.taper == pytest.approx(-a.taper, abs=1e-12, rel=0)


def test_nearly_parallel_beam_clips_at_the_canvas_edge_in_both_directions() -> None:
    lines = BeamProjector(texture=7, canvas=(200, 100), reference_scale=100)
    # The line moves less than one hundred-millionth of a pixel along x and
    # crosses x=0 at its midpoint.
    a, b = (-1.0 - 1e-12, -0.2, 1.0), (-1.0 + 1e-12, 0.2, 1.0)
    packed = lines.project(_Camera(), [(0, a, b, 1, 1), (1, b, a, 1, 1)])
    rows = [Feature(*r) for r in struct.iter_unpack("<II8d", packed)]
    assert [row.key for row in rows] == [0, 1]
    for row in rows:
        assert row.x == pytest.approx(0, abs=1e-8)
        assert row.y == pytest.approx(40, abs=0.01)
        assert row.width == pytest.approx(20, abs=0.01)


def test_near_plane_and_offscreen_rejection_preserve_feature_order() -> None:
    lines = BeamProjector(texture=3, canvas=(200, 200), reference_scale=100)
    packed = lines.project(
        _Camera(),
        [
            (1, (0.0, 0.0, -1.0), (1.0, 0.0, 0.2), 1, 1),
            (2, (2.0, 0.0, 1.0), (2.0, 0.0, 1.5), 1, 1),
            (3, (0.0, 0.0, 0.0), (0.0, 0.0, 2.0), 1, 1),
            (4, (0.0, 0.0, 0.0), (0.1, 0.0, 1.0), 1, 1),
            (5, (0.0, 0.0, 0.0), (0.125, 0.25, 1.0), 1, 1),
            (6, (0.0, 0.0, 0.0), (-0.125, 0.25, 1.0), 1, 1),
            (7, (0.0, 0.0, 0.0), (-0.125, 0.25, 1.0), 1, 0),
            (8, (0.1, 0.0, 0.0), (0.0, 0.0, 0.5), 1, 1),
        ],
    )
    (v,) = list(struct.iter_unpack("<II8d", packed))
    assert v[0] == 8
    assert v[3:7] == pytest.approx((110, 100, 20, 3))
    assert v[-1] == pytest.approx(1 / 3)


def test_orthographic_hairline_keeps_weight_and_fades_instead() -> None:
    lines = BeamProjector(texture=1, reference_scale=100, minimum=(1, 2), overlap=(1.5, 0.5))
    row = lines.project(
        _Camera(orthographic=True), [(9, (0.0, 0.0, 1.0), (0.0, 1.0, 200.0), 1.0, 1.0)]
    )
    v = Feature(*struct.unpack("<II8d", row))
    assert (v.width, v.height, v.angle, v.opacity, v.taper) == (100.5, 2, -math.pi / 2, 0.5, 0.0)


def test_invalid_projection_is_rejected_before_collection() -> None:
    lines = BeamProjector(texture=3)
    with pytest.raises(ValueError, match="camera"):
        replace(lines, weights=(2.0, 1.0)).project(_Camera(), [])
    with pytest.raises(ValueError, match="endpoints"):
        lines.project(_Camera(), [(1, (math.nan, 0.0, 1.0), (1.0, 0.0, 1.0), 1.0, 1.0)])
    with pytest.raises(ValueError, match="32768"):
        lines.project(_Camera(), [(1, (0.0, 0.0, 1.0), (1.0, 0.0, 1.0), 1.0, 1.0)] * 32769)


@pytest.mark.parametrize("offset", [0.0, 1e-11])
def test_clip_extreme_projection_without_losing_both_sides(offset: float) -> None:
    camera = replace(_Camera(), near=1e-9, focal=1000)
    projector = BeamProjector(texture=2, canvas=(200, 100), weights=(1, 1))
    a, b = (-1e7, offset, 1e-9), (1e7, offset, 1e-9)
    data = projector.project(camera, [(0, a, b, 1, 1), (1, b, a, 1, 1)])
    first, second = (Feature(*args) for args in struct.iter_unpack("<II8d", data))
    for row in (first, second):
        assert row.x == pytest.approx(100)
        assert row.y == pytest.approx(50 - offset * 1e12)
        assert row.width == pytest.approx(200)
    data = projector.project(camera, [(2, a, (1e7, 1e7, 1e-9), 1, 1)])
    assert not data
