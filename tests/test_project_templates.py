"""Exercise the tempo and map-rhythm starters through their normal build paths."""

from __future__ import annotations

import json
import shutil
from fractions import Fraction
from pathlib import Path
from zipfile import ZipFile

import pytest

from beatwright.author.rhythm import Phrase
from beatwright.compiler.registry import PublishedBuild, export_build
from beatwright.imports.beatmap import init_from_osu
from beatwright.imports.refresh import refresh_rhythm
from beatwright.imports.rhythm import native_rulesets
from beatwright.project import init_project
from beatwright.targets.osu.export import build_osu
from beatwright.targets.osu.readback import load_delivery, render_loaded_frame
from beatwright.targets.video.export import VideoProfile, build_video


def _chart(mode: int, rows: str) -> str:
    return f"""osu file format v14
[General]
Mode:{mode}
[Difficulty]
CircleSize:4
SliderMultiplier:1
[TimingPoints]
0,500,4,1,0,100,1,0
[HitObjects]
{rows}
"""


def _map(tmp_path: Path, mode: int, rows: str) -> Path:
    source = tmp_path / "mapset" / "score.osu"
    source.parent.mkdir()
    source.write_text(_chart(mode, rows))
    return source


def _opacity(build: PublishedBuild, time: int | Fraction) -> float:
    drawables = build.draw_frame("main", time)["drawables"]
    assert isinstance(drawables, list) and len(drawables) <= 1
    return float(drawables[0]["opacity"]) if drawables else 0


@pytest.mark.parametrize(
    ("mode", "ruleset", "rows", "attacks", "rests"),
    [
        (0, "osu", "64,192,211,2,0,L|164:192,2,100\n64,192,1350,8,0,1450", (), (711, 1211, 1350)),
        (1, "taiko", "64,192,211,1,0\n64,192,411,2,0,L|164:192,2,100", (411,), (536, 1411)),
        (
            2,
            "catch",
            "64,192,211,2,0,L|164:192,2,100\n64,192,1450,8,0,1650",
            (1450,),
            (711, 1211, 1600),
        ),
        (
            3,
            "mania",
            "64,192,211,128,0,1150\n320,192,211,1,0\n64,192,50,128,0,180",
            (),
            (100, 180, 1150),
        ),
    ],
)
def test_map_rhythm_fades_once_at_each_native_attack(
    tmp_path: Path,
    mode: int,
    ruleset: str,
    rows: str,
    attacks: tuple[int, ...],
    rests: tuple[int, ...],
) -> None:
    source = _map(tmp_path, mode, rows + "\n448,192,215,1,2\n448,192,1898,1,0\n448,192,1900,1,0")
    project = tmp_path / "pulse"
    result = init_from_osu(
        project, source, template="map-rhythm", start_ms=100, end_ms=1900, ruleset=ruleset
    )
    assert "timeline_build" not in result and not result["imported_assets"]
    phrase = Phrase.from_data(json.loads((project / "data/phrase.json").read_text()))
    assert phrase.attack_times == (211, 215, *attacks, 1898)
    with export_build(project) as build:
        for time in phrase.attack_times:
            assert _opacity(build, int(time)) == 1
        for time in (*rests, 210, 1900):
            assert _opacity(build, time) == 0
        assert _opacity(build, 213) == _opacity(build, 1899) == 0.5


