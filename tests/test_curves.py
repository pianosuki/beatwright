"""Check V2 curve boundaries and typed values, with a separate reference for arbitrary seeks."""

import math
import sys
from dataclasses import FrozenInstanceError
from fractions import Fraction
from random import Random

import pytest

from beatwright.model.curves import (
    Angle,
    Color,
    ColorSpace,
    Curve,
    CurveConflict,
    Ease,
    Jump,
    PreparedCurve,
    Scalar,
    SourceSpan,
    Step,
    Tween,
    Vec2,
    deg,
    rad,
)
from beatwright.model.temporal import (
    ClipClock,
    ClockDomain,
    LocalInstant,
    Side,
    TempoEvent,
    TempoMap,
    Unit,
    at_ms,
    ms,
    quarters,
)

D = ClockDomain("title/local", Unit.MILLISECONDS)
V = ClockDomain("view/local", Unit.MILLISECONDS)


def tween(
    start: int, end: int, a: int, b: int, ease: Ease = Ease.LINEAR, source: SourceSpan | None = None
) -> Tween[Scalar]:
    return Tween(D.at(start), D.at(end), Scalar(a), Scalar(b), ease, source)


def test_tween_successor_step_and_gap_ownership() -> None:
    curve = Curve(
        D,
        Scalar(-1),
        (
            tween(0, 10, 0, 10),
            tween(10, 20, 50, 60),
            Step(D.at(20), Scalar(90)),
            tween(30, 40, 5, 15),
        ),
    ).prepare()
    for time, expected in (
        (-1, -1),
        (0, 0),
        (5, 5),
        (10, 50),
        (15, 55),
        (20, 90),
        (25, 90),
        (30, 5),
        (40, 15),
        (100, 15),
    ):
        assert curve.at(D.at(time)) == Scalar(expected)
    for time, expected in ((0, -1), (10, 10), (20, 60), (30, 90), (40, 15)):
        assert curve.at(D.at(time), side=Side.LEFT) == Scalar(expected)
    assert [(j.at.value, j.left.value, j.right.value) for j in curve.jumps()] == [
        (0, -1, 0),
        (10, 10, 50),
        (20, 60, 90),
        (30, 90, 5),
    ]
    assert curve.at(D.at("999999999999999999999999999999/3")) == Scalar(15)


def test_gaps_hold_terminal_and_before_first_uses_default() -> None:
    prepared = Curve(D, Scalar(3), (tween(10, 20, 5, 8), tween(30, 40, 9, 12))).prepare()
    assert prepared.at(D.at(0)) == Scalar(3)
    assert prepared.at(D.at(20)) == Scalar(8)
    assert prepared.at(D.at(25)) == Scalar(8)
    assert prepared.at(D.at(30), side=Side.LEFT) == Scalar(8)
    assert prepared.at(D.at(30)) == Scalar(9)
    constant = Curve(D, Vec2(2, 3)).prepare()
    assert constant.at(D.at(-1000000)) == Vec2(2, 3)
    assert constant.jumps() == ()


def test_real_steps_through_trim_reverse_retime_and_point_limit_samples() -> None:
    prepared = Curve(
        D,
        Scalar(1),
        (Step(D.at(0), Scalar(2)), Step(D.at(50), Scalar(9)), Step(D.at(100), Scalar(30))),
    ).prepare()
    clip = ClipClock(ms(100))
    reverse = clip.reverse()
    assert prepared.bind(reverse, destination=V).at(V.at(0)) == Scalar(30)
    assert prepared.bind(reverse, destination=V).at(V.at(0), side=Side.RIGHT) == Scalar(9)
    assert prepared.bind(reverse, destination=V).at(V.at(50)) == Scalar(2)
    assert prepared.bind(reverse, destination=V).at(V.at(50), side=Side.LEFT) == Scalar(9)
    assert prepared.bind(reverse, destination=V).at(V.at(100)) == Scalar(2)
    cut = clip.trim(start=ms(20), end=ms(50))
    assert (
        prepared.bind(cut, destination=V).at(V.at(30))
        == prepared.bind(cut.reverse(), destination=V).at(V.at(0))
        == Scalar(9)
    )
    assert prepared.bind(cut.reverse(), destination=V).at(V.at("1/1000")) == Scalar(2)
    assert prepared.bind(reverse.reverse(), destination=V).at(V.at(0)) == Scalar(2)
    slow = cut.reverse().retime(speed="1/2").place(at=at_ms(1000))
    assert prepared.bind(slow).at(1000) == Scalar(9)
    assert prepared.bind(slow).at(1001) == Scalar(2)
    assert slow.visible(1060) is False


