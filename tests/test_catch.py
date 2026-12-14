"""Catch timing from playable lazer 2026.1204.0 difficulties."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from beatwright.author.rhythm import Attack, Phrase, Subdivision
from beatwright.imports.beatmap import init_from_osu
from beatwright.imports.rhythm import HitSample, read_catch, read_phrase


def chart(directory: Path, rows: str, timing: str = "0,500,4,2,1,80,1,0") -> Path:
    source = directory / "map" / "flight.osu"
    source.parent.mkdir(exist_ok=True)
    source.write_text(
        f"""osu file format v14
[General]
Mode:2
[Metadata]
Artist:Test
Title:Flight
Creator:Mapper
Version:Catch
[Difficulty]
SliderMultiplier:1
SliderTickRate:1
[TimingPoints]
{timing}
[HitObjects]
{rows}
""",
        encoding="utf-8",
    )
    return source


def test_head_and_stream_have_independent_samples(tmp_path: Path) -> None:
    path = chart(
        tmp_path,
        """64,192,1000,2,14,L|464:192,3,150,2|4|8|0,0:0|0:0|2:1|0:0,0:0:0:0:
192,192,4000,1,6,0:0:0:0:fruit.wav""",
        """0,500,4,2,1,80,1,0
1006,-100,4,3,3,62,0,0
1755,-100,4,1,4,73,0,0
1756,-100,4,3,5,74,0,0
2505,-100,4,2,6,83,0,0
3255,-100,4,1,7,91,0,0""",
    )
    stream, fruit = read_catch(path).objects
    assert fruit.attack == Attack(1, 4000, "fruit", 6)
    assert fruit.sample.filename == "fruit.wav"
    assert stream.attack == Attack(0, 1000, "stream", 2, 3250, sv=1)
    assert stream.sound == 14
    assert stream.sample == HitSample("drum", "drum", 3, 62)
    nodes = [c for c in stream.children if c.cue.kind.endswith("fruit")]
    assert [c.sound for c in nodes] == [2, 4, 8, 0]
    assert [c.sample for c in nodes] == [
        HitSample("soft", "soft", 1, 80),
        HitSample("normal", "normal", 4, 73),
        HitSample("soft", "normal", 6, 83),
        HitSample("normal", "normal", 7, 91),
    ]
    droplets = [c for c in stream.children if c.cue.kind == "droplet"]
    assert [c.cue.time_ms for c in droplets] == [1500, 2000, 3000]
    assert all((c.sound, c.sample) == (14, stream.sample) for c in droplets)
    assert all(c.sample is None for c in stream.children if c.cue.kind == "tiny_droplet")


def test_stream_subdivisions_retain_order_across_cuts(tmp_path: Path) -> None:
    path = chart(tmp_path, "64,192,1000,2,0,L|464:192,2,150\n64,192,1750,1,0")
    whole = read_phrase(path, 500, 2600)
    assert len(whole.attacks) == 2 and not whole.chords
    assert whole.subdivisions[0] == Subdivision(0, 0, 1000, "head_fruit")
    cut = whole.window(1500, 2500)
    assert cut == read_phrase(path, 1500, 2500)
    assert cut.carry_in == whole.attacks[:1]
    assert cut.subdivisions[0] == Subdivision(0, 8, 1500, "droplet")
    assert [c.time_ms for c in cut.subdivisions if c.kind == "repeat_fruit"] == [1750]
    assert cut.releases == ()
    assert Phrase.from_data(json.loads(json.dumps(cut.to_data()))) == cut
    tail = whole.window(2500, 2501)
    assert not tail.attacks and not tail.sustains
    assert tail.releases == whole.attacks[:1]
    assert tail.subdivisions == (whole.subdivisions[-1],)
    assert tail.subdivisions[0].kind == "tail_fruit"
    init_from_osu(tmp_path / "wing", path, template="orbit", start_ms=2500, end_ms=2501)
    assert "FEATHERS" in (tmp_path / "wing/scenes/main.py").read_text()


@pytest.mark.parametrize(
    ("start", "length", "expected"),
    [(1000, 27.2, []), (1000, 27.4, [1050.5]), (6500.75, 27.3, [6551.25])],
)
def test_invisible_tail_boundary_spaces_tiny_droplets(
    tmp_path: Path, start: float, length: float, expected: list[float]
) -> None:
    path = chart(tmp_path, f"64,192,{start},2,0,L|464:192,1,{length}")
    ticks = read_phrase(path, 0, 8000).subdivisions
    assert [t.time_ms for t in ticks if t.kind == "tiny_droplet"] == expected
    assert len(ticks) == len(expected) + 2


@pytest.mark.parametrize(("length", "count"), [(102, 0), (102.01, 2)])
def test_reverse_span_cutoff_and_nan_inherited_point(
    tmp_path: Path, length: float, count: int
) -> None:
    path = chart(
        tmp_path,
        f"64,192,1000,2,0,L|464:192,2,{length}",
        "0,500\n500,NaN,4,1,1,100,0,0\n1300,-50,4,2,1,80,0,0",
    )
    phrase = read_phrase(path, 0, 3000)
    drops = [c.time_ms for c in phrase.subdivisions if c.kind == "droplet"]
    assert len(drops) == count
    if count:
        assert drops == pytest.approx([1500, 1520.1])


def test_shower_has_its_own_float_clock(tmp_path: Path) -> None:
    path = chart(
        tmp_path,
        """256,192,2000.75,8,4,2101.25,0:0:0:0:
