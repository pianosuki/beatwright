"""Native drum cues checked against playable lazer 2026.1204.0 fixtures."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from beatwright.author.rhythm import Attack, Drum, Phrase, Subdivision
from beatwright.imports.beatmap import init_from_osu
from beatwright.imports.rhythm import HitSample, read_phrase, read_taiko


def chart(
    directory: Path,
    rows: str,
    *,
    timing: str = "0,500,4,2,1,80,1,0",
    settings: str = "SliderMultiplier:1",
) -> Path:
    source = directory / "map" / "drum.osu"
    source.parent.mkdir(exist_ok=True)
    source.write_text(
        f"""osu file format v14
[General]
Mode:1
[Metadata]
Title:Test
Artist:Test
Creator:Test
Version:Drums
[Difficulty]
{settings}
[TimingPoints]
{timing}
[HitObjects]
{rows}
""",
        encoding="utf-8",
    )
    return source


def test_native_drum_masks_keep_additions_with_a_custom_file(tmp_path: Path) -> None:
    rows = "\n".join(f"64,192,{100 + i * 100},1,{i},0:0:0:0:rim.wav" for i in range(16))
    drum = read_taiko(chart(tmp_path, rows))
    assert [n.attack.sound for n in drum.objects] == list(range(16))
    assert [n.attack.drum for n in drum.objects] == [
        Drum("centre" if i in (0, 1, 4, 5) else "rim", i in (4, 5, 6, 7, 12, 13, 14, 15))
        for i in range(16)
    ]
    assert all(n.sample == HitSample("soft", "soft", 1, 80, "rim.wav") for n in drum.objects)


def test_roll_uses_object_mask_and_sample_point_at_six_ms(tmp_path: Path) -> None:
    path = chart(
        tmp_path,
        """64,192,1000,2,4,L|140:192,1,111,8|2,0:0|2:1,3:2:9:35:abc.wav
64,192,1800,2,0,L|140:192,1,100,4|2,0:0|2:1,0:0:9:35:abc.wav
64,192,2500,1,10,0:0:0:0:custom.wav
256,192,3000,8,4,4500,0:0:0:0:""",
        timing="""0,500,4,1,2,60,1,0
1006,-50,4,2,3,70,0,0
1806,-100,4,3,4,91,0,0
4505,-50,4,2,2,55,0,0""",
    )
    roll, short, tap, swell = read_taiko(path).objects
    assert roll.attack == Attack(0, 1000, "roll", 4, 1555, drum=Drum(strong=True))
    assert roll.sample == HitSample("drum", "soft", 3, 70)
    assert [t.time_ms for t in roll.ticks] == [1000, 1125, 1250, 1375, 1500]
    assert short.attack == Attack(1, 1800, "roll", 0, 2050, drum=Drum())
    assert short.scroll_speed == 2
    assert short.sample == HitSample("drum", "drum", 4, 91)
    assert tap.attack.drum == Drum("rim")
    assert swell.sample == HitSample("soft", "soft", 2, 55)
    assert swell.attack.drum == Drum(required_hits=12)
    assert swell.ticks == ()


def test_roll_ticks_keep_their_parent_across_cuts(tmp_path: Path) -> None:
    source = chart(
        tmp_path,
        """64,192,2000,2,0,L|264:192,2,200,8|0|2