def test_tween_easing_does_not_restart_at_trim_cut() -> None:
    prepared = Curve(D, Scalar(0), (tween(0, 100, 0, 1, Ease.OUT_QUAD),)).prepare()
    view = ClipClock(ms(100)).trim(start=ms(25), end=ms(75)).retime(speed=2)
    assert prepared.bind(view, destination=V).at(V.at(0)) == Scalar(0.4375)
    assert prepared.bind(view, destination=V).at(V.at(25)) == Scalar(0.9375)


def test_typed_vector_angle_and_explicit_color_space() -> None:
    vec = Curve(
        D, Vec2(0, 0), (Tween(D.at(0), D.at(10), Vec2(2, -4), Vec2(6, 8), Ease.LINEAR),)
    ).prepare()
    assert vec.at(D.at(5)) == Vec2(4, 2)
    rotation = Curve(
        D, deg(0), (Tween(D.at(0), D.at(10), deg(350), deg(10), Ease.LINEAR),)
    ).prepare()
    # Interpolate the authored angle directly, without wrapping to the shortest path.
    assert rotation.at(D.at(5)).radians == pytest.approx(math.pi)
    assert rad(math.pi) == deg(180)
    for space in ColorSpace:
        start = Color(0, 0, 0, 0, space)
        end = Color(1, 0.5, 0.25, 1, space)
        color = Curve(D, start, (Tween(D.at(0), D.at(10), start, end, Ease.LINEAR),)).prepare()
        assert color.at(D.at(5)) == Color(0.5, 0.25, 0.125, 0.5, space)
        assert color.at(D.at(5)).space is space


@pytest.mark.parametrize("ease", list(Ease))
def test_named_easing_endpoints_and_independent_values(ease: Ease) -> None:
    expected = {
        Ease.LINEAR: lambda p: p,
        Ease.OUT_QUAD: lambda p: 1 - (1 - p) ** 2,
        Ease.IN_QUINT: lambda p: p**5,
        Ease.OUT_QUINT: lambda p: 1 - (1 - p) ** 5,
        Ease.IN_OUT_SINE: lambda p: 0.5 - 0.5 * math.cos(math.pi * p),
    }
    curve = Curve(D, Scalar(-1), (tween("1/3", "10/3", -7, 21, ease),)).prepare()
    assert curve.at(D.at("1/3")) == Scalar(-7)
    assert curve.at(D.at("10/3")) == Scalar(21)
    for numerator in range(101):
        progress = Fraction(numerator, 100)
        time = Fraction(1, 3) + 3 * progress
        assert curve.at(D.at(time)).value == pytest.approx(
            -7 + 28 * expected[ease](float(progress)), abs=1e-12
        )
    for bad in (True, 0.5, Fraction(-1), Fraction(2)):
        with pytest.raises(ValueError):
            ease.evaluate(bad)


@pytest.mark.parametrize(
    "segments",
    [
        (tween(0, 10, 0, 1), tween(5, 15, 1, 2)),
        (tween(0, 10, 0, 1), Step(D.at(5), Scalar(3))),
        (Step(D.at(0), Scalar(1)), Step(D.at(0), Scalar(2))),
        (Step(D.at(0), Scalar(1)), tween(0, 10, 0, 1)),
        (tween(0, 10, 0, 1), tween(0, 20, 2, 3)),
    ],
)
def test_overlaps_and_conflicting_starts_are_refused(
    segments: tuple[Tween[Scalar] | Step[Scalar], ...],
) -> None:
    with pytest.raises(CurveConflict):
        Curve(D, Scalar(0), tuple(reversed(segments))).prepare()


def test_conflict_retains_both_japanese_source_spans() -> None:
    first = tween(0, 10, 0, 1, source=SourceSpan("scenes/日本語.py", 4, 2))
    second = Step(D.at(5), Scalar(2), SourceSpan("scenes/helpers.py", 17))
    with pytest.raises(CurveConflict) as failure:
        Curve(D, Scalar(0), (first, second)).prepare()
    assert failure.value.first is first and failure.value.second is second
    assert failure.value.sources == (first.source, second.source)
    assert "scenes/日本語.py:4:2" in str(failure.value)
    assert "scenes/helpers.py:17" in str(failure.value)