def test_archive_pulse_exports_a_single_sprite_at_song_times(tmp_path: Path) -> None:
    source = tmp_path / "set.osz"
    with ZipFile(source, "w") as archive:
        archive.writestr("a.osu", _chart(0, ""))
        archive.writestr(
            "songs/mania/keys.osu", _chart(3, "64,192,211,1,0\n320,192,211,1,0\n448,192,215,1,0")
        )
    project = tmp_path / "rhythm"
    init_from_osu(
        project,
        source,
        template="map-rhythm",
        difficulty="songs/mania/keys.osu",
        start_ms=100,
        end_ms=400,
    )
    receipt = json.loads((project / "sources/rhythm.json").read_text())
    assert receipt["member"] == "songs/mania/keys.osu"
    output = tmp_path / "osu"
    build_osu(project, output, allow_static_bake=False)
    sprites, textures = load_delivery(output)
    try:
        assert len(sprites) == 1
        for time, alpha in (
            (100, 0),
            (210, 0),
            (211, 255),
            (213, 128),
            (215, 255),
            (275, 128),
            (335, 0),
            (400, 0),
        ):
            with render_loaded_frame(sprites, textures, time, transparent=True) as frame:
                assert frame.getpixel((480, 270))[3] == alpha
    finally:
        for texture in textures.values():
            texture.close()


@pytest.mark.skipif(
    not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="FFmpeg unavailable"
)
def test_empty_window_with_carry_in_can_render_without_audio(tmp_path: Path) -> None:
    source = _map(tmp_path, 3, "64,192,250,128,0,650")
    project = tmp_path / "rest"
    init_from_osu(project, source, template="map-rhythm", start_ms=500, end_ms=750)
    phrase = Phrase.from_data(json.loads((project / "data/phrase.json").read_text()))
    assert not phrase.attack_times and phrase.carry_in == phrase.releases
    assert len(phrase.carry_in) == 1
    with export_build(project) as build:
        assert _opacity(build, 500) == _opacity(build, 650) == 0
    result = build_video(
        project,
        tmp_path / "video",
        VideoProfile(width=128, height=72, fps=20),
        start_ms=500,
        end_ms=750,
    )
    assert result["frame_window_ms"] == [500, 750]
    assert result["frame_count"] == 5


def test_refresh_and_duration_edit_change_the_saved_pulse(tmp_path: Path) -> None:
    row = "64,192,211.25,1,0"
    source = _map(tmp_path, 3, row)
    project = tmp_path / "pulse"
    init_from_osu(project, source, template="map-rhythm", start_ms=100, end_ms=500)
    module = project / "scenes/main.py"
    module.write_text(module.read_text().replace("PULSE_MS = 120", "PULSE_MS = 40"))
    path = project / "data/phrase.json"
    local = json.loads(path.read_text())
    local["attacks"][0]["sound"] = 8
    path.write_text(json.dumps(local))
    source.write_text(_chart(3, "64,192,150,1,0\n" + row))
    with export_build(project) as build:
        assert _opacity(build, 150) == _opacity(build, 211) == 0
        assert _opacity(build, Fraction("211.25")) == 1
        assert _opacity(build, Fraction("231.25")) == 0.5
        assert _opacity(build, Fraction("251.25")) == 0

    report = refresh_rhythm(project, source)
    proposal = tmp_path / "next"
    refresh_rhythm(project, source, output=proposal, accept=report["review_sha256"])
    path.write_bytes((proposal / "data/phrase.json").read_bytes())
    adopted = Phrase.from_data(json.loads(path.read_text()))
    assert [(n.time_ms, n.sound) for n in adopted.attacks] == [(150, 0), (211.25, 8)]
    with export_build(project) as build:
        assert _opacity(build, 150) == 1
        assert _opacity(build, 190) == 0


def test_template_requirements_and_legacy_bars(tmp_path: Path) -> None:
    source = tmp_path / "score.osu"
    source.write_text(_chart(0, ""))
    project = tmp_path / "rhythm"
    with pytest.raises(ValueError, match="--start-ms"):
        init_from_osu(project, source, template="map-rhythm")
    with pytest.raises(ValueError, match="captured beatmap window"):
        init_project(project, "Rhythm", scaffold=True, template="map-rhythm")
    assert not project.exists()

    legacy, current = tmp_path / "bars", tmp_path / "beat-timing"
    init_project(legacy, "Legacy", scaffold=True, template="bars")
    init_project(current, "Timing", scaffold=True, template="beat-timing")
    assert (legacy / "scenes/main.py").read_bytes() == (current / "scenes/main.py").read_bytes()

    for mode in native_rulesets():
        assert "orbit" not in mode
        assert mode["map_rhythm"] == {"starter": "map-rhythm", "requires_attack": False}


