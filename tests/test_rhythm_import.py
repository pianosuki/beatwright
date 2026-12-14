"""Synthetic osu!standard rhythm import fixtures."""

from __future__ import annotations

from dataclasses import FrozenInstanceError
from itertools import pairwise
from math import dist, pi
from pathlib import Path
from textwrap import dedent

import pytest

from beatwright.imports.rhythm import HitSample, Rhythm, read_rhythm

_RED = "0,500,4,1,1,70,1,0"


def _read(
    tmp_path: Path, hits: str, *, timing: str = _RED, difficulty: str = "", general: str = ""
) -> Rhythm:
    path = tmp_path / "rhythm.osu"
    path.write_text(
        f"osu file format v14\n\n[General]\n{general}\n[Difficulty]\n{difficulty}\n"
        f"[TimingPoints]\n{timing}\n[HitObjects]\n{dedent(hits).strip()}\n",
        encoding="utf-8-sig",
    )
    return read_rhythm(path)


def test_slider_cues_use_head_timing_and_event_samples(tmp_path: Path) -> None:
    timing = dedent("""\
        0,500,4,1,1,20,1,0
        1000,-50,4,2,4,40,0,0
        1000,400,4,1,8,90,1,0
        1005,-100,4,3,5,41,0,0
        1205,-500,4,2,6,42,0,0
        1406,-500,4,1,7,43,0,0
        1445,-500,4,3,8,44,0,0
        1885,600,4,2,9,45,1,0
        """)
    rhythm = _read(
        tmp_path,
        """
        0,0,1000,22,0,L|400:0,3,330,8|2|4|0,0:1|3:0|0:0|1:3,2:3:9:99:ignored.wav
        10,20,1440,5,8,3:0:11:67:tap, accent.wav
        512,384,1720,12,4,1880,0:1:0:0:
        0,0,900,1,0
        """,
        timing=timing,
        difficulty="SliderMultiplier:1.5\nSliderTickRate:2",
        general="SampleSet: None",
    )
    slider, circle, spinner, early = rhythm.objects
    assert slider.kind == "slider"
    assert slider.time == 1000
    assert (slider.end, slider.sv, slider.length, slider.spans) == (2320, 2, 330, 3)
    assert slider.points == ((0, 0), (330, 0))
    assert [(cue.kind, cue.time, cue.sound) for cue in slider.cues] == [
        ("head", 1000, 8),
        ("tick", 1200, 0),
        ("tick", 1400, 0),
        ("repeat", 1440, 2),
        ("tick", 1480, 0),
        ("tick", 1680, 0),
        ("repeat", 1880, 4),
        ("tick", 2080, 0),
        ("tick", 2280, 0),
        ("tail", 2320, 0),
    ]
    assert [cue.point[0] for cue in slider.cues] == pytest.approx(
        [0, 150, 300, 330, 300, 150, 0, 150, 300, 330]
    )
    assert [cue.sample for cue in slider.cues] == [
        HitSample("drum", "normal", 5, 41),
        HitSample("soft", "drum", 6, 42),
        HitSample("soft", "drum", 6, 42),
        HitSample("drum", "drum", 8, 44),
        HitSample("soft", "drum", 8, 44),
        HitSample("soft", "drum", 8, 44),
        HitSample("soft", "soft", 9, 45),
        HitSample("soft", "drum", 9, 45),
        HitSample("soft", "drum", 9, 45),
        HitSample("normal", "drum", 9, 45),
    ]
    assert circle.kind == "circle"
    assert (circle.points, circle.end, circle.sv, circle.length) == (((10, 20),), 1440, None, 0)
    assert circle.cues[0].sample == HitSample("drum", "drum", 11, 67, "tap, accent.wav")
    assert circle.cues[0].sound == circle.sound == 8
    assert spinner.kind == "spinner"
    assert spinner.points == ((256, 192),)
    assert [(cue.kind, cue.time, cue.sound) for cue in spinner.cues] == [
        ("spinner_start", 1720, 0),
        ("spinner_end", 1880, 4),
    ]
    assert spinner.cues[-1].sample == HitSample("soft", "normal", 9, 45)
    assert [cue.object_id for cue in rhythm.cues if cue.time == 1440] == [0, 1]
    assert rhythm.active(900, 1720) == (early, slider, circle)
    assert rhythm.active(900, 1440) == (early, slider)
    assert rhythm.active(1001, 1439) == ()
    assert rhythm.active(1720, 1900) == ()
    assert rhythm.active(1440, 1440) == rhythm.active(1440, 1000) == ()
    with pytest.raises(FrozenInstanceError):
        slider.end = 0  # type: ignore[misc]