def test_local_instants_reject_duration_global_or_wrong_clock_confusion() -> None:
    musical = ClockDomain("title/local", Unit.QUARTERS)
    other = ClockDomain("other/local", Unit.MILLISECONDS)
    assert D.at("1/3") + ms("2/3") == D.at(1)
    assert D.at(5) - D.at(2) == ms(3)
    assert D.at(5) - ms(2) == D.at(3)
    for bad in (quarters(1),):
        with pytest.raises(TypeError):
            D.at(0) + bad
    with pytest.raises(TypeError):
        D.at(0) - other.at(0)
    with pytest.raises(TypeError):
        Tween(D.at(0), other.at(1), Scalar(0), Scalar(1), Ease.LINEAR)
    with pytest.raises(TypeError):
        Tween(ms(0), ms(1), Scalar(0), Scalar(1), Ease.LINEAR)
    with pytest.raises(TypeError):
        Curve(D, Scalar(0), (Step(musical.at(0), Scalar(1)),))
    curve = Curve(D, Scalar(1)).prepare()
    for time in (other.at(0), at_ms(0), ms(0), 0):
        with pytest.raises(TypeError):
            curve.at(time)
    with pytest.raises(TypeError):
        curve.bind(ClipClock(quarters(1)))
    with pytest.raises(TypeError):
        curve.at(D.at(0), side="right")
    with pytest.raises(TypeError):
        LocalInstant("bad", 0)
    with pytest.raises(TypeError):
        ClockDomain("bad", "milliseconds")


def test_musical_curve_uses_global_tempo_through_explicit_placement() -> None:
    domain = ClockDomain("pulse/local", Unit.QUARTERS)
    curve = Curve(
        domain, Scalar(0), (Tween(domain.at(0), domain.at(1), Scalar(0), Scalar(1), Ease.LINEAR),)
    ).prepare()
    tempo = TempoMap(
        tempos=(TempoEvent(0, 500), TempoEvent(1000, 250)),
        extrapolate_before=True,
        extrapolate_after=True,
    )
    placed = ClipClock(quarters(1)).place(at=at_ms(750), tempo=tempo)
    assert curve.bind(placed).at(1000) == Scalar(0.5)
    assert curve.bind(placed).at(1125) == Scalar(1)


@pytest.mark.parametrize("bad", [True, [], "1", None, float("nan"), float("inf"), 10**400])
def test_bad_f64_values_and_inferred_tuple_types_fail(
    bad: bool | float | list[object] | str | None,
) -> None:
    with pytest.raises((TypeError, ValueError)):
        Scalar(bad)
    with pytest.raises((TypeError, ValueError)):
        Vec2(0, bad)
    with pytest.raises((TypeError, ValueError)):
        Angle(bad)
    with pytest.raises((TypeError, ValueError)):
        deg(bad)
    for value in (0, (0, 1), [0, 1], "#ffffff"):
        with pytest.raises(TypeError):
            Curve(D, value)
    with pytest.raises(TypeError):
        Curve(D, Scalar(0), (Step(D.at(0), Vec2(0, 0)),))


def test_color_and_constructor_validation_and_immutability() -> None:
    for channel in (-0.1, 1.1, True):
        with pytest.raises((ValueError, TypeError)):
            Color(channel, 0, 0, 1, ColorSpace.LINEAR_SRGB)
    with pytest.raises(TypeError):
        Color(0, 0, 0, 1, "linear_srgb")
    with pytest.raises(TypeError):
        Tween(
            D.at(0),
            D.at(1),
            Color(0, 0, 0, 1, ColorSpace.LINEAR_SRGB),
            Color(0, 0, 0, 1, ColorSpace.ENCODED_SRGB),
            Ease.LINEAR,
        )
    for a, b in ((0, 0), (1, 0)):
        with pytest.raises(ValueError):
            tween(a, b, 0, 1)
    with pytest.raises(TypeError):
        tween(0, 1, 0, 1, "linear_v1")
    with pytest.raises(TypeError):
        tween(0, 1, 0, 1, source={})
    with pytest.raises(TypeError):
        Curve(D, Scalar(0), (object(),))
    with pytest.raises(TypeError):
        PreparedCurve({})
    with pytest.raises(TypeError):
        Jump(ms(0), Scalar(0), Scalar(1))
    for path, line, column in (
        ("../bad.py", 1, None),
        ("/bad.py", 1, None),
        ("scenes/good.py", True, None),
        ("scenes/good.py", 1, 0),
    ):
        with pytest.raises(ValueError):
            SourceSpan(path, line, column)
    for name in ("", " bad"):
        with pytest.raises(ValueError):
            ClockDomain(name, Unit.MILLISECONDS)
    segments = [tween(10, 20, 2, 3), Step(D.at(0), Scalar(1))]
    definition = Curve(D, Scalar(0), segments)
    prepared = definition.prepare()
    segments.clear()
    assert len(definition.segments) == 2
    assert prepared.at(D.at(0)) == Scalar(1)
    assert prepared.segments[0] is definition.segments[1]
    with pytest.raises(FrozenInstanceError):
        prepared.starts = ()
    with pytest.raises(FrozenInstanceError):
        definition.default.value = 3


