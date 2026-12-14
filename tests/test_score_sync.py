"""Check the generated project, shared score and camera."""

from __future__ import annotations

import hashlib
import math
import sys
import wave
from collections.abc import Iterator
from fractions import Fraction
from importlib import import_module
from pathlib import Path
from runpy import run_path
from types import ModuleType
from typing import NoReturn

import pytest
from PIL import Image


@pytest.fixture
def starter(monkeypatch: pytest.MonkeyPatch) -> Iterator[ModuleType]:
    """Use the example's import path, as when running start.py from its ZIP."""
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "examples/score-sync"))
    names = (
        "start",
        "prepare",
        "template",
        "template.scenes",
        "template.scenes.animation",
        "template.scenes.score",
    )
    for name in names:
        monkeypatch.delitem(sys.modules, name, raising=False)
    try:
        yield import_module("start")
    finally:
        for name in names:
            sys.modules.pop(name, None)


def test_setup_stages_the_scene_and_its_media(starter: ModuleType, tmp_path: Path) -> None:
    """Check that setup puts the media, clock and timeline module in the new project."""
    directory = tmp_path / "Score Sync project"
    from beatwright.project import load_project

    revision = starter.create_project(directory)
    media = directory / "media"
    project, _ = load_project(directory)
    assert project["revision"] == revision
    assert project["name"] == "Score Sync"
    assert directory / project["media"]["audio_path"] == media / "score.wav"
    assert project["tempo_map"][0]["quarter_ms"] == "625"
    assert project["imported_assets"]["pixel"]["width"] == 1
    assert project["scene_build"]["entries"] == ["scenes.main"]
    assert project["scene_build"]["timeout_seconds"] == 180
    assert project["timeline_build"]["module"] == "scenes.main"
    with wave.open(str(media / "score.wav"), "rb") as score:
        assert (score.getnchannels(), score.getframerate(), score.getnframes()) == (
            2,
            44100,
            882000,
        )
        opening = score.readframes(110250)
        assert any(opening)
    assert hashlib.sha256((media / "score.wav").read_bytes()).hexdigest() == (
        "c5657cbdde716cc8614e1204effabae00ac33cf282fc1a2b94c6998c2699db88"
    )
    preview_audio = tmp_path / "opening.wav"
    import_module("prepare").synthesize(preview_audio, opening_bar=True)
    with wave.open(str(preview_audio), "rb") as score:
        assert score.getnframes() == 110250
        assert score.readframes(110250) == opening
    assert (directory / "scenes/score.py").read_bytes() == (
        starter.HERE / "template/scenes/score.py"
    ).read_bytes()
    with Image.open(media / "pixel.png") as pixel:
        assert pixel.size == (1, 1) and pixel.getpixel((0, 0)) == (255, 255, 255, 255)
    assert (directory / "scenes/main.py").read_bytes() == (
        starter.HERE / "template/scenes/animation.py"
    ).read_bytes()


def test_triplets_and_duplets_share_one_exact_score(starter: ModuleType) -> None:
    """Keep the cross-rhythm in the second half and its off-frame onsets."""
    score = import_module("template.scenes.score")
    assert starter.BPM == 96 and starter.DURATION_MS == 20_000
    times = [beat * 60_000 / score.BPM for beat in score.ATTACKS]
    assert len(times) == len(set(map(round, times))) == 90
    assert times[:4] == [0, Fraction(625, 3), Fraction(1250, 3), 625]
    assert sum(t.denominator > 1 for t in times) == 60
    assert sum((t * 60 / 1000).denominator > 1 for t in times) == 49
    assert [t for t in score.ATTACKS if 21 <= t < 22] == [
        21,
        Fraction(64, 3),
        Fraction(43, 2),
        Fraction(65, 3),
    ]


