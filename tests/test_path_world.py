"""Native world groups, depth visibility, independent layers and texture marks."""

from __future__ import annotations

from dataclasses import dataclass, replace
from fractions import Fraction
from typing import TYPE_CHECKING

import pytest

from beatwright.author import Canvas, at_ms
from beatwright.author.paths import (
    DrawPaths,
    PathClip,
    PathFrame,
    PathLimits,
    WaterPlane,
    WorldBatch,
    capture_paths,
)

if TYPE_CHECKING:
    from beatwright.compiler.path_paint import Point3


@dataclass(frozen=True)
class Lens:
    eye: Point3 = (0.0, 0.0, 0.0)
    right: Point3 = (1.0, 0.0, 0.0)
    vertical: Point3 = (0.0, 1.0, 0.0)
    forward: Point3 = (0.0, 0.0, 1.0)
    focal: float = 20.0
    near: float = 1.0
    orthographic: bool = False


VIEW = Lens()
LIMITS = PathLimits()
WALL = ((-4.0, -4.0, 20.0), (4.0, -4.0, 20.0), (4.0, 4.0, 20.0), (-4.0, 4.0, 20.0))
MID = 10 * 32 + 16


def record(draw: DrawPaths, limits: PathLimits = LIMITS) -> PathClip:
    return capture_paths(
        draw, canvas=Canvas(32, 20), during=(at_ms(0), at_ms(1)), fps=60, limits=limits
    )


def stage(batch: WorldBatch) -> None:
    batch.line((-32, 0, 40), (32, 0, 40), 4)
    batch.star((0, 0, 80), 1)
    batch.quad(WALL, level=0.2)
    batch.point((0, 1, 10), 0.5, halo=1)


def shot(t: Fraction, frame: PathFrame) -> None:
    frame.world("front", VIEW, stage)


def test_faces_hide_rear_lines_and_halos_even_when_authored_last() -> None:
    clip = record(shot)
    assert clip.inspect(0).ids == ("front",)
    assert clip.inspect(0).vertices == 8
    data = clip.render(0, width=32)
    assert data[MID] == 51
    assert data[MID - 7] == 255
    assert data[MID - 64] == 255
    assert data[MID - 4] == 51
    assert data[MID + 4] == 255
    assert clip.with_paths(0, shot) is clip
    assert len(clip.render(0, width=64)) == 64 * 40


def test_nearer_wall_wins_across_draw_orders_and_a_cut_quad() -> None:
    def render(reverse: bool) -> bytes:
        def draw(w: WorldBatch) -> None:
            panels = [
                (WALL, 0.8),
                (((-2.0, -2.0, 10.0), (2.0, -2.0, 10.0), (2.0, 2.0, 10.0), (-2.0, 2.0, 10.0)), 0.4),
            ]
            for points, level in panels[:: (-1 if reverse else 1)]:
                w.quad(points, level=level)
            w.quad(((0, -1, -1), (1, -1, 5), (1, 1, 5), (0, 1, -1)), level=1)

        return record(lambda t, f: f.world("cut", VIEW, draw)).render(0, width=32)

    forward = render(False)
    assert forward == render(True)
    assert forward[MID] == 102
    assert forward[MID + 5] == 255


def test_layer_and_stamp_keep_the_brighter_ink_and_remain_editable() -> None:
    def draw(t: Fraction, f: PathFrame) -> None:
        f.disk("lamp", 16, 10, 1, opacity=0.8)
        f.overlay("stage", shot)
        f.stamp("text", bytes([10, 255, 64, 0]), left=16, top=10, width=2, height=2)

    clip = record(draw)
    data = clip.render(0, width=32)
    assert data[MID : MID + 2] == bytes([204, 255])
    assert data[MID + 32 : MID + 34] == bytes([102, 51])
    assert clip.inspect(0).ids == ("lamp", "stage", "text")
    assert clip.inspect(0).vertices == 10
    edit = clip.with_paths(
        0, lambda t, f: f.stamp("text", b"\x00", left=0, top=0, width=1, height=1)
    )
    assert edit.render(0, width=32)[MID + 1] == 102
    with pytest.raises(ValueError, match="nested"):
        record(lambda t, f: f.overlay("first", draw))


def test_world_bloom_does_not_spread_a_later_light() -> None:
    def sample(late: bool) -> bytes:
        def paint(w: WorldBatch) -> None:
            if late:
                w.bloom(1)
            w.point((0, 0, 20), 2)
            if not late:
                w.bloom(1)

        return record(lambda t, f: f.world("glow", VIEW, paint)).render(0, width=32)

    assert sample(True)[MID + 4] == 0
    assert sample(False)[MID + 4] > 0


def test_water_mirrors_the_lens_and_has_a_stable_horizon() -> None:
    def water(t: Fraction, frame: PathFrame) -> None:
        frame.world("water", VIEW, lambda w: w.point((0, 1, 10), 4), water=WaterPlane(-2, 1.23))

    clip = record(water)
    first = clip.render(0, width=32)
    assert first == clip.render(0, width=32)
    assert not any(first[: 11 * 32])
    assert any(first[11 * 32 :])
    assert len(clip.render(0, width=17)) == 17 * 11
    with pytest.raises(ValueError, match="work"):
        record(water, PathLimits(max_work=1000)).render(0, width=32)


