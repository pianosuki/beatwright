"""A second camera exposed through moving, ordered polygon masks."""

from __future__ import annotations

from fractions import Fraction

import pytest

from beatwright.author import Canvas, at_ms
from beatwright.author.paths import (
    DrawPaths,
    PathClip,
    PathExposure,
    PathFrame,
    PathLimits,
    PathMask,
    capture_paths,
)

SCREEN = ((0.0, 0.0), (8.0, 0.0), (8.0, 6.0), (0.0, 6.0))
OUTER = PathMask(((1.0, 1.0), (7.0, 1.0), (7.0, 5.0), (1.0, 5.0)), inverted=True)
INNER = PathMask(((2.5, 1.0), (5.5, 1.0), (5.5, 5.0), (2.5, 5.0)))
DEFAULT = PathLimits()


def record(draw: DrawPaths, limits: PathLimits = DEFAULT) -> PathClip:
    return capture_paths(
        draw, canvas=Canvas(8, 6), during=(at_ms(50), at_ms(51)), fps=60, limits=limits
    )


def rear(t: Fraction, f: PathFrame) -> None:
    assert f.time == t == 50
    f.face("sky", SCREEN, level=0.25)


def threshold(t: Fraction, f: PathFrame) -> None:
    f.window("glass", rear, masks=(OUTER, INNER))


def test_window_uses_one_child_at_the_same_time_for_both_masks() -> None:
    calls = []

    def draw(t: Fraction, f: PathFrame) -> None:
        f.face("wall", SCREEN, level=0.5)

        def view(now: Fraction, v: PathFrame) -> None:
            calls.append(now)
            rear(now, v)

        f.window("glass", view, masks=(OUTER, INNER))
        f.disk("pin", 4, 3, 0.5)

    clip = record(draw)
    assert calls == [50]
    detail = clip.inspect(50)
    assert detail.vertices == 17
    assert detail.ids == ("wall", "glass", "pin")
    pixels = clip.render(50, width=8)
    assert pixels[:8] == bytes([128] * 8)
    assert pixels[8:16] == bytes([128, 159, 191, 64, 64, 64, 191, 159])
    assert pixels[28] == 255
    assert pixels[-8:] == pixels[:8]
    assert clip.render(50, width=8, exposure=PathExposure(227, 24))[10:12] == bytes((75, 176))
    assert len(clip.render(50, width=16)) == 16 * 12


def test_window_edits_replace_one_unit_and_preserve_both_neighbors() -> None:
    def full(t: Fraction, f: PathFrame) -> None:
        f.disk("before", 1, 0, 0.5)
        threshold(t, f)
        f.disk("after", 5, 5, 0.5)

    original = record(full)
    assert original.with_paths(50, threshold) is original
    edit = original.with_paths(50, lambda t, f: f.window("glass", rear, masks=(INNER,)))
    assert original.inspect(50).vertices == edit.inspect(50).vertices + 4
    assert edit.inspect(50).ids == original.inspect(50).ids
    after = edit.render(50, width=8)
    assert after[1] == after[45] == 255
    assert after[10:12] == bytes((0, 64))
    with pytest.raises(ValueError, match="No matching"):
        original.with_paths(50, rear)


def test_child_and_masks_share_limits_and_render_as_one_transaction() -> None:
    with pytest.raises(ValueError, match="vertex limit"):
        record(threshold, PathLimits(max_vertices=11))
    with pytest.raises(ValueError, match="byte limit"):
        record(threshold, PathLimits(max_bytes=record(threshold).inspect(50).nbytes - 1))
    with pytest.raises(ValueError, match="work limit"):
        record(threshold, PathLimits(max_work=90)).render(50, width=8)
    with pytest.raises(ValueError, match="at least one"):
        record(lambda t, f: f.window("blank", rear, masks=()))
    with pytest.raises(ValueError, match="nested"):
        record(lambda t, f: f.window("outer", threshold, masks=(INNER,)))
    with pytest.raises(ValueError, match="corners"):
        PathMask(((1, 2), (1, 4)))
    with pytest.raises(ValueError, match="coordinates"):
        PathMask(((1, 2), (1, 4), (0, float("nan"))))

    def fail(t: Fraction, f: PathFrame) -> None:
        rear(t, f)
        raise RuntimeError("lost the camera")

    def fallback(t: Fraction, f: PathFrame) -> None:
        with pytest.raises(RuntimeError, match="camera"):
            f.window("glass", fail, masks=(OUTER,))
        f.disk("backup", 1, 2, 0.5)

    assert record(fallback).inspect(50).ids == ("backup",)
