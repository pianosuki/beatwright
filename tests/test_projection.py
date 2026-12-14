"""Exercise both native camera outputs without requiring a geometry package."""

from collections.abc import Iterator
from concurrent.futures import CancelledError
from dataclasses import dataclass, replace
from fractions import Fraction
from itertools import repeat
from math import inf, nan, nextafter
from types import ModuleType

import pytest

from beatwright.author import Canvas, at_ms
from beatwright.author.paths import (
    PathCancellation,
    PathClip,
    PathFrame,
    PathLimits,
    WorldStroke,
    capture_paths,
)
from beatwright.author.spatial import project_edges

type Point = tuple[float, float, float]


@dataclass(frozen=True)
class Lens:
    eye: Point = (0, 0, 0)
    right: Point = (1, 0, 0)
    vertical: Point = (0, 1, 0)
    forward: Point = (0, 0, 1)
    near: float = 1.0
    focal: float = 8.0
    orthographic: bool = False


@dataclass(frozen=True)
class Path:
    points: tuple[Point, ...]
    closed: bool = False


DEFAULT_LIMITS = PathLimits()
LENS = Lens()
CANVAS = Canvas(32, 24)
DURING = at_ms(0), at_ms(1)
LINE = WorldStroke("rim", ((-1.0, 0.0, 2.0), (1.0, 0.0, 2.0)), width=0.5)
CROSSING = ((-1.0, 0.0, 2.0), (0.0, 0.0, 0.0), (1.0, 0.0, 2.0))


def capture(*strokes: WorldStroke, limits: PathLimits = DEFAULT_LIMITS) -> PathClip:
    def draw(t: Fraction, frame: PathFrame) -> None:
        frame.project(LENS, strokes)

    return capture_paths(draw, canvas=CANVAS, during=DURING, fps=1, limits=limits)


def test_hidden_edges_and_empty_paths_preserve_source_indices() -> None:
    behind = ((1.0, 1.0, 0.0), (2.0, 2.0, 0.0))
    path = Path((*behind, (4.0, 0.0, 2.0), (6.0, 0.0, 2.0)), closed=True)
    edges = project_edges(LENS, [Path(()), Path(behind), Path(((0.0, 0.0, 2.0),)), path])
    assert edges == (
        (3, 1, (24.0, 8.0, 1.0, 8.0), (16.0, 0.0, 2.0, 4.0)),
        (3, 2, (16.0, 0.0, 2.0, 4.0), (24.0, 0.0, 2.0, 4.0)),
        (3, 3, (24.0, 0.0, 2.0, 4.0), (28.0, 4.0, 1.0, 8.0)),
    )
    assert len(project_edges(LENS, [Path(LINE.points, closed=True)])) == 1


def test_exact_near_plane_and_clipped_endpoints_stay_separate() -> None:
    below = nextafter(1.0, 0.0)
    points = ((-2.0, 0.0, below), (0.0, 0.0, 1.0), (1.0, 1.0, below))
    edges = project_edges(LENS, [Path(points)])
    assert len(edges) == 2
    assert all(e[2][2:] == e[3][2:] == (1.0, 8.0) for e in edges)
    other = replace(LINE, points=CROSSING)
    clip = capture(other)
    assert clip.inspect(0).ids == ("rim", "rim")
    assert clip.inspect(0).vertices == 4
    assert not clip.render(0, width=32)[12 * 32 + 16]


def test_rolled_camera_and_orthographic_width_use_resolved_axes() -> None:
    lens = replace(LENS, eye=(1, 2, 3), right=(0, 1, 0), vertical=(-1, 0, 0), orthographic=True)
    assert project_edges(lens, [Path(((3, 6, 5), (2, 3, 13)))]) == (
        (0, 0, (32.0, -16.0, 2.0, 8.0), (8.0, -8.0, 10.0, 8.0)),
    )


def test_camera_packet_matches_wireframe_for_clipped_and_closed_paths() -> None:
    strokes = (
        replace(LINE, name="rails/0", points=CROSSING),
        replace(LINE, name="rails/1", points=(*LINE.points, (0.0, 1.0, 3.0)), closed=True),
    )

    def expected(t: Fraction, frame: PathFrame) -> None:
        frame.wireframe("rails", project_edges(LENS, strokes), width=LINE.width)

    reference = capture_paths(expected, canvas=CANVAS, during=DURING, fps=1)
    assert reference.sha256 == capture(*strokes).sha256


