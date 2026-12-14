"""The alignment path has one clock for word starts, ends and corrections."""

import hashlib
import json
from fractions import Fraction
from pathlib import Path

import pytest

from beatwright.model import JsonObject
from beatwright.project import (
    import_timing_bytes,
    init_project,
    load_project,
    move_words,
    patch_word,
    put_project_settings,
    split_word,
)
from beatwright.project.clock import SNAP_DIVISORS, MusicalClock, TempoChange
from beatwright.project.quantization import quantize_alignment

CLOCK = MusicalClock([TempoChange(0, Fraction(1875, 4)), TempoChange(266250, Fraction(625, 2))])


def cues(*times: tuple[int, int]) -> list[JsonObject]:
    return [{"text": "word", "onset_ms": a, "release_ms": b, "flags": []} for a, b in times]


def edges(words: list[JsonObject]) -> list[tuple[int, int]]:
    return [(w["onset_ms"], w["release_ms"]) for w in words]


def test_ending_meets_next_attack_but_does_not_fill_a_rest() -> None:
    words = cues((56272, 58040), (58112, 58592), (60472, 61840), (137792, 142000))
    quantize_alignment(CLOCK, words, 2)
    assert edges(words) == [(56250, 58125), (58125, 58594), (60469, 61875), (137813, 142031)]


def test_incoming_pulse_can_start_before_the_barline() -> None:
    words = cues((265319, 265950), (265952, 267192), (267192, 267512))
    quantize_alignment(CLOCK, words, 2)
    assert edges(words) == [(265313, 265938), (265938, 267188), (267188, 267500)]
    assert CLOCK.snap(265938, 3) == 265938
    # A similar offset in a steady passage stays on eighths.
    plain = cues((265952, 267192))
    quantize_alignment(MusicalClock(CLOCK.changes[:1]), plain, 2)
    assert plain[0]["onset_ms"] == 266016


def test_legato_is_preferred_only_near_the_next_tick() -> None:
    words = cues((10, 365), (495, 779), (990, 1340), (1502, 1830))
    quantize_alignment(MusicalClock([TempoChange(0, 500)]), words, 2)
    assert edges(words) == [(0, 500), (500, 750), (1000, 1250), (1500, 1750)]


def test_repeated_whole_beats_disambiguate_late_attacks() -> None:
    words = cues(*[(i * 500 + 10, i * 500 + 320) for i in range(18)], (9160, 9400), (9760, 9990))
    quantize_alignment(MusicalClock([TempoChange(0, 500)]), words, 2)
    assert edges(words)[-2:] == [(9000, 9500), (9750, 10000)]


@pytest.mark.parametrize("divisor", SNAP_DIVISORS)
def test_fractional_tempo_rounds_once_and_resnapping_is_stable(divisor: int) -> None:
    clock = MusicalClock([TempoChange(Fraction(-29, 3), Fraction(60000, 133))])
    words = cues(*[(i * 511 + 109, i * 511 + 358) for i in range(80)])
    quantize_alignment(clock, words, divisor)
    first = edges(words)
    last = 0
    for start, end in first:
        assert last <= start < end
        assert start == clock.snap(start, divisor)
        assert end == clock.snap(end, divisor)
        last = end
    quantize_alignment(clock, words, divisor)
    assert edges(words) == first


def test_collisions_are_resolved_together_and_respect_audio_bounds() -> None:
    clock = MusicalClock([TempoChange(0, 500)])
    words = cues((201, 247), (254, 296))
    quantize_alignment(clock, words, 2, start_ms=0, end_ms=504)
    assert edges(words) == [(0, 250), (250, 500)]
    with pytest.raises(ValueError, match="finer grid"):
        quantize_alignment(clock, cues((201, 247), (254, 296)), 2, start_ms=1, end_ms=499)


def test_impossible_import_is_atomic_and_project_grid_works_for_cli(tmp_path: Path) -> None:
    directory = tmp_path / "demo"
    audio = tmp_path / "track.wav"
    audio.write_bytes(b"demo")
    init_project(directory, "Demo", audio=audio)
    data = {
        "schema_version": 1,
        "alignment": {"language": "pt-BR", "audio_sha256": hashlib.sha256(b"demo").hexdigest()},
        "phrases": [cues((1, 80), (84, 161), (169, 248), (254, 325))],
    }
    raw = json.dumps(data).encode()
    before = load_project(directory)
    with pytest.raises(ValueError, match="finer grid"):
        import_timing_bytes(directory, 0, None, raw, source_name="test")
    assert load_project(directory) == before
    put_project_settings(directory, 0, {"snap_divisor": 6})
    import_timing_bytes(directory, 1, None, raw, source_name="test")
    words = load_project(directory)[1]["phrases"][0]["words"]
    assert edges(words) == [(0, 83), (83, 167), (167, 250), (250, 333)]
    with pytest.raises(ValueError, match="grid point"):
        patch_word(directory, 2, words[0]["id"], {"release_ms": 65})
    with pytest.raises(ValueError, match="grid point"):
        split_word(directory, 2, words[0]["id"], 45, "a", "b")
    move_words(directory, 2, [words[-1]["id"]], 83)
    moved = load_project(directory)[1]["phrases"][0]["words"][-1]
    assert edges([moved]) == [(333, 417)]


def test_tempo_reset_just_after_a_tick_does_not_pull_in_an_exact_edge() -> None:
    clock = MusicalClock([TempoChange(0, 500), TempoChange(780, 400)])
    words = cues((0, 750), (750, 1180))
    quantize_alignment(clock, words, 2)
    assert edges(words) == [(0, 750), (750, 1180)]


def test_offset_only_reviews_cues_whose_snapped_timing_changes(tmp_path: Path) -> None:
    directory = tmp_path / "song"
    audio = tmp_path / "track.wav"
    audio.write_bytes(b"demo")
    init_project(directory, "Demo", audio=audio)
    data = {
        "schema_version": 1,
        "alignment": {"language": "en", "audio_sha256": hashlib.sha256(b"demo").hexdigest()},
        "phrases": [cues((0, 250), (500, 750))],
    }
    import_timing_bytes(directory, 0, None, json.dumps(data).encode(), source_name="test")
    before = load_project(directory)
    first, second = before[1]["phrases"][0]["words"]
    ids = [first["id"], second["id"]]
    result = move_words(directory, 1, ids, 50, divisor=2)
    assert result["revision"] == 1 and result["moved_count"] == 0
    assert load_project(directory) == before
    move_words(directory, 1, ids[1:], 125, divisor=4)
    result = move_words(directory, 2, ids, 50, divisor=2)
    assert result["moved_count"] == 1 and result["word_ids"] == ids[1:]
    assert load_project(directory)[1]["phrases"][0]["words"][0] == first
