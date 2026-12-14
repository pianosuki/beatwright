"""Project stable wire edges into Beatwright's clock and canvas."""

from __future__ import annotations

import math
from collections.abc import Iterable
from fractions import Fraction
from typing import Literal

import pytest

from beatwright.author import Canvas, Curve, Fidelity, Image, Instant, Timeline, at_ms, rad
from beatwright.author.effects import evaluate
from beatwright.author.spatial import ScreenEdge, sample_wireframe, wireframe

CANVAS = Canvas(960, 540)
PIXEL = "sha256:" + "d" * 64
EDGE: ScreenEdge = (2, 4, (-40, 20, 2, 8), (40, 20, 8, 2))


def test_piece_width_uses_perspective_and_screen_orientation() -> None:
    lines = wireframe(
        "line",
        canvas=CANVAS,
        pixel=PIXEL,
        during=(at_ms(0), at_ms(80)),
        project=lambda t: [EDGE],
        width=2,
        pieces=2,
    )
    assert len(lines) == 2
    for line, x, thickness in zip(lines, (460, 500), (13, 7), strict=True):
        pose = line.transform
        assert isinstance(pose.position, Curve)
        assert isinstance(pose.scale, Curve)
        assert isinstance(pose.rotation, Curve)
        assert evaluate(pose.position, at_ms(0)) == (x, 250)
        assert evaluate(pose.scale, at_ms(40)) == (40 / line.width, thickness / line.height)
        assert evaluate(pose.rotation, at_ms(80)) == rad(0)


def test_visibility_cuts_have_independent_rotations_and_stable_order() -> None:
    seen: list[Fraction] = []

    def project(t: Fraction) -> Iterable[ScreenEdge]:
        seen.append(t)
        yield 3, 0, EDGE[2], EDGE[3]
        if t == 28:
            yield 2, 4, EDGE[2], EDGE[2]
        elif t != 40:
            yield EDGE
        if t == 100:
            yield 1, 9, EDGE[2], EDGE[3]

    fidelity = Fidelity(anchors=(at_ms(28), at_ms(40), at_ms(150)))
    lines = wireframe(
        "gap",
        canvas=CANVAS,
        pixel=PIXEL,
        during=(at_ms(0), at_ms(100)),
        step_ms=20,
        project=project,
        width=1,
        fidelity=fidelity,
    )
    assert seen == [0, 20, 28, 40, 60, 80, 100]
    assert all(isinstance(t, Fraction) for t in seen)
    assert [line.during for line in lines] == [
        (at_ms(0), at_ms(28)),
        (at_ms(60), at_ms(100)),
        (at_ms(0), at_ms(100)),
    ]
    assert all(line.fidelity == fidelity for line in lines)
    assert Timeline(CANVAS, lines).items == lines


def test_rotation_takes_the_short_way_across_pi() -> None:
    def cross(t: Fraction) -> Iterable[ScreenEdge]:
        yield 0, 0, (0, 0, 1, 1), (-10, 1 if t else -1, 1, 1)

    (line,) = wireframe(
        "seam",
        canvas=CANVAS,
        pixel=PIXEL,
        during=(at_ms(0), at_ms(40)),
        project=cross,
        width=1,
    )
    rotation = line.transform.rotation
    assert isinstance(rotation, Curve)
    assert evaluate(rotation, at_ms(20)) == rad(math.pi)


def test_exact_fractional_native_clock() -> None:
    seen: list[Fraction] = []

    def project(ms: Fraction) -> Iterable[ScreenEdge]:
        seen.append(ms)
        return [EDGE]

    lines = wireframe(
        "third",
        canvas=CANVAS,
        pixel=PIXEL,
        during=(at_ms("1/3"), at_ms(1)),
        project=project,
        width=1,
    )
    assert seen == [Fraction(1, 3), Fraction(1)]
    assert isinstance(lines[0], Image)


@pytest.mark.parametrize("rows", ([EDGE, EDGE], [(1, 0, (0.0, 0.0, 0.0, 1.0), EDGE[2])]))
def test_wireframe_rejects_duplicate_identities_and_bad_depth(rows: list[ScreenEdge]) -> None:
    with pytest.raises(ValueError, match=r"duplicate|depth"):
        wireframe(
            "bad",
            canvas=CANVAS,
            pixel=PIXEL,
            during=(at_ms(0), at_ms(80)),
            project=lambda t: rows,
            width=1,
        )