def test_convex_interpolation_keeps_extreme_finite_values_finite() -> None:
    maximum = sys.float_info.max
    prepared = Curve(D, Scalar(-maximum), (tween(0, 10, -maximum, maximum),)).prepare()
    assert prepared.at(D.at(5)) == Scalar(0)
    assert math.isfinite(prepared.at(D.at("19/2")).value)


def test_random_seeks_against_independent_linear_scan_reference() -> None:
    rng = Random(978135)
    comparisons = 0
    for _ in range(35):
        records = []
        segments = []
        cursor = Fraction(-10)
        for _ in range(20):
            start = cursor + Fraction(rng.randrange(1, 5), 3)
            value = rng.randrange(-100, 100)
            if rng.randrange(3) == 0:
                records.append((start, start, value, value))
                segments.append(Step(D.at(start), Scalar(value)))
                cursor = start
            else:
                end = start + Fraction(rng.randrange(1, 20), 7)
                terminal = rng.randrange(-100, 100)
                records.append((start, end, value, terminal))
                segments.append(tween(start, end, value, terminal))
                cursor = end
        rng.shuffle(segments)
        prepared = Curve(D, Scalar(-999), segments).prepare()
        queries = (
            [r[0] for r in records]
            + [r[1] for r in records]
            + [Fraction(rng.randrange(-200, 2000), 13) for _ in range(30)]
        )
        rng.shuffle(queries)
        for time in queries:
            for side in (Side.LEFT, Side.RIGHT):
                prior = -999
                for start, end, first, last in records:
                    if time < start or (time == start and side is Side.LEFT):
                        break
                    if start == end or time >= end:
                        prior = last
                    else:
                        p = (time - start) / (end - start)
                        prior = float(Fraction(first) * (1 - p) + Fraction(last) * p)
                        break
                assert prepared.at(D.at(time), side=side).value == pytest.approx(prior, abs=1e-12)
                comparisons += 1
    assert comparisons == 4900


def test_stable_easing_and_complementary_weights_near_endpoints() -> None:
    from decimal import Decimal, localcontext

    with localcontext() as ctx:
        ctx.prec = 90
        tiny = Decimal("1e-18")
        expected = float(Decimal("1e300") * (1 - (1 - tiny) ** 5))
    out = Curve(D, Scalar(0), (tween(0, 1, 0, 1e300, Ease.OUT_QUINT),)).prepare()
    assert out.at(D.at(Fraction(1, 10**18))).value == pytest.approx(expected, rel=1e-14)
    sine = Curve(D, Scalar(0), (tween(0, 1, 0, 1e300, Ease.IN_OUT_SINE),)).prepare()
    assert sine.at(D.at(Fraction(1, 10**9))).value == pytest.approx(
        2.4674011002723397e282, rel=1e-14
    )
    fade = Curve(D, Scalar(1e300), (tween(0, 1, 1e300, 0),)).prepare()
    assert fade.at(D.at(1 - Fraction(1, 10**18))).value == pytest.approx(1e282, rel=1e-14)
    for ease in Ease:
        constant = Curve(D, Scalar(7), (tween(0, 1, 7, 7, ease),)).prepare()
        assert constant.at(D.at(Fraction(1, 10**400))) == Scalar(7)
        with pytest.raises(ArithmeticError, match="weight"):
            ease.weights(Fraction(1, 10**400))


def test_explicit_bindings_own_clocks_and_reject_wrong_query_kinds() -> None:
    from beatwright.model.curves import BoundLocalCurve, BoundPlacedCurve

    curve = Curve(D, Scalar(0), (tween(0, 100, 0, 100),)).prepare()
    local = curve.bind(ClipClock(ms(100)).reverse(), destination=V)
    assert isinstance(local, BoundLocalCurve)
    assert local.at(V.at(25)) == Scalar(75)
    for bad in (ms(25), at_ms(25), 25, ClockDomain("other", Unit.MILLISECONDS).at(25)):
        with pytest.raises(TypeError):
            local.at(bad)
    placed = curve.bind(ClipClock(ms(100)).place(at=at_ms(1000)))
    assert isinstance(placed, BoundPlacedCurve)
    assert placed.at(1025) == Scalar(25)
    for bad in (D.at(25), ms(25), at_ms(1025)):
        with pytest.raises(TypeError):
            placed.at(bad)
    with pytest.raises(TypeError):
        curve.bind({})
    with pytest.raises(TypeError):
        curve.bind(ClipClock(ms(100)).sample(ms(25)))
    with pytest.raises(TypeError):
        BoundLocalCurve(curve, ClipClock(ms(100)).place(at=at_ms(0)), V)
    with pytest.raises(TypeError):
        BoundPlacedCurve(curve, ClipClock(ms(100)))
    with pytest.raises(FrozenInstanceError):
        local.clock = ClipClock(ms(20))


