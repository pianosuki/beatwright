from fractions import Fraction as F

import pytest

from beatwright.runtime.visibility import SourceMember, sweep_visibility


def test_simultaneous_and_recurring_state() -> None:
    result = sweep_visibility(((0, 0, F(0), F(3)), (1, 0, F(1), F(2))))
    a = (SourceMember(0, 0),)
    assert [i.active for i in result.intervals] == [a, (*a, SourceMember(1, 0)), a]
    assert result.intervals[0].active is result.intervals[2].active
    assert result.report()["unique_state_count"] == 2
    result.validate_integer_boundaries()


def test_empty_gap_negative_and_simultaneous_transition() -> None:
    result = sweep_visibility(((0, 0, F(-2), F(-1)), (0, 1, F(0), F(1)), (1, 0, F(1), F(2))))
    assert [i.active for i in result.intervals] == [
        (SourceMember(0, 0),),
        (),
        (SourceMember(0, 1),),
        (SourceMember(1, 0),),
    ]
    assert all(i.start < i.end for i in result.intervals)
    assert sweep_visibility(()).intervals == ()


def test_fractional_collision_is_not_rounded() -> None:
    result = sweep_visibility(((0, 0, F(0), F(1, 3)), (0, 1, F(2, 3), F(1))))
    assert result.events == (F(0), F(1, 3), F(2, 3), F(1))
    with pytest.raises(ValueError, match="not an integer"):
        result.validate_integer_boundaries()


@pytest.mark.parametrize(
    "windows",
    [
        ((0, 0, 0, F(1)),),
        ((0, 0, F(1), F(1)),),
        ((0, 0, F(2), F(1)),),
        ((-1, 0, F(0), F(1)),),
        ((0, 0, F(0), F(1)), (0, 0, F(1), F(2))),
    ],
)
def test_invalid(
    windows: tuple[tuple[int, int, F, F], tuple[int, int, F, F]]
    | tuple[tuple[int, int, F, F]]
    | tuple[tuple[int, int, int, F]],
) -> None:
    with pytest.raises(ValueError):
        sweep_visibility(windows)


def test_limits() -> None:
    windows = ((0, 0, F(0), F(3)), (0, 1, F(1), F(2)))
    for kwargs, resource in (
        ({"max_rows": 1}, "rows"),
        ({"max_events": 3}, "events"),
        ({"max_intervals": 2}, "intervals"),
        ({"max_work": 3}, "membership work"),
    ):
        with pytest.raises(ValueError, match=rf"{resource} required .* limit .* phase"):
            sweep_visibility(windows, **kwargs)