def test_pitch_edit_preserves_onsets_and_only_changes_nearby_motion(
    starter: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("geomotif.spatial")
    score = import_module("template.scenes.score")
    animation = import_module("template.scenes.animation")
    from beatwright.author import Canvas, at_ms
    from beatwright.author.paths import capture_paths

    source = Path(score.__file__).read_text(encoding="utf-8")
    edited_score = tmp_path / "score.py"
    edited_score.write_text(
        source.replace("play(0, 3, (61, 64, 69,", "play(0, 3, (61, 72, 69,"),
        encoding="utf-8",
    )
    edited = run_path(str(edited_score))
    assert edited["ATTACKS"] == score.ATTACKS
    assert edited["MELODY"][:1] == score.MELODY[:1]
    assert edited["MELODY"][1] == (Fraction(1, 3), 72, score.MELODY[1][2])
    assert edited["MELODY"][2:] == score.MELODY[2:]

    draw = animation.path_drawing(Fraction(starter.DURATION_MS))
    project = animation.projection(Fraction(starter.DURATION_MS))

    def frame(ms: int) -> str:
        clip = capture_paths(
            draw, canvas=Canvas(960, 540), during=(at_ms(ms), at_ms(ms + 1)), fps=1
        )
        return hashlib.sha256(clip.render(ms, width=1280)).hexdigest()

    opening_frame = frame(250)
    assert opening_frame == "41475b04ecef214ee50e7c419d31430adb2e5b65e55c1a13eda70e8edec45784"
    assert frame(10000) == "75430c7d36918410fa69f966813faf1c011dbc67651903f2fd94d69f73108cfc"
    ripple, later = tuple(project(Fraction(250))), tuple(project(Fraction(2500)))
    later_frame = frame(2500)
    monkeypatch.setattr(animation, "MELODY", edited["MELODY"])
    assert frame(250) != opening_frame
    assert tuple(project(Fraction(250))) != ripple
    assert frame(2500) == later_frame
    assert tuple(project(Fraction(2500))) == later


def test_existing_project_is_refused(
    starter: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Keep an existing directory and its contents safe even before the package check."""
    original = tmp_path / "keep.txt"
    original.write_text("keep me", encoding="utf-8")

    def check() -> NoReturn:
        pytest.fail("Installation check ran for an occupied destination")

    monkeypatch.setattr(starter, "_check_installation", check)
    monkeypatch.setattr(sys, "argv", ["start.py", str(tmp_path)])
    assert starter.main() == 1
    assert "Already exists" in capsys.readouterr().err
    assert original.read_text(encoding="utf-8") == "keep me"


def test_failed_compile_has_a_retry_command(
    starter: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Keep the user's configured project available after a compile failure."""
    directory = tmp_path / "score-sync"

    def check() -> None:
        pass

    def fail(project: Path, revision: int) -> NoReturn:
        assert project == directory and revision == 7
        raise ValueError("timeline failed")

    monkeypatch.setattr(starter, "_check_installation", check)

    def create(directory: Path, *, paths: bool = False) -> int:
        assert not paths
        directory.mkdir()
        return 7

    monkeypatch.setattr(starter, "create_project", create)
    monkeypatch.setattr("beatwright.build.compile_timeline", fail)
    monkeypatch.setattr(sys, "argv", ["start.py", str(directory)])
    assert starter.main() == 1
    output = capsys.readouterr()
    assert f"beatwright timeline compile {directory} --revision current" in output.out
    assert "timeline failed" in output.err
    assert directory.is_dir()


def test_half_sweep_changes_projected_motion(
    starter: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Move real screen endpoints while preserving the first pose and edge IDs."""
    pytest.importorskip("geomotif.spatial")
    animation = import_module("template.scenes.animation")
    project = animation.projection(Fraction(starter.DURATION_MS))
    turn = Fraction(starter.DURATION_MS, 4)
    opening = tuple(project(Fraction(0)))
    full = tuple(project(turn))
    monkeypatch.setattr(animation, "ORBIT_SWEEP", 0.42)
    narrow = tuple(project(turn))
    assert len(opening) == len(full) == len(narrow) == 628
    assert tuple(project(Fraction(0))) == opening
    assert [edge[:2] for edge in full] == [edge[:2] for edge in narrow]
    assert (
        max(math.dist(left[2][:2], right[2][:2]) for left, right in zip(full, narrow, strict=True))
        > 20
    )


def test_missing_camera_reports_the_archive_install_before_creating_a_project(
    starter: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project = tmp_path / "test"
    monkeypatch.setattr(starter, "HERE", tmp_path)
    (tmp_path / "requirements.txt").write_text("geomotif==1.4.0\n")
    monkeypatch.setitem(sys.modules, "geomotif.spatial", None)
    monkeypatch.setattr(sys, "argv", ["start.py", str(project)])
    assert starter.main() == 1
    error = capsys.readouterr().err
    assert "requirements.txt" in error and "Geomotif 1.4.0" in error
    assert not project.exists()
