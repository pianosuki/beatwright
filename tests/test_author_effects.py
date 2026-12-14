"""Effects turn a function or a keyframe table into an ordinary curve."""

from __future__ import annotations

import math

import pytest

from beatwright.author import Ease, PropertyValue, at_ms, effects


def test_sample_fits_a_line_to_one_segment() -> None:
    curve = effects.sample(at_ms(0), at_ms(1000), lambda t: (float(t), 0.0))
    assert len(curve.segments) == 1
    assert effects.evaluate(curve, at_ms(500)) == (500.0, 0.0)


def test_sample_keeps_a_curve_within_the_tolerance() -> None:
    curve = effects.sample(
        at_ms(0), at_ms(1000), lambda t: math.sin(float(t) / 200), tolerance=0.01, step_ms=16
    )
    assert len(curve.segments) > 1
    assert effects.evaluate(curve, at_ms(250)) == pytest.approx(math.sin(1.25), abs=0.02)


def test_keyframes_interpolate_with_the_requested_ease() -> None:
    curve = effects.keyframes(((at_ms(0), 0.0), (at_ms(1000), 1.0)), ease=Ease.IN_OUT_SINE)
    assert effects.evaluate(curve, at_ms(0)) == 0.0
    assert effects.evaluate(curve, at_ms(500)) == pytest.approx(0.5)
    assert effects.evaluate(curve, at_ms(1000)) == 1.0


def test_sample_rejects_a_non_function() -> None:
    with pytest.raises(TypeError):
        effects.sample(at_ms(0), at_ms(1), 3)  # type: ignore[arg-type]


def test_keyframes_resolve_global_offsets_and_reuse_plain_times() -> None:
    from beatwright.author import Tween, ms

    start = at_ms(5)
    curve = effects.keyframes(((at_ms(0) + ms("20/3"), 2.0), (start, 1.0)))
    (segment,) = curve.segments
    assert isinstance(segment, Tween)
    assert segment.start is start
    assert segment.end == at_ms("20/3")


def test_zigzag_keeps_its_samples_with_bounded_work(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = 0
    original = effects._distance

    def measure(left: PropertyValue, right: PropertyValue) -> float:
        nonlocal calls
        calls += 1
        return original(left, right)

    monkeypatch.setattr(effects, "_distance", measure)
    curve = effects.sample(at_ms(0), at_ms(500), lambda t: float(t % 2), step_ms=1, tolerance=0.1)
    assert calls <= 64 * 501
    assert len(curve.segments) == 500


def test_sample_preserves_requested_anchors_even_below_tolerance() -> None:
    from fractions import Fraction

    from beatwright.author import Tween, ms

    seen = []

    def pulse(t: Fraction) -> float:
        seen.append(t)
        return 0.15 if t == Fraction(175, 3) else 0.0

    # Keep a regular sample where the pulse is quiet as well as the off-grid peak.
    # Ignore out-of-range anchors and combine repeated requests before sampling.
    curve = effects.sample(
        at_ms(20),
        at_ms(100),
        pulse,
        tolerance=1,
        step_ms=40,
        anchors=(at_ms(0), at_ms(60), at_ms(58) + ms("1/3"), at_ms("175/3"), at_ms(160)),
    )
    assert seen == [20, Fraction(175, 3), 60, 100]
    assert [s.end.resolve() for s in curve.segments if isinstance(s, Tween)] == seen[1:]
    assert effects.evaluate(curve, at_ms("175/3")) == 0.15
    assert effects.evaluate(curve, at_ms(60)) == 0.0
