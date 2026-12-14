"""The experimental native path API preserves musical time, paint order and gaps."""

from collections.abc import Iterator
from concurrent.futures import CancelledError
from fractions import Fraction
from itertools import repeat

import pytest

from beatwright.author import Canvas, at_ms, ms
from beatwright.author.paths import (
    PathCancellation,
    PathClip,
    PathFrame,
    PathLimits,
    Vertex,
    capture_paths,
)

CANVAS = Canvas(24, 12)
WINDOW = at_ms(0), at_ms(100)
RUN = ((1.0, 4.0, 3.0), (9.0, 4.0, 1.0))


def rails(t: Fraction, frame: PathFrame) -> None:
    frame.stroke("rail", RUN)
    frame.stroke("rail", ((14, 4, 1), (18, 4, 1), (21, 4, 3)), opacity=(0.0, 0.5))
    frame.disk("spark", 12, 10, 1.0, opacity=float(t / 100))


def clip() -> PathClip:
    return capture_paths(rails, canvas=CANVAS, during=WINDOW, fps=50)


def test_anchors_join_the_frame_clock_without_shifting_it() -> None:
    seen = []

    def record(t: Fraction, frame: PathFrame) -> None:
        seen.append(t)
        rails(t, frame)

    start = at_ms(5) + ms("1/3")
    end = at_ms(50)
    attack = at_ms(21) + ms("2/7")
    result = capture_paths(
        record,
        canvas=CANVAS,
        during=(start, end),
        fps=60,
        anchors=(end, at_ms(4), start, attack, attack),
    )
    assert seen == [Fraction(16, 3), Fraction(50, 3), Fraction(149, 7), Fraction(100, 3)]
    assert result.times == tuple(seen)
    assert result.inspect(22).time == attack.resolve()
    assert result.render(22, width=48) == result.render(attack.resolve(), width=48)
    assert len(result.render(49, width=48)) == 48 * 24
    for t in (5, 50):
        with pytest.raises(ValueError, match="outside"):
            result.render(t, width=24)
    with pytest.raises(TypeError):
        result.inspect(21.3)  # type: ignore[arg-type]


def test_gaps_per_edge_opacity_and_run_ids_survive_seek() -> None:
    c = clip()
    first = c.render(0, width=24)
    assert c.render(99, width=24) != first
    assert c.render(0, width=24) == first
    assert c.inspect(7).ids == ("rail", "rail", "spark")
    assert c.inspect(7).vertices == 6
    row = first[4 * 24 : 5 * 24]
    assert row[1] == 255 and row[9] == 255 and not any(row[10:18])
    assert 0 < row[20] < 255
    assert first[24 * 5 + 1] > first[24 * 5 + 9]
    assert c.nbytes == sum(c.inspect(t).nbytes for t in c.times)


def test_glow_brightens_earlier_ink_without_reordering() -> None:
    def draw(t: Fraction, frame: PathFrame) -> None:
        if t != 0:
            frame.glow("light", 8, 5, 6, opacity=0.5)
        frame.disk("moon", 8, 5, 3, opacity=0.5)
        if t == 0:
            frame.glow("light", 8, 5, 6, opacity=0.5)

    c = capture_paths(draw, canvas=CANVAS, during=WINDOW, fps=20)
    assert c.render(0, width=24)[128] == 191
    assert c.render(50, width=24)[128] == 128
    assert c.inspect(0).ids == ("moon", "light")


def test_edit_only_visits_one_sample_and_original_is_still_seekable() -> None:
    c = clip()
    original = c.render(40, width=24)
    seen = []

    def change(t: Fraction, frame: PathFrame) -> None:
        seen.append(t)
        frame.glow("shine", 4, 4, 3)

    updated = c.with_frame(40, change)
    assert seen == [40]
    assert updated.sha256 != c.sha256
    assert updated.render(40, width=24) != original == c.render(40, width=24)
    assert updated.render(60, width=24) == c.render(60, width=24)
    assert updated.with_frame(40, rails).sha256 == c.sha256
    assert updated.with_frame(40, change) is updated
    with pytest.raises(ValueError, match="exact"):
        c.with_frame(41, change)
    assert clip().sha256 == c.sha256
    assert (
        c.sha256 != capture_paths(rails, canvas=CANVAS, during=(at_ms(0), at_ms(99)), fps=50).sha256
    )


def test_failures_report_clock_and_never_return_an_incomplete_clip() -> None:
    def invalid(t: Fraction, frame: PathFrame) -> None:
        rails(t, frame)
        if t >= 11:
            frame.stroke("bad", RUN, opacity=[0.4, 0.3])

    with pytest.raises(ValueError, match="Extra edge opacity at bad") as error:
        capture_paths(invalid, canvas=CANVAS, during=WINDOW, fps=50)
    assert "20 ms" in error.value.__notes__[0]


