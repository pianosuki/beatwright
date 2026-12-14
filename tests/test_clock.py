from fractions import Fraction

from beatwright.project.clock import MusicalClock, TempoChange


def test_clock_supports_non_quarter_denominators_and_negative_pickups() -> None:
    clock = MusicalClock([TempoChange(-250, 500, 6, 8)])
    assert clock.snap(-126, 2) == -125
    ticks = clock.ticks(-250, 1250, 1)
    assert [tick["time_ms"] for tick in ticks] == [-250, 0, 250, 500, 750, 1000, 1250]
    assert ticks[0]["kind"] == "bar"
    assert ticks[-1]["kind"] == "bar"


def test_clock_supports_twelfths_as_exact_rationals() -> None:
    clock = MusicalClock([TempoChange(0, 500, 8, 12)])
    assert clock.changes[0].pulse_ms == Fraction(500, 3)
    assert clock.snap(168, 1) == 167
    assert clock.ticks(0, 1400, 1)[8] == {"time_ms": 1333, "kind": "bar"}


def test_tempo_change_is_a_literal_anchor() -> None:
    clock = MusicalClock([TempoChange(0, 500), TempoChange(1001, 400, 3, 4)])
    assert clock.snap(1001, 1) == 1001
    assert {tick["time_ms"] for tick in clock.ticks(900, 1100, 1)} == {1000, 1001}
    assert clock.step(1000, 1, 1) == 1001
    assert clock.step(1001, -1, 1) == 1000


def test_beat_offsets_cross_tempo_anchors_and_use_written_meter_pulses() -> None:
    clock = MusicalClock([TempoChange(0, 500), TempoChange(1000, 250)])
    assert clock.offset_beats(1250, "-2") == 500
    assert clock.offset_beats(750, "2") == 1375
    assert clock.offset_beats(1000, "-1") == 500
    assert clock.offset_beats(1000, "1") == 1250
    eighths = MusicalClock([TempoChange(0, 500, 6, 8)])
    assert eighths.offset_beats(500, "1/2") == 625


def test_step_follows_subdivisions_in_eighth_and_twelfth_note_meters() -> None:
    clock = MusicalClock([TempoChange(0, 500, 6, 8), TempoChange(1500, 400, 8, 12)])
    assert clock.step(0, 1, 2) == 125
    assert clock.step(125, -1, 2) == 0
    assert clock.step(1375, 1, 2) == 1500
    assert clock.step(1500, 1, 1) == 1633


def test_fine_grid_ticks_keep_each_subdivision_kind_and_batch_steps() -> None:
    clock = MusicalClock([TempoChange(0, 500, 4, 4)])
    assert [tick["kind"] for tick in clock.ticks(0, 250, 16)] == [
        "bar",
        "sixteenth",
        "eighth",
        "sixteenth",
        "quarter",
        "sixteenth",
        "eighth",
        "sixteenth",
        "half",
    ]
    assert clock.steps(0, 8, 16) == 250
    assert clock.steps(250, -8, 16) == 0


def test_triplet_grid_ticks_mark_sixths_above_twelfths() -> None:
    clock = MusicalClock([TempoChange(0, 500, 4, 4)])
    sixths = [tick["kind"] for tick in clock.ticks(0, 500, 6)]
    assert sixths[0] == "bar"
    assert sixths[6] == "beat"
    assert all(kind == "triplet" for kind in sixths[1:6])
    twelfths = [tick["kind"] for tick in clock.ticks(0, 500, 12)]
    assert twelfths[0] == "bar"
    assert twelfths[12] == "beat"
    assert twelfths[1] == "triplet-sub"
    assert all(kind == "triplet" for kind in twelfths[2:12:2])
    assert all(kind == "triplet-sub" for kind in twelfths[1:12:2])


def test_clock_rejects_duplicate_or_invalid_changes() -> None:
    try:
        MusicalClock([TempoChange(0, 500), TempoChange(0, 400)])
    except ValueError:
        pass
    else:
        raise AssertionError("Expected duplicate change rejection")


def test_triplet_pickup_crosses_tempo_change() -> None:
    clock = MusicalClock([TempoChange(0, Fraction(1875, 4)), TempoChange(266250, Fraction(625, 2))])
    pickup = Fraction(531875, 2)
    assert clock.beats_between(pickup, 266250) == Fraction(2, 3)
    assert clock.snap(pickup, 3) == 265938
    assert clock.offset_beats(266250, Fraction(-2, 3)) == 265938
    assert clock.offset_beats(pickup, Fraction(5, 3)) == 266563