def test_tick_exclusion_even_tail_and_disabled_ticks(tmp_path: Path) -> None:
    rhythm = _read(
        tmp_path,
        """
        0,0,0,2,0,L|100:0,1,52
        0,0,300,2,0,L|100:0,1,52.001
        0,0,600,2,0,L|200:0,1,200
        0,0,2000,2,6,L|100:0,2,100
        0,0,4000,2,0,L|100:0,1,52.001
        """,
        timing=f"{_RED}\n600,NaN,4,2,1,70,0,0\n2000,500,4,1,1,70,1,0\n4000,-100000,4,1,1,70,0,0",
        difficulty="SliderMultiplier:1\nSliderTickRate:2",
    )
    ticks = [(cue.object_id, cue.time) for cue in rhythm.cues if cue.kind == "tick"]
    assert ticks == [
        (1, 550),
        (3, 2250),
        (3, 2750),
        (4, 4250),
        (4, 4500),
        (4, 4750),
        (4, 5000),
        (4, 5250),
        (4, 5500),
        (4, 5750),
        (4, 6000),
        (4, 6250),
        (4, 6500),
    ]
    assert rhythm.objects[1].end == pytest.approx(560.005)
    assert rhythm.objects[4].sv == 0.1
    even_slider = rhythm.objects[3]
    assert even_slider.points[-1] == (100, 0)
    tail = even_slider.cues[-1]
    assert (tail.kind, tail.time, tail.point, tail.sound) == ("tail", 3000, (0, 0), 6)


def test_linear_length_correction(tmp_path: Path) -> None:
    rhythm = _read(
        tmp_path,
        """
        5,10,0,2,0,L|35:10|35:50,1,50
        5,10,1000,2,0,L|35:10|35:50,1,90
        5,10,2000,2,0,L|35:10|35:10,1,90
        5,10,3000,2,0,L|5:10,1,30
        5,10,4000,2,0,L|35:10,1
        """,
    )
    assert [(obj.points, obj.length) for obj in rhythm.objects] == [
        (((5, 10), (35, 10), (35, 30)), 50),
        (((5, 10), (35, 10), (35, 70)), 90),
        (((5, 10), (35, 10), (35, 10)), 30),
        (((5, 10), (5, 10)), 0),
        (((5, 10), (35, 10)), 30),
    ]


def test_segmented_bezier_and_perfect_curves(tmp_path: Path) -> None:
    rhythm = _read(
        tmp_path,
        f"""
        0,0,0,2,0,B|50:100|100:0|100:0|150:-100|200:0,1,0
        0,0,1000,2,0,P|50:100|100:0|100:0|150:-100|200:0,1,0
        100,0,2000,2,0,P|0:100|-100:0,1,{pi * 50}
        100,0,3000,2,0,P|0:-100|0:100,1,0
        0,0,4000,2,0,P|50:0|100:0,1,120
        """,
    )
    bezier, fallback, clipped, major, collinear = rhythm.objects
    assert fallback.points == bezier.points
    assert bezier.points.count((100, 0)) == 1
    assert max(y for _, y in bezier.points) == pytest.approx(50)
    assert min(y for _, y in bezier.points) == pytest.approx(-50)
    assert bezier.length == pytest.approx(295.79, abs=0.08)
    assert sum(dist(a, b) for a, b in pairwise(clipped.points)) == pytest.approx(pi * 50)
    assert dist(clipped.points[-1], (0, 100)) < 0.15
    assert major.points[1][1] < 0
    assert min(x for x, _ in major.points) < -99.9
    assert major.points[-1] == (0, 100)
    assert collinear.points == ((0, 0), (50, 0), (120, 0))


def test_circles_without_tempo_and_equal_head_times(tmp_path: Path) -> None:
    rhythm = _read(tmp_path, "32,10,-1,1,0\n21,15,-1,5,2", timing="", general="SampleSet: Drum")
    assert rhythm.active(-1, 0) == rhythm.objects
    assert rhythm.cues[0].sample == HitSample("drum", "drum", 0, 100)
    assert _read(tmp_path, "", timing="") == Rhythm(())