def test_gap_uses_original_opacity_indices_and_retains_the_closing_edge() -> None:
    stroke = WorldStroke(
        "tile",
        ((1.0, 1.0, 1.0), (0.0, 1.0, 1.0), (-1.0, 1.0, 1.0)),
        width=0.25,
        closed=True,
        opacity=(0.0, None, 0.75),
    )
    clip = capture(stroke)
    assert clip.inspect(0).ids == ("tile", "tile")

    def expected(t: Fraction, frame: PathFrame) -> None:
        frame.stroke("tile", [(24, 4, 2), (16, 4, 2)], opacity=0.0)
        frame.stroke("tile", [(8, 4, 2), (24, 4, 2)], opacity=0.75)

    assert clip.sha256 == capture_paths(expected, canvas=CANVAS, during=DURING, fps=1).sha256


def test_scale_and_width_bounds_match_hand_placed_stroke() -> None:
    def draw(t: Fraction, frame: PathFrame) -> None:
        if t == 0:
            frame.project(
                LENS,
                [
                    WorldStroke(
                        "rail",
                        ((-1.0, 1.0, 1.0), (0.0, 0.0, 2.0), (2.0, -2.0, 8.0)),
                        width=2,
                        opacity=(0.4, 0.9),
                    )
                ],
                scale=0.5,
                reference_scale=4,
                width_bounds=(0.5, 1.5),
                response="bright",
            )
        else:
            frame.stroke(
                "rail",
                [(12, 8, 1.5), (16, 12, 1.0), (17, 13, 0.5)],
                opacity=(0.4, 0.9),
                response="bright",
            )

    clip = capture_paths(draw, canvas=CANVAS, during=(at_ms(0), at_ms(21)), fps=50)
    assert clip.inspect(0).sha256 == clip.inspect(20).sha256


def test_batch_failure_cannot_leave_a_partial_run() -> None:
    def recover(t: Fraction, frame: PathFrame) -> None:
        frame.disk("before", 1, 1, 1)
        with pytest.raises(ValueError, match="byte limit"):
            frame.project(LENS, [LINE, LINE])
        frame.disk("after", 1, 1, 1)

    limits = PathLimits(max_bytes=140)
    clip = capture_paths(recover, canvas=CANVAS, during=DURING, fps=1, limits=limits)
    assert clip.inspect(0).ids == ("before", "after")
    assert clip.inspect(0).vertices == 2


def test_input_and_output_limits_are_independent() -> None:
    with pytest.raises(ValueError, match="vertex limit"):
        capture(replace(LINE, points=CROSSING), limits=PathLimits(max_vertices=3))
    with pytest.raises(ValueError, match="16384 paths"):
        project_edges(LENS, repeat(Path(())))
    with pytest.raises(ValueError, match="65536 world"):
        project_edges(LENS, [Path(((0.0, 0.0, 0.0),) * 65537)])
    assert (
        capture(replace(LINE, points=((0.0, 0.0, 0.0),) * 100), limits=PathLimits(max_vertices=1))
        .inspect(0)
        .ids
        == ()
    )


def test_cancellation_stops_the_source_before_the_following_path() -> None:
    token = PathCancellation()

    def paths() -> Iterator[WorldStroke]:
        yield LINE
        token.cancel()
        yield LINE
        pytest.fail("the cancelled generator was resumed")

    with pytest.raises(CancelledError):
        project_edges(LENS, paths(), cancel=token)
    with pytest.raises(CancelledError):
        project_edges(LENS, (), cancel=token)


@pytest.mark.parametrize(
    "lens", [replace(LENS, focal=nan), replace(LENS, near=0.0), replace(LENS, eye=(inf, 1, 2))]
)
def test_invalid_cameras_fail_before_returning_any_edges(lens: Lens) -> None:
    with pytest.raises(ValueError, match="camera"):
        project_edges(lens, [LINE])


def test_missing_camera_axes_explain_the_compatibility_route() -> None:
    with pytest.raises(TypeError, match=r"camera\.edges"):
        project_edges(object(), [LINE])  # type: ignore[arg-type]