def test_rest_leaves_the_beat_timing_bars_ticking(tmp_path: Path) -> None:
    source = _map(tmp_path, 0, "")
    timing, rhythm = tmp_path / "timing", tmp_path / "rhythm"
    init_from_osu(timing, source, template="beat-timing")
    init_from_osu(rhythm, source, template="map-rhythm", start_ms=500, end_ms=1500)
    module = timing / "scenes/main.py"
    module.write_text(module.read_text().replace("START_MS = 0", "START_MS = 500"))

    with export_build(timing) as bars, export_build(rhythm) as pulse:
        before = bars.draw_frame("main", 499)["drawables"]
        first = bars.draw_frame("main", 500)["drawables"]
        second = bars.draw_frame("main", 1000)["drawables"]
        assert not before and first and second and first != second
        assert _opacity(pulse, 500) == _opacity(pulse, 1000) == 0


def test_pulse_rounding_requires_explicit_merges_and_preserves_the_window() -> None:
    from beatwright.author.rhythm import Attack

    phrase = Phrase(
        "osu",
        200,
        300,
        tuple(Attack(i, t, "circle") for i, t in enumerate((211.25, 211.25, 211.49, 212.5))),
    )
    exact = phrase.pulse_times()
    assert exact == (Fraction(845, 4), Fraction(21149, 100), Fraction(425, 2))
    with pytest.raises(ValueError, match="Distinct attacks round to 211"):
        phrase.pulse_times(rounding="nearest")
    assert phrase.pulse_times(rounding="nearest", collisions="merge") == (211, 213)
    assert phrase.pulse_times() == exact
    outside = Phrase("osu", 200, 300, (Attack(0, 299.5, "circle"),))
    with pytest.raises(ValueError, match="outside the window"):
        outside.pulse_times(rounding="nearest", collisions="merge")
    assert Phrase("osu", 200, 300, ()).pulse_times(rounding="nearest") == ()


def test_fractional_pulse_keeps_exact_song_time_until_author_rounds(tmp_path: Path) -> None:
    from beatwright.targets.osu.export import estimate_osu

    song = _map(tmp_path, 3, "64,192,211.25,1,0\n192,192,331.5,1,0\n320,192,360,1,0")
    project = tmp_path / "pulse"
    init_from_osu(project, song, template="map-rhythm", start_ms=100, end_ms=360)
    scene = project / "scenes/main.py"
    capture = project / "data/phrase.json"
    original = capture.read_bytes()
    with export_build(project) as build:
        assert _opacity(build, 211) == 0
        assert _opacity(build, Fraction(845, 4)) == 1
        assert _opacity(build, Fraction(663, 2)) == 1
        assert _opacity(build, 360) == 0
    refusal = estimate_osu(project, allow_static_bake=False)
    assert not refusal["ready"] and refusal["code"] == "unsupported_target"
    assert "integer millisecond" in refusal["issue"]
    scene.write_text(
        scene.read_text()
        .replace("phrase.pulse_times()", 'phrase.pulse_times(rounding="nearest")')
        .replace("FINISH_LAST_PULSE = False", "FINISH_LAST_PULSE = True")
    )
    output = tmp_path / "board"
    build_osu(project, output, allow_static_bake=False)
    assert capture.read_bytes() == original
    with export_build(project) as build:
        assert _opacity(build, 211) == 1
        assert _opacity(build, 331) == 0
        assert _opacity(build, 332) == 1
        assert _opacity(build, 392) == 0.5
        assert _opacity(build, 452) == 0
    text = next(output.glob("*.osb")).read_text()
    assert "_F,0,332,452,1.0,0" in text and "_F,0,360," not in text