256,192,2500.5,8,14,2900.75,3:2:9:35:shower.wav
256,192,3000,8,0,3000""",
    )
    first, second, empty = read_catch(path).objects
    assert [c.cue.time_ms for c in first.children] == [2000, 2050.25, 2100.5]
    assert second.sample.filename == "shower.wav"
    assert second.children[0].sample == HitSample("normal", "normal", 0, 35)
    assert not empty.children
    score = read_phrase(path, 2001, 2101)
    assert not score.attacks and len(score.sustains) == 1
    assert score.subdivisions == (
        Subdivision(0, 1, 2050.25, "banana"),
        Subdivision(0, 2, 2100.5, "banana"),
    )


def test_duplicate_endpoint_and_linear_length_fallback(tmp_path: Path) -> None:
    source = chart(tmp_path, "0,192,100,2,0,P|544:192|544:192,5,480\n0,192,13000,2,0,L|100:192,1")
    first, second = read_catch(source).objects
    assert first.attack.end_ms == 12100
    assert second.attack.end_ms == 13500


@pytest.mark.parametrize(
    "row",
    [
        "64,192,0,128,0,1000",
        "64,192,0,2,0,L|65:192,1,inf",
        "64,192,0,2,0,B|12:192,1,0",
        "64,192,0,2,0,L|65:192,257,10",
        "64,192,0,2,0,L|65:192,256,100000",
        "64,192,18000000,8,0,18000000.0001",
        "64,192,0,8,0,NaN",
    ],
)
def test_invalid_streams_and_unrepresentable_spacing_fail_before_init(
    tmp_path: Path, row: str
) -> None:
    path = chart(tmp_path, row)
    with pytest.raises(ValueError, match=r"flight\.osu:\d+:"):
        init_from_osu(tmp_path / "shot", path, template="orbit", start_ms=0, end_ms=10)
    assert not (tmp_path / "shot").exists()


def test_native_modes_and_captured_cues_are_checked(tmp_path: Path) -> None:
    source = chart(tmp_path, "0,192,0,1,0")
    source.write_text(source.read_text().replace("Mode:2", "Mode:0"))
    with pytest.raises(ValueError, match="expected osu!catch"):
        read_catch(source)
    with pytest.raises(ValueError, match="parent"):
        Phrase(
            "catch", 0, 20, (Attack(1, 0, "fruit"),), subdivisions=(Subdivision(1, 0, 1, "banana"),)
        )
    with pytest.raises(ValueError, match="stream"):
        Phrase("catch", 0, 20, (Attack(1, 0, "stream"),))
    with pytest.raises(ValueError, match="subdivision"):
        Phrase("catch", 0, 20, (), subdivisions=(Subdivision(1, 0, 1, "roll_tick"),))