def test_invalid_data_on_hidden_edges_is_still_checked() -> None:
    hidden = replace(LINE, points=((1.0, 0.0, 0.0), (0.0, 0.0, 0.0)))
    for alpha in ((1.0, 1.0), (nan,), (-1.0,), (1.1,), (True,)):
        with pytest.raises(ValueError, match="opacit"):
            capture(replace(hidden, opacity=alpha))
    with pytest.raises(ValueError, match="Nonfinite"):
        capture(replace(hidden, points=((nan, 0.0, 0.0),)))
    with pytest.raises(ValueError, match="coordinates"):
        capture(replace(hidden, points=((1e8, 0.0, 1.0), (0.0, 0.0, 1.0))))


def test_coincident_cuts_keep_a_break_for_the_hidden_world_vertex() -> None:
    line = replace(LINE, points=((2.0, 0.0, 2.0), (2.0, 0.0, 0.0), (2.0, 0.0, 3.0)))
    left, right = project_edges(LENS, (line,))
    assert left[3] == right[2]
    assert capture(line).inspect(0).ids == ("rim", "rim")


def test_reversing_an_extreme_depth_crossing_preserves_the_cut() -> None:
    a, b = (1.0, 0.0, -1e308), (3.0, 0.0, 1e308)
    start, end = project_edges(LENS, (Path((a, b, a)),))
    assert start[2] == end[3] == (16.0, 0.0, 1.0, 8.0)


def test_pre_cancelled_projection_does_not_touch_the_camera() -> None:
    signal = PathCancellation()
    signal.cancel()
    with pytest.raises(CancelledError):
        project_edges(object(), (), cancel=signal)  # type: ignore[arg-type]


def test_projection_settings_fail_before_consuming_the_source() -> None:
    def draw(t: Fraction, frame: PathFrame) -> None:
        def source() -> Iterator[WorldStroke]:
            pytest.fail("invalid settings consumed the source")
            yield LINE

        for low, high in ((1, 0), (nan, 1), (0, 0), (-1, 2), (0, inf)):
            with pytest.raises(ValueError, match="bounds"):
                frame.project(LENS, source(), width_bounds=(low, high))
        for invalid in (0.0, -1.0, inf, nan):
            with pytest.raises(ValueError, match="scales"):
                frame.project(LENS, source(), scale=invalid)
            with pytest.raises(ValueError, match="scales"):
                frame.project(LENS, source(), reference_scale=invalid)

    capture_paths(draw, canvas=CANVAS, during=DURING, fps=1)


def test_one_projector_per_frame_even_when_glows_split_the_batch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from beatwright.compiler import path_paint

    lookups = 0
    module = path_paint.native_module()

    def select() -> ModuleType:
        nonlocal lookups
        lookups += 1
        return module

    def draw(t: Fraction, frame: PathFrame) -> None:
        frame.project(LENS, [LINE])
        frame.glow("light", 16, 12, 6)
        frame.project(LENS, [LINE])

    monkeypatch.setattr(path_paint, "native_module", select)
    clip = capture_paths(draw, canvas=CANVAS, during=(at_ms(0), at_ms(100)), fps=20)
    assert lookups == 2
    assert clip.inspect(0).ids == ("rim", "light", "rim")
    assert clip.with_frame(0, draw) is clip
    assert lookups == 3


def test_repeated_path_names_still_reject_untrusted_text() -> None:
    def draw(t: Fraction, frame: PathFrame) -> None:
        for name in ("valid", "star/é", "é" * 128):
            frame.disk(name, 0, 0, 1)
        for bad in (" valid", "valid\x7f", "é" * 129, "\ud800"):
            with pytest.raises(ValueError):
                frame.disk(bad, 0, 0, 1)

    clip = capture_paths(draw, canvas=CANVAS, during=(at_ms(0), at_ms(100)), fps=20)
    assert clip.inspect(50).ids == ("valid", "star/é", "é" * 128)