@pytest.mark.parametrize("method", ("split", "corridor"))
def test_native_fit_keeps_anchors_and_bounds_projected_corner_motion(
    method: Literal["split", "corridor"],
) -> None:
    def camera(t: Fraction) -> Iterable[ScreenEdge]:
        x = float(t) / 5
        theta = math.sin(x / 14) * 0.1
        yield 0, 0, (x, 0, 1, 1), (x + 30 * math.cos(theta), 30 * math.sin(theta), 2, 0.5)

    def project(budget: float) -> Image:
        (item,) = wireframe(
            "test",
            canvas=CANVAS,
            pixel=PIXEL,
            during=(at_ms(0), at_ms(300)),
            project=camera,
            width=2,
            step_ms=10,
            fit=method,
            fit_px=budget,
            fidelity=Fidelity(anchors=(at_ms(157),)),
        )
        return item

    exact, reduced = project(0), project(0.5)
    assert isinstance(reduced.transform.position, Curve)
    assert len(reduced.transform.position.segments) < 30
    for prop in (reduced.transform.position, reduced.transform.rotation, reduced.transform.scale):
        assert isinstance(prop, Curve)
        assert any(getattr(segment, "start", None) == at_ms(157) for segment in prop.segments)

    def corners(item: Image, t: int) -> list[complex]:
        pose = item.transform
        assert isinstance(pose.position, Curve)
        assert isinstance(pose.scale, Curve)
        assert isinstance(pose.rotation, Curve)
        pos = evaluate(pose.position, at_ms(t))
        scale = evaluate(pose.scale, at_ms(t))
        theta = evaluate(pose.rotation, at_ms(t))
        assert isinstance(pos, tuple)
        assert isinstance(scale, tuple)
        assert isinstance(theta, type(rad(0)))
        angle = theta.radians
        rotation = complex(math.cos(angle), math.sin(angle))
        return [
            complex(*pos) + rotation * complex(sx * scale[0], sy * scale[1]) * 9 / 16
            for sx in (-1, 1)
            for sy in (-1, 1)
        ]

    for t in [*range(0, 301, 10), 157]:
        error = max(abs(a - b) for a, b in zip(corners(exact, t), corners(reduced, t), strict=True))
        assert error <= (1e-10 if t == 157 else 0.5)


def test_fit_refuses_to_drop_locked_samples() -> None:
    with pytest.raises(ValueError, match="locked"):
        wireframe(
            "locked",
            canvas=CANVAS,
            pixel=PIXEL,
            during=(at_ms(0), at_ms(400)),
            project=lambda t: [EDGE],
            width=1,
            fit_px=0.2,
            fidelity=Fidelity(locked=True),
        )


def test_refit_uses_one_capture_and_the_original_fractional_clock() -> None:
    seen: list[Fraction] = []
    origin = 10**18
    beat = at_ms(origin + Fraction(101, 3))

    def project(t: Fraction) -> Iterable[ScreenEdge]:
        seen.append(t)
        x = float(t - origin)
        yield 3, 9, (x, 0, 1, 1), (x + 10, 0, 1, 1)

    capture = sample_wireframe(
        canvas=CANVAS,
        during=(at_ms(origin), at_ms(origin + 80)),
        project=project,
        width=1,
        step_ms=10,
        fidelity=Fidelity(anchors=(beat,)),
    )
    (exact,) = capture.images("line", pixel=PIXEL)
    (fit,) = capture.images("line", pixel=PIXEL, fit="corridor", fit_px=0.25)
    assert len(seen) == capture.projections == len(capture.times) == 10
    assert fit.id == exact.id and fit.during == exact.during
    a, b = exact.transform.position, fit.transform.position
    assert isinstance(a, Curve) and isinstance(b, Curve)
    assert len(a.segments) == 9 and len(b.segments) == 2
    assert evaluate(a, beat) == evaluate(b, beat)
    assert capture.images("line", pixel=PIXEL) == (exact,)