256,192,4250,8,0,5250,0:0:0:0:
64,192,2000,1,6""",
    )
    full = read_phrase(source, 0, 6000)
    assert [n.kind for n in full.attacks] == ["roll", "hit", "swell"]
    assert len(full.chords) == 1
    assert [n.source_id for n in full.chords[0]] == [0, 2]
    assert len(full.subdivisions) == 17
    assert full.subdivisions[0] == Subdivision(0, 0, 2000, "roll_tick")
    assert full.subdivisions[-1] == Subdivision(0, 16, 4000, "roll_tick")
    cut = full.window(2200, 4000)
    assert cut == read_phrase(source, 2200, 4000)
    assert cut.attacks == cut.chords == cut.releases == ()
    assert cut.sustains == cut.carry_in == (full.attacks[0],)
    assert [tick.index for tick in cut.subdivisions] == list(range(2, 16))
    assert full.window(4000, 4001).releases == (full.attacks[0],)
    assert full.window(4250, 5250).subdivisions == ()
    assert full.attacks[2].drum == Drum(required_hits=8)
    assert Phrase.from_data(json.loads(json.dumps(cut.to_data()))) == cut


def test_late_tick_without_an_active_roll_is_still_addressable(tmp_path: Path) -> None:
    source = chart(tmp_path, "64,192,0,2,4,L|214:192,1,93.7", timing="0,640")
    score = read_phrase(source, 0, 1000)
    assert score.attacks[0].end_ms == 599
    late = score.window(600, 641)
    assert late == read_phrase(source, 600, 641)
    assert late.attacks == late.carry_in == late.releases == ()
    assert late.subdivisions == (Subdivision(0, 4, 640, "roll_tick"),)
    assert not late.window(600, 640).subdivisions


@pytest.mark.parametrize(("distance", "count"), [(12.5, 1), (12.7, 2)])
def test_half_tick_cutoff_is_strict(tmp_path: Path, distance: float, count: int) -> None:
    path = chart(tmp_path, f"64,192,1000,2,0,L|264:192,1,{distance}", timing="0,640")
    assert len(read_taiko(path).objects[0].ticks) == count


@pytest.mark.parametrize(("rate", "spacing"), [(3, 500 / 3), (1, 125), (2, 125), (4, 125)])
def test_roll_beat_is_fixed_at_onset(tmp_path: Path, rate: int, spacing: float) -> None:
    source = chart(
        tmp_path,
        "64,192,0,2,0,L|264:192,1,200",
        timing="0,500\n100,400",
        settings=f"SliderMultiplier:1\nSliderTickRate:{rate}",
    )
    (roll,) = read_taiko(source).objects
    assert roll.attack.end_ms == 1000
    assert roll.ticks[2].time_ms == 2 * spacing


def test_fractional_tick_and_release_share_one_delivery_millisecond(tmp_path: Path) -> None:
    source = chart(
        tmp_path,
        "110,190,200,2,0,B|160:150|200:190,1,140.1",
        timing="0,468.75",
        settings="SliderMultiplier:1.4\nSliderTickRate:3",
    )
    phrase = read_phrase(source, 100, 800)
    assert [t.time_ms for t in phrase.subdivisions] == [200, 356.25, 512.5, 668.75]
    assert phrase.releases[0].end_ms == 669


@pytest.mark.parametrize(("od", "count"), [(0, 4), (5, 8), (10, 12)])
def test_swell_quota_has_no_pulse_train(tmp_path: Path, od: int, count: int) -> None:
    path = chart(tmp_path, "256,192,1000,8,0,2000", settings=f"OverallDifficulty:{od}")
    cut = read_phrase(path, 1100, 1800)
    assert cut.sustains[0].drum == Drum(required_hits=count)
    assert not cut.subdivisions and not cut.attacks
    init_from_osu(tmp_path / "shot", path, template="orbit", start_ms=1100, end_ms=1800)
    assert "RIBS" in (tmp_path / "shot/scenes/main.py").read_text()


@pytest.mark.parametrize(
    "row",
    [
        "0,0,10,2,0",
        "0,0,10,128,4,320",
        "0,0,10,8,0,NaN",
        "0,0,10,2,0,B|100:3,1,NaN",
        "0,0,10,2,0,L|25:3,256,131072",
    ],
)
def test_unsupported_and_oversized_objects_fail_before_scaffolding(
    tmp_path: Path, row: str
) -> None:
    source = chart(tmp_path, row)
    with pytest.raises(ValueError, match=r"drum\.osu:\d+:"):
        init_from_osu(tmp_path / "draft", source, template="orbit", start_ms=10, end_ms=500)
    assert not (tmp_path / "draft").exists()


def test_subdivision_validation_is_shared_by_positionless_sources() -> None:
    cue = Subdivision(7, 5, 10.125, "overtone")
    score = Phrase.select("example.wind", [], 10, 20, subdivisions=[cue])
    assert Phrase.from_data(score.to_data()) == score
    for bad in [{"index": True}, {"time_ms": float("nan")}, {"parent_id": -1}, {"time_ms": 20}]:
        data = score.to_data()
        data["subdivisions"][0].update(bad)
        with pytest.raises(ValueError):
            Phrase.from_data(data)
    with pytest.raises(ValueError, match="increasing"):
        Phrase.select("example.wind", [], 10, 20, subdivisions=[cue, cue])
