"""The command line rejects unusable options before touching a project."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from beatwright.compiler.config import configure_scenes
from beatwright.project import init_project

pytestmark = pytest.mark.integration

BEATMAP = """osu file format v14
[General]
AudioFilename: song.wav
[Metadata]
Title: Example
[TimingPoints]
0,500,4,2,1,60,1,0
"""


def cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "beatwright.cli", *args, "--json"],
        capture_output=True,
        text=True,
        timeout=60,
    )


def error(result: subprocess.CompletedProcess[str]) -> str:
    return json.loads(result.stderr)["error"]["message"]


def test_version_is_printed() -> None:
    result = cli("--version")
    assert result.returncode == 0
    assert result.stdout.strip().startswith("beatwright ")
    plain = subprocess.run(
        [sys.executable, "-m", "beatwright.cli", "--version"],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    assert plain.stdout == result.stdout


def test_parser_leaves_rhythm_and_rendering_unloaded() -> None:
    code = (
        "import sys; from beatwright.cli import build_parser; build_parser(); "
        "assert 'beatwright.imports.rhythm' not in sys.modules; "
        "assert 'beatwright.author' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True, timeout=60)


def test_init_rejects_a_zero_tempo(tmp_path: Path) -> None:
    result = cli("init", str(tmp_path / "project"), "--bpm", "0")
    assert result.returncode == 1
    assert "positive" in error(result)


def test_init_rejects_audio_options_with_from_osu(tmp_path: Path) -> None:
    beatmap = tmp_path / "song.osu"
    beatmap.write_text(BEATMAP, encoding="utf-8")
    result = cli("init", str(tmp_path / "project"), "--from-osu", str(beatmap), "--bpm", "140")
    assert result.returncode == 1
    assert "do not apply" in error(result)


def test_init_rejects_a_missing_audio_file(tmp_path: Path) -> None:
    result = cli("init", str(tmp_path / "project"), "--audio", str(tmp_path / "missing.wav"))
    assert result.returncode == 1
    assert "does not exist" in error(result)


def test_compile_timeline_rejects_a_stale_revision_before_building(tmp_path: Path) -> None:
    project = tmp_path / "project"
    cli("init", str(project))
    result = cli("compile-timeline", str(project), "--revision", "99")
    assert result.returncode == 4
    assert json.loads(result.stderr)["error"]["code"] == "stale_revision"
    assert not (project / "timeline").exists()


def test_preview_rejects_an_out_of_range_port(tmp_path: Path) -> None:
    project = tmp_path / "project"
    cli("init", str(project))
    result = cli("preview", str(project), "--port", "70000")
    assert result.returncode == 2
    assert "between 0 and 65535" in result.stderr


def test_init_writes_a_gitignore_and_runnable_scaffold(tmp_path: Path) -> None:
    project = tmp_path / "first-scene"
    result = cli("init", str(project))
    assert result.returncode == 0
    assert (project / ".gitignore").read_text().splitlines() == [
        "build/",
        ".cache/",
        "playback/",
        ".transaction.json",
        ".project.backup.json",
        ".lyrics.backup.json",
    ]
    assert "Rect(" in (project / "scenes" / "main.py").read_text()
    data = json.loads(result.stdout)["data"]
    assert data["name"] == "first-scene"
    assert data["path"].endswith("first-scene")


def test_preview_requires_trust_before_compiling(tmp_path: Path) -> None:
    project = tmp_path / "project"
    cli("init", str(project))
    result = cli("preview", str(project), "--port", "0")
    assert result.returncode == 1
    message = error(result)
    assert "--trust" in message
    assert "--timeline " in message and "--timeline-sha256" in message


def test_validate_reports_missing_media_and_scene_syntax(tmp_path: Path) -> None:
    project = tmp_path / "project"
    cli("init", str(project))
    (project / "scenes").mkdir(exist_ok=True)
    (project / "scenes" / "main.py").write_text("def build(:\n", encoding="utf-8")
    document = json.loads((project / "project.json").read_text())
    document["media"]["audio_path"] = "media/missing.wav"
    (project / "project.json").write_text(json.dumps(document), encoding="utf-8")
    result = cli("validate", str(project))
    assert result.returncode == 3
    issues = json.loads(result.stdout)["data"]["issues"]
    kinds = {issue["kind"] for issue in issues}
    assert "missing_media" in kinds
    assert "scene_syntax" in kinds


def test_doctor_does_not_create_a_lock_in_a_foreign_directory(tmp_path: Path) -> None:
    directory = tmp_path / "elsewhere"
    directory.mkdir()
    result = cli("doctor", str(directory))
    assert result.returncode == 1
    assert "Not a Beatwright project" in error(result)
    assert not (directory / ".project.lock").exists()


def test_set_scenes_keeps_declared_roots(tmp_path: Path) -> None:
    project = tmp_path / "project"
    assert cli("init", str(project)).returncode == 0
    first = cli(
        "set-scenes",
        str(project),
        "scenes.main",
        "--root",
        "scenes",
        "--root",
        "shared",
        "--revision",
        "0",
    )
    assert first.returncode == 0, first.stderr
    second = cli("set-scenes", str(project), "scenes.main", "--revision", "1")
    assert second.returncode == 0, second.stderr
    inspected = json.loads(cli("inspect", str(project)).stdout)["data"]
    assert inspected["project"]["scene_build"]["roots"] == ["scenes", "shared"]


def test_set_output_profile_clears_a_value_with_json_null(tmp_path: Path) -> None:
    project = tmp_path / "project"
    assert cli("init", str(project)).returncode == 0
    first = cli(
        "set-output-profile", str(project), "osu", '{"budget_bytes": 1000}', "--revision", "0"
    )
    assert first.returncode == 0, first.stderr
    second = cli(
        "set-output-profile", str(project), "osu", '{"budget_bytes": null}', "--revision", "1"
    )
    assert second.returncode == 0, second.stderr
    profile = json.loads(cli("inspect", str(project)).stdout)["data"]["project"]["settings"][
        "output_profiles"
    ]["osu"]
    assert profile["budget_bytes"] is None


def test_build_rejects_video_options_for_osu(tmp_path: Path) -> None:
    project = tmp_path / "project"
    assert cli("init", str(project)).returncode == 0
    result = cli(
        "build",
        str(project),
        "--target",
        "osu",
        "--output",
        str(tmp_path / "out"),
        "--fps",
        "60",
    )
    assert result.returncode == 1
    assert "video or playback delivery" in error(result)


def test_init_rejects_a_bad_signature(tmp_path: Path) -> None:
    result = cli("init", str(tmp_path / "project"), "--signature", "4")
    assert result.returncode == 1
    assert "numerator/denominator" in error(result)


def test_plan_lists_every_refusal_it_already_knows(tmp_path: Path) -> None:
    project = tmp_path / "needs-timeline"
    init_project(project, "Needs timeline")
    (project / "scenes" / "main.py").write_text(
        "from beatwright.author import Rect, Scene, Transform, at_ms, curve, deg, tween\n"
        "\n"
        "\n"
        "def build(ctx):\n"
        "    window = (at_ms(0), at_ms(1000))\n"
        "    spin = Rect('spin', window, 32, 32, '#ffffff', transform=Transform(rotation=deg(30)))\n"
        "    grow = Rect('grow', window, 32, 32, '#ffffff', transform=Transform(scale=2.0))\n"
        "    return Scene('needs-timeline', ctx.canvas, (spin, grow))\n",
        encoding="utf-8",
    )
    configure_scenes(project, 0, ["scenes.main"])
    result = cli("plan", str(project), "--target", "osu")
    assert result.returncode == 3
    data = json.loads(result.stdout)["data"]
    assert data["ready"] is False
    issues = " ".join(data["issues"])
    assert "spin" in issues and "grow" in issues
    reasons = [
        operation
        for scene in data["scenes"]
        for operation in scene["operations"]
        if operation["classification"] == "unsupported"
    ]
    assert len(reasons) >= 2
    assert all("compiled_timeline" in operation["alternatives"] for operation in reasons)


def test_project_canvas_takes_two_numbers(tmp_path: Path) -> None:
    project = tmp_path / "canvas"
    init_project(project, "Canvas")
    result = cli("project", "canvas", str(project), "800", "450", "--revision", "current")
    assert result.returncode == 0, result.stderr
    value = json.loads((project / "project.json").read_text())
    assert value["canvas"] == {"width": 800, "height": 450}


def test_plan_reports_peak_concurrency_with_its_instant_and_owners(tmp_path: Path) -> None:
    project = tmp_path / "peak"
    init_project(project, "Peak")
    (project / "scenes" / "main.py").write_text(
        "from beatwright.author import Rect, Scene, Transform, at_ms\n"
        "\n"
        "\n"
        "def build(ctx):\n"
        "    centre = Transform((480, 270))\n"
        "    first = Rect('first', (at_ms(0), at_ms(500)), 20, 20, '#ffffff', transform=centre)\n"
        "    second = Rect('second', (at_ms(250), at_ms(1000)), 20, 20, '#ffffff',\n"
        "                  transform=centre)\n"
        "    third = Rect('third', (at_ms(1100), at_ms(1500)), 20, 20, '#ffffff',\n"
        "                 transform=centre)\n"
        "    return Scene('peak', ctx.canvas, (first, second, third))\n",
        encoding="utf-8",
    )
    configure_scenes(project, 0, ["scenes.main"])
    result = cli("plan", str(project), "--target", "osu")
    assert result.returncode == 0, result.stderr
    peak = json.loads(result.stdout)["data"]["peak_concurrency"]
    assert peak["count"] == 2
    assert int(peak["at_ms"]["numerator"]) == 250
    assert sorted(peak["sprites"]) == ["peak/first", "peak/second"]


def test_plan_exits_nonzero_when_the_scene_is_not_deliverable(tmp_path: Path) -> None:
    project = tmp_path / "needs-raster"
    init_project(project, "Needs raster")
    (project / "scenes" / "main.py").write_text(
        "from beatwright.author import (\n"
        "    CanvasRect,\n"
        "    Group,\n"
        "    Isolation,\n"
        "    Rect,\n"
        "    Scene,\n"
        "    SRGB_COMPOSITION,\n"
        "    Transform,\n"
        "    at_ms,\n"
        ")\n"
        "\n"
        "\n"
        "def build(ctx):\n"
        "    window = (at_ms(0), at_ms(1000))\n"
        "    rect = Rect('r', window, 10, 10, '#ffffff', transform=Transform((100, 100)))\n"
        "    group = Group('g', window, (rect,), isolation=Isolation(CanvasRect(0, 0, 200, 200)))\n"
        "    return Scene('needs-raster', ctx.canvas, (group,), compositing_profile=SRGB_COMPOSITION)\n",
        encoding="utf-8",
    )
    configure_scenes(project, 0, ["scenes.main"])
    result = cli("plan", str(project), "--target", "osu", "--direct-only")
    assert result.returncode == 3
    assert json.loads(result.stdout)["data"]["ready"] is False