def test_quarter_probe_finds_motion_hidden_at_the_midpoint() -> None:
    called: set[Fraction] = set()

    def project(t: Fraction) -> Iterable[ScreenEdge]:
        assert t not in called and t.denominator == 1
        called.add(t)
        x = 8 * math.sin(float(t) * math.tau / 100)
        yield 0, 0, (x, 0, 1, 1), (x + 20, 0, 1, 1)

    capture = sample_wireframe(
        canvas=CANVAS,
        during=(at_ms(0), at_ms(100)),
        step_ms=100,
        width=1,
        project=project,
        adaptive_px=0.25,
    )
    assert {at_ms(25), at_ms(75)} <= set(capture.times)
    assert len(capture.times) < capture.projections == len(called) <= 101
    (line,) = capture.images("pulse", pixel=PIXEL)
    position = line.transform.position
    assert isinstance(position, Curve)
    for t in called:
        value = evaluate(position, at_ms(t))
        assert isinstance(value, tuple)
        assert value[0] == pytest.approx(490 + 8 * math.sin(float(t) * math.tau / 100), abs=0.25)


def test_refinement_tracks_one_millisecond_visits_and_cuts() -> None:
    def visit(t: Fraction) -> Iterable[ScreenEdge]:
        if t in {2, 6}:
            yield EDGE

    lines = wireframe(
        "visit",
        canvas=CANVAS,
        pixel=PIXEL,
        during=(at_ms(0), at_ms(8)),
        project=visit,
        width=1,
        step_ms=8,
        adaptive_px=1,
        fit="corridor",
        fit_px=0.5,
    )
    assert [line.during for line in lines] == [(at_ms(2), at_ms(3)), (at_ms(6), at_ms(7))]


def test_quiet_intervals_only_keep_endpoints_and_anchors() -> None:
    def reverse(t: Fraction) -> Iterable[ScreenEdge]:
        other: ScreenEdge = (5, 0, EDGE[2], EDGE[3])
        return [EDGE, other] if t % 4 else [other, EDGE]

    capture = sample_wireframe(
        canvas=CANVAS,
        during=(at_ms(0), at_ms(80)),
        project=reverse,
        width=1,
        step_ms=80,
        adaptive_px=0.05,
        fidelity=Fidelity(anchors=(at_ms("40/3"),)),
    )
    assert capture.times == (at_ms(0), at_ms("40/3"), at_ms(80))
    assert capture.projections == 9
    assert len(capture.images("quiet", pixel=PIXEL, fit_px=1, fit="corridor")) == 2


def test_fitted_angle_keeps_full_turns_and_thin_strokes() -> None:
    def spin(t: Fraction) -> Iterable[ScreenEdge]:
        angle = float(t) * math.tau / 40
        yield 0, 0, (0, 0, 1, 1), (100 * math.cos(angle), 100 * math.sin(angle), 1, 1)

    (line,) = wireframe(
        "spin",
        canvas=CANVAS,
        pixel=PIXEL,
        during=(at_ms(0), at_ms(80)),
        project=spin,
        width=1e-6,
        step_ms=5,
        fit="corridor",
        fit_px=0.5,
    )
    angle, scale = line.transform.rotation, line.transform.scale
    assert isinstance(angle, Curve) and isinstance(scale, Curve)
    assert evaluate(angle, at_ms(80)) == rad(-2 * math.tau)
    for i in range(81):
        value = evaluate(scale, at_ms(i))
        assert isinstance(value, tuple) and value[1] > 0


@pytest.mark.parametrize("limit", [-1, 0, math.inf, math.nan])
def test_bad_probe_limits_fail_before_projection(limit: float) -> None:
    with pytest.raises(ValueError, match="adaptive_px"):
        sample_wireframe(
            canvas=CANVAS,
            during=(at_ms(0), at_ms(100)),
            project=lambda t: pytest.fail(),
            width=1,
            adaptive_px=limit,
        )


