"""Run the first-scene and timed-lyrics examples through a captured build."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from beatwright.compiler.config import configure_scenes
from beatwright.compiler.registry import CodeRegistry, PublishedBuild
from beatwright.project import add_track, import_timing, init_project
from beatwright.project.assets import import_font
from beatwright.project.canvas import canvas_size
from beatwright.render.frames import render_still

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[1]


def build_example(project: Path) -> PublishedBuild:
    registry = CodeRegistry(project)
    registry.refresh()
    assert not registry.errors, registry.errors
    return registry.acquire()


def test_first_scene_moves_with_preview_time(tmp_path: Path) -> None:
    project = tmp_path / "First scene"
    init_project(project, "First scene", scaffold=True)
    build = build_example(project)
    before = build.draw_frame("main", 0)["drawables"][0]
    middle = build.draw_frame("main", 1000)["drawables"][0]
    assert before["center_x"] == 380
    assert middle["center_x"] == 480
    assert middle["center_y"] == 270


def test_timed_lyrics_tracks_captured_cue_windows(tmp_path: Path) -> None:
    project = tmp_path / "歌詞の時間"
    init_project(project, "Timed lyrics")
    track = add_track(project, 0, "歌詞", language="ja")["track"]["id"]
    import_timing(project, 1, track, ROOT / "examples/timed-lyrics/timing.json")
    import_font(project, 2, "jp", ROOT / "examples/timed-lyrics/font/NotoSansCJKjp-Regular.otf")
    shutil.copyfile(ROOT / "examples/timed-lyrics/main.py", project / "scenes/main.py")
    configure_scenes(project, 3, ["scenes.main"], timeout_seconds=20)
    build = build_example(project)
    first = build.draw_frame("timed-lyrics", 100)["drawables"]
    gap = build.draw_frame("timed-lyrics", 570)["drawables"]
    second = build.draw_frame("timed-lyrics", 700)["drawables"]
    assert len(first) == len(second) == 1
    assert first[0]["id"] != second[0]["id"]
    assert gap == []


def test_still_renders_the_sampled_build(tmp_path: Path) -> None:
    project = tmp_path / "First scene"
    init_project(project, "First scene", scaffold=True)
    build = build_example(project)
    output = tmp_path / "first.svg"
    result = render_still(
        build.root,
        1000,
        output,
        frames=build.draw_frames(1000),
        canvas=canvas_size(build.project),
    )
    assert (result["width"], result["height"]) == (960, 540)
    assert output.read_text(encoding="utf-8").startswith("<svg")