def test_ink_can_be_drawn_in_a_single_unoccluded_batch() -> None:
    def lines(w: WorldBatch) -> None:
        w.line((-1, 0, -2), (0, 0, 10), 1)
        w.line((0, 5, -1), (0, 7, 0), 1)

    clip = record(lambda t, f: f.world("wire", VIEW, lines, depth=False))
    data = clip.render(0, width=32)
    assert data[MID] == 255
    assert data[0] == 0
    assert not any(data[MID + 1 : MID + 16])
    with pytest.raises(ValueError, match="depth testing"):
        record(lambda t, f: f.world("bad", VIEW, stage, depth=False))


def test_failed_world_draws_are_atomic_and_limited() -> None:
    with pytest.raises(ValueError, match="vertex limit"):
        record(shot, PathLimits(max_vertices=7))
    with pytest.raises(ValueError, match="byte limit"):
        record(shot, PathLimits(max_bytes=record(shot).nbytes - 1))
    with pytest.raises(ValueError, match="work"):
        record(shot, PathLimits(max_work=1279)).render(0, width=32)
    with pytest.raises(ValueError, match="max_vertices"):
        PathLimits(max_vertices=131_073)
    with pytest.raises(ValueError, match="byte per pixel"):
        record(lambda t, f: f.stamp("bad", b"1", left=1, top=1, width=2, height=1))

    def test_view(view: Lens) -> None:
        with pytest.raises(ValueError):
            record(lambda t, f: f.world("bad", view, stage))

    for view in (
        replace(VIEW, near=0),
        replace(VIEW, right=VIEW.forward),
        replace(VIEW, orthographic=True),
    ):
        test_view(view)

    def abort(w: WorldBatch) -> None:
        w.quad(WALL)
        w.line((0, 0, 1), (0, 0, float("nan")), 1)

    def fallback(t: Fraction, f: PathFrame) -> None:
        with pytest.raises(ValueError, match="finite"):
            f.world("bad", VIEW, abort)
        shot(t, f)

    assert record(fallback).sha256 == record(shot).sha256


def test_packed_world_segments_are_identical_and_reject_whole_bad_batches() -> None:
    from struct import pack

    def plain(batch: WorldBatch) -> None:
        batch.line((-7, 2, 18), (9, 0, 34), 1.5, opacity=0.7)
        batch.line((1, 0, 3), (-6, 2, 41), 1, opacity=0.5)

    first = pack("<8d", -7, 2, 18, 9, 0, 34, 1.5, 0.7)
    second = pack("<8d", 1, 0, 3, -6, 2, 41, 1, 0.5)

    def packed(batch: WorldBatch) -> None:
        batch.segments(b"")
        with pytest.raises(ValueError, match="eight"):
            batch.segments(first + b"$")
        for index, value in [(0, float("inf")), (1, 1e8), (6, -1), (7, 1.1), (7, float("nan"))]:
            bad = second[: 8 * index] + pack("<d", value) + second[8 * (index + 1) :]
            with pytest.raises(ValueError, match="segment 1"):
                batch.segments(first + bad)
        batch.segments(first + second)

    clip = record(lambda t, f: f.world("wire", VIEW, plain))
    other = record(lambda t, f: f.world("wire", VIEW, packed))
    assert other.sha256 == clip.sha256
    assert other.render(0, width=64) == clip.render(0, width=64)
    with pytest.raises(ValueError, match="vertex limit"):
        record(
            lambda t, f: f.world("wire", VIEW, lambda w: w.segments(first + second)),
            PathLimits(max_vertices=3),
        )


def test_parent_run_limit_is_rechecked_after_an_overlay_callback() -> None:
    def draw(t: Fraction, frame: PathFrame) -> None:
        def add_parent_ink(time: Fraction, child: PathFrame) -> None:
            for _ in range(16_384):
                frame.disk("spark", 12, 8, 1)

        frame.overlay("title", add_parent_ink)

    with pytest.raises(ValueError, match="16384 runs"):
        record(draw)


def test_dense_mask_keeps_a_logical_pixel_at_high_resolution() -> None:
    """The stamp covers one canvas unit at both output sizes."""
    mask = bytes(range(1, 10))

    def draw(t: Fraction, frame: PathFrame) -> None:
        frame.stamp("type", mask, left=16, top=10, width=1, height=1, density=3)
        frame.disk("dot", 1, 1, 0.25)

    clip = record(draw)
    assert clip.render(0, width=32)[MID] == 5
    pixels = clip.render(0, width=96)
    assert bytes(pixels[y * 96 + x] for y in range(30, 33) for x in range(48, 51)) == mask
    assert pixels[31 * 96 + 47] == pixels[31 * 96 + 51] == 0
    assert pixels[4 * 96 + 4] == 255
    assert pixels[3 * 96 + 3] == 0
    assert clip.inspect(0).ids == ("type", "dot")
    assert clip.with_paths(0, draw).render(0, width=96) == pixels


@pytest.mark.parametrize("density", [0, -1, 17, True, 1.5])
def test_stamp_density_is_bounded(density: int) -> None:
    """Reject an invalid ratio before consuming any pixels."""
    with pytest.raises(ValueError, match="density"):
        record(lambda t, f: f.stamp("mark", b"", left=0, top=0, width=1, height=1, density=density))


def test_dense_stamp_requires_all_rows_inside_the_physical_limit() -> None:
    with pytest.raises(ValueError, match="width"):
        record(lambda t, f: f.stamp("large", b"", left=0, top=0, width=8193, height=1, density=2))
    with pytest.raises(ValueError, match="per pixel"):
        record(lambda t, f: f.stamp("short", bytes(3), left=0, top=0, width=1, height=1, density=2))