def test_locked_capture_refuses_probe_and_refit_approximations() -> None:
    def exact(limit: float | None) -> None:
        capture = sample_wireframe(
            canvas=CANVAS,
            during=(at_ms(0), at_ms(100)),
            project=lambda t: [EDGE],
            width=1,
            adaptive_px=limit,
            fidelity=Fidelity(locked=True),
        )
        capture.images("locked", pixel=PIXEL, fit_px=0.1, fit="corridor")

    for limit in (None, 0.1):
        with pytest.raises(ValueError, match="locked"):
            exact(limit)


@pytest.mark.parametrize("denominator", (10**14, 10**15, 10**16))
def test_adjacent_fractional_cues_cannot_distort_a_fit(denominator: int) -> None:
    delta = Fraction(1, denominator)

    def pulse(t: Fraction) -> Iterable[ScreenEdge]:
        x = 0 if t < 40 else 25 if t == 40 else 100
        yield 0, 0, (x, 0, 1, 1), (x + 20, 0, 1, 1)

    (line,) = wireframe(
        "close",
        canvas=CANVAS,
        pixel=PIXEL,
        during=(at_ms(0), at_ms(80)),
        project=pulse,
        width=1,
        step_ms=40,
        fit="corridor",
        fit_px=0.01,
        fidelity=Fidelity(anchors=(at_ms(40 - delta), at_ms(40 + 2 * delta))),
    )
    position = line.transform.position
    assert isinstance(position, Curve)
    assert evaluate(position, at_ms(40)) == pytest.approx((515, 270), abs=0.01)


def test_pose_budget_counts_pieces_across_frames() -> None:
    with pytest.raises(ValueError, match="max_poses=5"):
        wireframe(
            "budget",
            canvas=CANVAS,
            pixel=PIXEL,
            during=(at_ms(0), at_ms(80)),
            project=lambda t: [EDGE],
            width=1,
            pieces=2,
            max_poses=5,
        )


def test_trail_uses_exact_history_and_keeps_the_birth_point() -> None:
    from beatwright.author import ms
    from beatwright.author.spatial import trail

    calls = []

    def position(t: Fraction) -> Fraction:
        calls.append(t)
        return t

    birth = at_ms(30) + ms("1/3")
    assert trail(position, now=30, start=birth, span=ms(1), segments=2) == ()
    assert not calls
    born = birth.resolve()
    assert trail(position, now=born, start=birth, span=ms(1), segments=2) == (born,) * 3
    assert calls == [born]
    calls.clear()
    points = trail(position, now=31, start=birth, span=ms("4/3"), segments=4)
    assert points == (31, Fraction(92, 3), born, born, born)
    assert tuple(calls) == points[:3]
    assert trail(position, now=76500, start=birth, span=ms(665), segments=16)[
        1
    ] == 76500 - Fraction(665, 16)


@pytest.mark.parametrize("segments", [0, -1, True, 16385])
def test_trail_rejects_invalid_budgets(segments: int) -> None:
    from beatwright.author import ms
    from beatwright.author.spatial import trail

    with pytest.raises(ValueError, match="segments"):
        trail(float, now=300, start=at_ms(0), span=ms(30), segments=segments)
    with pytest.raises(ValueError, match="span"):
        trail(float, now=300, start=at_ms(0), span=ms(0), segments=1)


def test_strokes_identify_visible_runs_without_parsing_image_names() -> None:
    def project(t: Fraction) -> Iterable[ScreenEdge]:
        if t != 10:
            yield EDGE
        yield (3, 1, EDGE[2], EDGE[3])

    captured = sample_wireframe(
        canvas=CANVAS, during=(at_ms(0), at_ms(30)), project=project, width=1, pieces=2, step_ms=10
    )
    records = tuple(captured.strokes("test", pixel=PIXEL, order=4))
    assert [(s.path, s.edge, s.piece) for s in records] == [
        (2, 4, 0),
        (2, 4, 0),
        (2, 4, 1),
        (2, 4, 1),
        (3, 1, 0),
        (3, 1, 1),
    ]
    assert tuple(s.image for s in records) == captured.images("test", pixel=PIXEL, order=4)
    assert [s.image.during for s in records[:2]] == [(at_ms(0), at_ms(10)), (at_ms(20), at_ms(30))]