@pytest.mark.parametrize(
    ("hits", "timing", "difficulty", "message"),
    [
        ("0,0,0,2,0,L|25:0", _RED, "", "path and span count"),
        ("0,0,0,2,0,L|25:0,1,20", "0,-50,4,2,1,70,0,0", "", "requires an uninherited timing point"),
        ("0,0,0,3,0", _RED, "", "ambiguous hit object"),
        ("0,0,0,128,0", _RED, "", "unsupported or ambiguous hit object"),
        ("0,0,0,1", _RED, "", "expected x, y, time"),
        ("0,0,0,1,16", _RED, "", "sound mask"),
        ("0,0,0,1,0,0:0:1:101:", _RED, "", "sample volume"),
        ("0,0,0,8,0,NaN", _RED, "", "spinner end must be finite"),
        ("0,0,1,8,0,0", _RED, "", "spinner end must be at or after"),
        ("0,0,0,2,0,C|25:0,1,20", _RED, "", "unsupported slider curve"),
        ("0,0,0,2,0,B|25:0|L|0:20,1,20", _RED, "", "mixed curves are unsupported"),
        ("0,0,0,2,0,L|25:NaN,1,20", _RED, "", "y coordinate"),
        ("0,0,0,2,0,L|25:0,1,inf", _RED, "", "slider length must be finite"),
        ("0,0,0,2,0,L|25:0,0,20", _RED, "", "span count"),
        ("0,0,0,2,0,L|25:0,257,20", _RED, "", "span count"),
        ("0,0,0,2,0,L|25:0,1,20,0|0|0", _RED, "", "more edge sounds or sets"),
        ("0,0,0,2,0,L|25:0,1,20,,bad", _RED, "", "edge sample banks"),
        ("0,0,0,2,0,L|25:0,1,20", _RED, "SliderTickRate:0", "SliderTickRate must be positive"),
        ("0,0,0,2,0,L|25:0,1,20", _RED, "SliderMultiplier:inf", "SliderMultiplier must be finite"),
        ("0,0,0,2,0,L|25:0,1,20", _RED, "SliderMultiplier:1e308", "velocity must be finite"),
        ("0,0,0,2,0,L|25:0,1,20", _RED, "SliderMultiplier:1e-308", "duration is out of range"),
        ("", "inf,500", "", "timing point time must be finite"),
        ("", "0,NaN", "", "beat length must be finite"),
        ("", "0,-inf,4,1,0,100,0", "", "beat length must be finite"),
        ("", "0,0", "", "uninherited beat length must be positive"),
        ("", "0,500,4,1,0,100,2", "", "uninherited flag"),
    ],
)
def test_malformed_rows_have_source_context(
    tmp_path: Path, hits: str, timing: str, difficulty: str, message: str
) -> None:
    with pytest.raises(ValueError, match=rf"rhythm\.osu:\d+: .*{message}"):
        _read(tmp_path, hits, timing=timing, difficulty=difficulty)


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (b"osu file format v13\n[HitObjects]\n", "expected osu file format v14"),
        (b"osu file format v14\n[General]\nMode:1\n[HitObjects]\n", "expected osu!standard"),
        (b"osu file format v14\n", "missing"),
        (b"osu file format v14\n\xff", "expected a UTF-8 beatmap"),
    ],
)
def test_invalid_file(tmp_path: Path, data: bytes, message: str) -> None:
    path = tmp_path / "bad.osu"
    path.write_bytes(data)
    with pytest.raises(ValueError, match=message):
        read_rhythm(path)


def test_file_limit(tmp_path: Path) -> None:
    path = tmp_path / "oversized.osu"
    with path.open("wb") as output:
        output.truncate(8 * 1024 * 1024 + 1)
    with pytest.raises(ValueError, match=r"beatmap exceeds .* bytes"):
        read_rhythm(path)


def test_control_and_tick_limits(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="control points"):
        _read(tmp_path, f"0,0,0,2,0,L{'|1:0' * 256},1,20")
    with pytest.raises(ValueError, match="ticks across all spans"):
        _read(tmp_path, "0,0,0,2,0,L|512:0,256,512", difficulty="SliderTickRate:100")


def test_bezier_subdivision_budget(tmp_path: Path) -> None:
    # High-degree curves spend quadratic work on every subdivision.
    controls = "".join(f"|{i * 500}:{(1 - i % 2 * 2) * 100_000}" for i in range(1, 256))
    slider = f"0,0,0,2,0,B{controls},1,5\n"
    with pytest.raises(ValueError, match="Bézier subdivision exceeds"):
        _read(tmp_path, slider * 8)
