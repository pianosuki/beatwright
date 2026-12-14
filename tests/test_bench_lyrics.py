"""Check lyric benchmarks independently of model downloads and private recordings."""

import importlib
from pathlib import Path
from types import ModuleType

import pytest


@pytest.fixture
def bench(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "tools"))
    return importlib.import_module("bench_lyrics")


def timing(*lines: list[tuple[str, int]]) -> dict[str, object]:
    return {
        "schema_version": 1,
        "phrases": [
            [{"text": text, "onset_ms": ms, "release_ms": ms + 100} for text, ms in line]
            for line in lines
        ],
    }


def test_repeats_have_separate_onsets(bench: ModuleType) -> None:
    original = bench.transcript(timing([("Stay", 100)], [("stay!", 1100)], [("stay", 2100)]))
    candidate = bench.transcript(timing([("stay", 0), ("STAY", 1300), ("Stay", 2601)]))
    result = bench.compare(original, candidate)
    assert result["matched"] == 3
    assert result["within_100_ms"] == result["line_starts_within_100_ms"] == 1
    assert result["within_200_ms"] == 2
    assert result["median_absolute_ms"] == 200
    assert result["p90_absolute_ms"] == 501
    assert result["over_500_ms"] == 1


def test_missing_boundaries_count_against_coverage(bench: ModuleType) -> None:
    original = bench.transcript(timing([("朝", 30), ("の", 260), ("光る", 550)]))
    candidate = bench.transcript(timing([("朝の", 35), ("光", 530), ("る", 690)]))
    result = bench.compare(original, candidate)
    assert result["reference_cues"] == 3
    assert result["matched"] == result["within_100_ms"] == 2
    assert result["median_signed_ms"] == -7.5
    assert result["extra"] == result["missing"] == 1
    assert result["review"] == [{"cue": 2, "onset_ms": 260, "error_ms": None}]


def test_brazilian_portuguese_keeps_accents(bench: ModuleType) -> None:
    reference = bench.transcript(timing([("Você", 0), ("vem?", 600)]))
    same = bench.transcript(timing([("voce\u0302", 0), ("VEM", 600)]))
    assert bench.compare(reference, same)["within_100_ms"] == 2
    for text in ["voce vem", "você", "você vem vem"]:
        with pytest.raises(ValueError, match="Different sung text"):
            bench.compare(reference, bench.transcript(timing([(text, 0)])))


@pytest.mark.parametrize(
    "invalid",
    [
        None,
        {},
        timing(),
        timing([]),
        timing([("…", 0)]),
        timing([("a", 250), ("b", 200)]),
        timing([("a", True)]),
    ],
)
def test_invalid_tracks_are_rejected(bench: ModuleType, invalid: object) -> None:
    with pytest.raises(ValueError):
        bench.transcript(invalid)


def test_scoring_split_words_uses_the_last_release_and_first_flag(bench: ModuleType) -> None:
    original = bench.transcript(timing([("夜空", 1000), ("へ", 1400)]))
    doc = {
        "schema_version": 1,
        "phrases": [
            [
                {"text": "夜", "onset_ms": 775, "release_ms": 980, "flags": ["repeat_variation"]},
                {
                    "text": "空",
                    "onset_ms": 980,
                    "release_ms": 1100,
                    "flags": ["timing_disagreement"],
                },
                {"text": "へ", "onset_ms": 1401, "release_ms": 1600, "flags": []},
            ]
        ],
    }
    report = bench.compare(original, bench.transcript(doc))
    assert report["releases"]["median_absolute_ms"] == 50
    assert report["releases"]["within_100_ms"] == 2
    assert report["flags"] == {"total": 2, "unscored": 1, "over_100_ms": 1, "over_200_ms": 1}