def test_opt_in_grid_alignment_preserves_explicit_anchor_collisions() -> None:
    a, b = Fraction(159, 4), Fraction(161, 4)

    def times(fidelity: Fidelity, prefer: bool = True) -> list[Fraction]:
        shot = sample_wireframe(
            canvas=CANVAS,
            during=(at_ms(0), at_ms(80)),
            project=lambda ms: [EDGE],
            width=1,
            step_ms=40,
            fidelity=fidelity,
            prefer_anchors=prefer,
        )
        return [t.resolve() for t in shot.times]

    both = Fidelity(anchors=(at_ms(a), at_ms(b)), time_tolerance_ms=0.5)
    assert times(both) == [0, a, b, 80]
    assert times(both, False) == [0, a, 40, b, 80]
    assert times(Fidelity(anchors=(at_ms(a),), time_tolerance_ms=0.2)) == [0, a, 40, 80]
    assert times(Fidelity(anchors=(at_ms(a),), locked=True, time_tolerance_ms=0.5)) == [
        0,
        a,
        40,
        80,
    ]
    boundary = Fidelity(anchors=(at_ms("1/4"), at_ms(a), at_ms("319/4")), time_tolerance_ms=0.5)
    assert times(boundary) == [0, Fraction(1, 4), a, Fraction(319, 4), 80]
    explicit = Fidelity(anchors=(at_ms(a), at_ms(40)), time_tolerance_ms=0.5)
    assert times(explicit) == [0, a, 40, 80]


@pytest.mark.parametrize("fit", ["split", "corridor"])
def test_secondary_anchors_preserve_native_motion_and_all_primary_beats(
    fit: Literal["split", "corridor"],
) -> None:
    calls: list[tuple[int, int]] = []

    def project(t: Fraction) -> Iterable[ScreenEdge]:
        if t != 40:
            yield EDGE
        yield (3, 1, EDGE[2], EDGE[3])

    hit, drop, ripple = at_ms(12), at_ms("51/2"), at_ms(63)

    def keep(path: int, edge: int) -> Iterable[Instant]:
        calls.append((path, edge))
        return (drop,) if path == 2 else ()

    capture = sample_wireframe(
        canvas=CANVAS,
        during=(at_ms(0), at_ms(80)),
        project=project,
        width=1,
        pieces=2,
        step_ms=20,
        fidelity=Fidelity(anchors=(hit,), time_tolerance_ms=0.5),
        detail_anchors=(ripple, drop, hit, drop),
    )
    plain = capture.images("pins", pixel=PIXEL, fit=fit, fit_px=0.1)
    chosen = tuple(capture.strokes("pins", pixel=PIXEL, fit=fit, fit_px=0.1, keep_detail=keep))
    assert calls == [(2, 4), (3, 1)]
    assert all(t in capture.times for t in (hit, drop, ripple))
    for source, stroke in zip(plain, chosen, strict=True):
        assert source.transform == stroke.image.transform
        assert source.fidelity and source.fidelity.anchors == (hit, drop, ripple)
        assert stroke.image.fidelity and stroke.image.fidelity.anchors == (
            (hit, drop) if stroke.path == 2 else (hit,)
        )
        assert stroke.image.fidelity.time_tolerance_ms == 0.5
    assert capture.images("pins", pixel=PIXEL, fit=fit, fit_px=0.1) == plain


def test_detail_selection_rejects_unseen_anchors_and_locked_records() -> None:
    with pytest.raises(ValueError, match="captured anchor"):
        wireframe(
            "detail",
            canvas=CANVAS,
            pixel=PIXEL,
            during=(at_ms(0), at_ms(80)),
            project=lambda t: [EDGE],
            width=1,
            detail_anchors=(at_ms(25),),
            keep_detail=lambda path, edge: (at_ms(40),),
        )
    with pytest.raises(ValueError, match="unlocked"):
        wireframe(
            "detail",
            canvas=CANVAS,
            pixel=PIXEL,
            during=(at_ms(0), at_ms(80)),
            project=lambda t: [EDGE],
            width=1,
            detail_anchors=(at_ms(25),),
            fidelity=Fidelity(locked=True),
            keep_detail=lambda path, edge: (),
        )