def test_projected_gain_preserves_alpha_validation_and_style_order() -> None:
    def draw(t: Fraction, frame: PathFrame) -> None:
        if t == 0:
            frame.project(LENS, [replace(LINE, gain=1.4, opacity=(0.9,))], response="bright")
        else:
            frame.stroke(
                "rim", [(12, 12, 2), (20, 12, 2)], opacity=0.9, gain=1.4, response="bright"
            )

    clip = capture_paths(draw, canvas=CANVAS, during=(at_ms(0), at_ms(21)), fps=50)
    assert clip.inspect(0).sha256 == clip.inspect(20).sha256
    with pytest.raises(ValueError, match="gain"):
        replace(LINE, gain=1.9)
    with pytest.raises(ValueError, match="bright"):
        capture(replace(LINE, gain=1.3))
    with pytest.raises(ValueError, match="opacity"):
        capture(replace(LINE, opacity=(1.2,)))


def test_small_near_plane_weight_survives_large_depth_ratio() -> None:
    distant, close = (1e20, 0.0, -1e20), (0.0, 0.0, 2.0)
    out, back = project_edges(LENS, (Path((distant, close, distant)),))
    assert out[2] == back[3] == (8.0, 0.0, 1.0, 8.0)


@pytest.mark.parametrize("orthographic", [False, True])
@pytest.mark.parametrize("pieces", [1, 4])
def test_packed_wire_capture_preserves_visible_runs_and_adaptive_clock(
    orthographic: bool, pieces: int
) -> None:
    """Cross the lens, lose an edge and return without joining separate visits."""
    from math import cos, sin

    from beatwright.author import Fidelity
    from beatwright.author.spatial import WorldProjection, sample_wireframe

    def pose(ms: Fraction) -> tuple[Lens, tuple[Path, ...]]:
        theta = float(ms) / 9
        lens = replace(LENS, orthographic=orthographic, eye=(0, 0, 0.2 * sin(theta)))
        depth = 1 + 0.8 * cos(theta)
        return lens, (
            Path(()),
            Path(CROSSING, closed=True),
            Path(((1, 0, depth), (0, 1, depth), (1, 0, depth))),
            Path(((0, 0, 3), (0, 0, 3))),
            Path(((2, sin(theta), 3), (cos(theta), 0, 2))),
        )

    projection = WorldProjection(pose)
    assert projection(Fraction(0)) == project_edges(*pose(Fraction(0)))

    def record(packed: bool) -> object:
        return sample_wireframe(
            canvas=CANVAS,
            during=(at_ms(0), at_ms(72)),
            project=projection if packed else lambda ms: projection(ms),
            width=0.37,
            step_ms=27,
            pieces=pieces,
            adaptive_px=0.075,
            fidelity=Fidelity(anchors=(at_ms(Fraction(53, 2)),)),
        )

    assert record(True) == record(False)


def test_packed_capture_rejects_excess_pieces_and_checks_cancellation() -> None:
    """Keep the probe, item, cancellation and capture limits independent."""
    from beatwright.author.spatial import WorldProjection, sample_wireframe

    token = PathCancellation()
    calls = 0

    def pose(ms: Fraction) -> tuple[Lens, tuple[Path, ...]]:
        nonlocal calls
        calls += 1
        return LENS, (Path(((-1, 0, 2), (0, 1, 2), (1, 0, 2))),)

    projection = WorldProjection(pose, cancel=token)
    with pytest.raises(ValueError, match="16384 images"):
        sample_wireframe(canvas=CANVAS, during=DURING, project=projection, width=2, pieces=8193)
    with pytest.raises(ValueError, match="max_poses=3"):
        sample_wireframe(canvas=CANVAS, during=DURING, project=projection, width=2, max_poses=3)
    token.cancel()
    before = calls
    with pytest.raises(CancelledError):
        sample_wireframe(canvas=CANVAS, during=DURING, project=projection, width=2)
    with pytest.raises(CancelledError):
        projection(Fraction(0))
    assert calls == before


def test_camera_callback_can_still_filter_screen_edges() -> None:
    """An author override must see every probe on the ordinary path."""
    from typing import Self

    from beatwright.author.spatial import ScreenEdge, WorldProjection, sample_wireframe

    class FirstEdge(WorldProjection):
        def __call__(self: Self, ms: Fraction) -> tuple[ScreenEdge, ...]:
            return super().__call__(ms)[:1]

    result = sample_wireframe(
        canvas=CANVAS,
        during=DURING,
        width=0.8,
        project=FirstEdge(lambda _: (LENS, (Path(((-1, 0, 2), (0, 1, 2), (1, 0, 2))),))),
    )
    assert len(result.images("one", pixel="sha256:" + "0" * 64)) == 1