def test_capture_stops_a_generator_at_the_vertex_budget() -> None:
    count = 0

    def vertices() -> Iterator[Vertex]:
        nonlocal count
        while True:
            count += 1
            yield (1, 1, 1)

    def draw(t: Fraction, frame: PathFrame) -> None:
        frame.stroke("coil", vertices())

    with pytest.raises(ValueError, match="vertex limit exceeded at coil"):
        capture_paths(draw, canvas=CANVAS, during=WINDOW, fps=50, limits=PathLimits(max_vertices=4))
    assert count == 5


def test_edits_and_capture_charge_clip_bytes_before_publication() -> None:
    maximum = clip().nbytes
    c = capture_paths(
        rails, canvas=CANVAS, during=WINDOW, fps=50, limits=PathLimits(max_bytes=maximum)
    )
    with pytest.raises(ValueError, match="byte limit"):
        capture_paths(
            rails, canvas=CANVAS, during=WINDOW, fps=50, limits=PathLimits(max_bytes=maximum - 1)
        )

    def more(t: Fraction, frame: PathFrame) -> None:
        rails(t, frame)
        frame.disk("extra", 1, 1, 1)

    with pytest.raises(ValueError, match="byte limit"):
        c.with_frame(20, more)
    assert c.nbytes == maximum


def test_frame_limits_include_additional_anchor_times() -> None:
    with pytest.raises(ValueError, match="including anchors"):
        capture_paths(
            rails,
            canvas=CANVAS,
            during=WINDOW,
            fps=20,
            anchors=(at_ms(1),),
            limits=PathLimits(max_frames=2),
        )
    with pytest.raises(ValueError, match="Too many"):
        capture_paths(
            rails,
            canvas=CANVAS,
            during=WINDOW,
            fps=20,
            anchors=repeat(at_ms(0)),
            limits=PathLimits(max_frames=2),
        )
    with pytest.raises(ValueError, match="frame limit"):
        capture_paths(rails, canvas=CANVAS, during=WINDOW, fps=50, limits=PathLimits(max_frames=2))


@pytest.mark.parametrize("invalid", [float("nan"), float("inf"), -1, True, 16385])
def test_invalid_sizes_are_rejected_while_authoring(invalid: float) -> None:
    with pytest.raises(ValueError, match="size"):
        clip().with_frame(20, lambda t, f: f.disk("d", 1, 2, invalid))


def test_malformed_strokes_cannot_pollute_the_next_run() -> None:
    def draw(t: Fraction, frame: PathFrame) -> None:
        with pytest.raises(ValueError, match="two vertices"):
            frame.stroke("solo", RUN[:1])
        with pytest.raises(ValueError, match="Missing"):
            frame.stroke("short", RUN, opacity=[])
        with pytest.raises(ValueError, match="opacity"):
            frame.stroke("bad", RUN, opacity=float("nan"))
        with pytest.raises(ValueError, match="UTF-8"):
            frame.disk("あ" * 86, 2, 3, 1)
        with pytest.raises(ValueError, match="identity"):
            frame.glow("ab\ncd", 3, 2, 4)
        rails(t, frame)

    assert clip().with_frame(0, draw).sha256 == clip().sha256


def test_cancelled_capture_or_render_never_publishes_a_partial_result() -> None:
    signal = PathCancellation()
    seen = []

    def draw(t: Fraction, frame: PathFrame) -> None:
        seen.append(t)
        rails(t, frame)
        signal.cancel()

    with pytest.raises(CancelledError):
        capture_paths(draw, canvas=CANVAS, during=WINDOW, fps=50, cancel=signal)
    assert seen == [0]
    c = clip()
    with pytest.raises(CancelledError):
        c.render(0, width=24, cancel=signal)
    assert any(c.render(0, width=24))


def test_native_errors_name_the_path_and_reject_excessive_output_sizes() -> None:
    c = capture_paths(rails, canvas=CANVAS, during=WINDOW, fps=50, limits=PathLimits(max_work=296))
    with pytest.raises(ValueError, match=r"work limit exceeded .*rail"):
        c.render(0, width=24)
    with pytest.raises(ValueError, match="output size"):
        clip().render(0, width=16384)


def test_wireframe_groups_shared_points_but_never_bridges_hidden_edges() -> None:
    a, b, c, d, e = ((float(x), 2.0, 1.0, 1.0) for x in (-10, -8, -6, 3, 6))

    def draw(t: Fraction, frame: PathFrame) -> None:
        frame.wireframe(
            "world", [(8, 1, a, b), (8, 2, b, c), (8, 4, c, d), (8, 5, c, b), (9, 0, d, e)], width=1
        )

    result = capture_paths(draw, canvas=CANVAS, during=WINDOW, fps=20)
    assert result.inspect(0).ids == ("world/8", "world/8", "world/8", "world/9")
    assert result.inspect(0).vertices == 9
    assert result.render(0, width=24)[4 * 24 + 2] == 255
    with pytest.raises(ValueError, match="duplicate"):
        result.with_frame(0, lambda t, f: f.wireframe("x", [(0, 0, a, b), (0, 0, b, c)], width=1))
    with pytest.raises(ValueError, match="vertex limit"):
        capture_paths(draw, canvas=CANVAS, during=WINDOW, fps=20, limits=PathLimits(max_vertices=8))