def test_explicit_generic_construction_works_with_frozen_values() -> None:
    definition = Curve[Scalar](
        D,
        Scalar(0),
        (
            Tween[Scalar](D.at(0), D.at(10), Scalar(0), Scalar(10), Ease.LINEAR),
            Step[Scalar](D.at(10), Scalar(20)),
        ),
    )
    assert PreparedCurve[Scalar](definition).at(D.at(5)) == Scalar(5)
    assert Jump[Scalar](D.at(0), Scalar(0), Scalar(1)).right == Scalar(1)


def test_local_bindings_distinguish_source_and_destination_clock_domains() -> None:
    from beatwright.model.curves import BoundLocalCurve

    curve = Curve(D, Scalar(0), (tween(0, 100, 0, 100),)).prepare()
    first = curve.bind(ClipClock(ms(100)).reverse(), destination=V)
    other_domain = ClockDomain("other_view/local", Unit.MILLISECONDS)
    second = curve.bind(ClipClock(ms(100)), destination=other_domain)
    assert curve.at(D.at(25)) == Scalar(25)
    assert first.at(V.at(25)) == Scalar(75)
    assert second.at(other_domain.at(25)) == Scalar(25)
    for time in (D.at(25), other_domain.at(25)):
        with pytest.raises(TypeError, match="destination"):
            first.at(time)
    with pytest.raises(TypeError, match="destination"):
        curve.bind(ClipClock(ms(100)))
    for destination in (D, ClockDomain("quarters", Unit.QUARTERS)):
        with pytest.raises(TypeError, match="distinct"):
            curve.bind(ClipClock(ms(100)), destination=destination)
    with pytest.raises(TypeError):
        BoundLocalCurve(curve, ClipClock(ms(100)), {})
    with pytest.raises(TypeError):
        curve.bind(ClipClock(ms(100)).place(at=at_ms(0)), destination=V)


def test_arithmetic_refusal_keeps_source_and_exact_sample_time() -> None:
    from beatwright.model.curves import CurveArithmeticError

    source = SourceSpan("scenes/日本語.py", 23)
    segment = tween(0, 1, 0, 1, Ease.OUT_QUINT, source=source)
    curve = Curve(D, Scalar(0), (segment,)).prepare()
    time = D.at(Fraction(1, 10**324))
    with pytest.raises(CurveArithmeticError, match="underflowed f64") as failure:
        curve.at(time)
    assert failure.value.source == source
    assert failure.value.segment is segment
    assert failure.value.time == time
    assert "scenes/日本語.py:23" in str(failure.value)


def test_huge_exact_values_do_not_break_structured_error_diagnostics() -> None:
    from beatwright.model.curves import CurveArithmeticError

    digit_limit = sys.get_int_max_str_digits()
    huge = 10**5000
    source = SourceSpan("scenes/日本語.py", huge, huge)
    assert len(str(source)) < 200
    assert source.line == source.column == huge
    assert len(str(SourceSpan("a" * 10000 + ".py", 1))) < 256
    for value in (Fraction(1, huge), Fraction(huge), Fraction(-huge)):
        records = (Step(D.at(value), Scalar(1)), Step(D.at(value), Scalar(2), source))
        with pytest.raises(CurveConflict) as failure:
            Curve(D, Scalar(0), records).prepare()
        assert failure.value.first.start.value == value
        assert failure.value.second.source is source
        assert len(str(failure.value)) < 500
    segment = tween(0, 1, 0, 1, Ease.OUT_QUINT, source=source)
    time = D.at(Fraction(1, huge))
    with pytest.raises(CurveArithmeticError) as failure:
        Curve(D, Scalar(0), (segment,)).prepare().at(time)
    assert failure.value.time == time
    assert failure.value.source is source
    assert failure.value.segment is segment
    assert len(str(failure.value)) < 500
    assert sys.get_int_max_str_digits() == digit_limit