def test_video_frames_keep_global_phase_with_an_off_grid_window_and_anchors() -> None:
    result = capture_paths(
        rails, canvas=CANVAS, during=(at_ms(7), at_ms(50)), fps=60, anchors=(at_ms(9), at_ms(36))
    )
    assert len(result) == 5
    assert list(result.video_frames(width=24)) == [
        result.render(Fraction(i, 3), width=24) for i in (50, 100)
    ]


def test_editing_named_runs_retains_order_across_an_intervening_glow() -> None:
    def draw(t: Fraction, f: PathFrame) -> None:
        f.stroke("rail", RUN)
        f.glow("mist", 4, 4, 6, opacity=0.4)
        f.stroke("rail", RUN, opacity=0.25)

    def replacement(t: Fraction, f: PathFrame) -> None:
        f.stroke("rail", (*RUN, (10.0, 4.0, 2.0)), opacity=0.2)
        f.disk("rail", 12, 4, 2)

    def expected(t: Fraction, f: PathFrame) -> None:
        f.stroke("rail", (*RUN, (10.0, 4.0, 2.0)), opacity=0.2)
        f.glow("mist", 4, 4, 6, opacity=0.4)
        f.disk("rail", 12, 4, 2)

    c = capture_paths(draw, canvas=CANVAS, during=WINDOW, fps=50)
    edited = c.with_paths(0, replacement)
    assert edited.inspect(0).ids == ("rail", "mist", "rail")
    assert edited.inspect(0).vertices == 5
    assert edited.sha256 == c.with_frame(0, expected).sha256
    assert edited.render(0, width=24) == c.with_frame(0, expected).render(0, width=24)
    assert edited.inspect(20) == c.inspect(20)
    assert c.with_paths(0, lambda t, f: f.glow("mist", 4, 4, 6, opacity=0.4)) is c


def test_ambiguous_partial_edits_fail_without_retaining_changes() -> None:
    c = clip()

    def reverse(t: Fraction, f: PathFrame) -> None:
        f.disk("spark", 1, 1, 1)
        f.stroke("rail", RUN)
        f.stroke("rail", RUN)

    with pytest.raises(ValueError, match="paint order"):
        c.with_paths(0, reverse)
    with pytest.raises(ValueError, match="all runs"):
        c.with_paths(0, lambda t, f: f.stroke("rail", RUN))
    with pytest.raises(ValueError, match="No matching run"):
        c.with_paths(0, lambda t, f: f.stroke("new", RUN))
    with pytest.raises(ValueError, match="at least one"):
        c.with_paths(0, lambda t, f: None)
    assert c.sha256 == clip().sha256


def test_partial_edits_budget_the_reassembled_frame() -> None:
    def larger(t: Fraction, frame: PathFrame) -> None:
        frame.stroke("spark", RUN)

    for limits in (PathLimits(max_vertices=6), PathLimits(max_bytes=clip().nbytes)):
        c = capture_paths(rails, canvas=CANVAS, during=WINDOW, fps=50, limits=limits)
        with pytest.raises(ValueError, match="Edited path frame"):
            c.with_paths(0, larger)
        assert c.sha256 == clip().sha256


def test_strokes_are_linear_unless_the_author_chooses_bright() -> None:
    line = ((2, 4, 4), (8, 4, 4))

    def draw(t: Fraction, frame: PathFrame) -> None:
        if t == 0:
            frame.stroke("line", line, opacity=0.5)
        else:
            frame.stroke("line", line, opacity=0.5, response="bright")
        frame.disk("end", 12, 4, 1)

    result = capture_paths(draw, canvas=CANVAS, during=WINDOW, fps=20)
    for t, pixel in ((0, 128), (50, 156)):
        assert result.render(t, width=24)[4 * 24 + 5] == pixel
        assert result.inspect(t).ids == ("line", "end")
    with pytest.raises(ValueError, match="response"):
        result.with_frame(0, lambda t, f: f.stroke("line", line, response="bad"))  # type: ignore[arg-type]


def test_recovering_from_a_failed_wireframe_discards_every_partial_run() -> None:
    a, b, c = ((float(x), 2.0, 1.0, 1.0) for x in (-10, -8, -6))

    def original(t: Fraction, frame: PathFrame) -> None:
        frame.stroke("world/8", RUN)
        frame.disk("spark", 12, 4, 1)

    def move(t: Fraction, frame: PathFrame) -> None:
        frame.disk("spark", 17, 4, 1)

    def recover(t: Fraction, frame: PathFrame) -> None:
        with pytest.raises(ValueError, match="vertex limit"):
            frame.wireframe("world", [(8, 0, a, b), (9, 0, b, c)], width=1)
        move(t, frame)

    result = capture_paths(
        original, canvas=CANVAS, during=WINDOW, fps=20, limits=PathLimits(max_vertices=3)
    )
    assert result.with_paths(0, recover).sha256 == result.with_paths(0, move).sha256
