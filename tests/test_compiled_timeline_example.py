"""The compiled-timeline example pages one timeline into a native delivery."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from PIL import Image as PillowImage

from beatwright.compiler.config import configure_timeline_build
from beatwright.compiler.inputs import capture_sources
from beatwright.compiler.registry import export_build
from beatwright.compiler.timeline import publish_timeline
from beatwright.project import delivery_status, init_project, load_project, timeline_status
from beatwright.project.assets import import_image
from beatwright.runtime.timeline import load_timeline

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples" / "compiled-timeline" / "timeline.py"
EMPTY_SCENE = "from beatwright.author import Scene\ndef build(ctx):\n    return Scene('main', ctx.canvas, ())\n"


def published_timeline(tmp_path: Path) -> Path:
    """Compile the bundled example timeline into a project and publish it."""
    directory = tmp_path / "compiled"
    init_project(directory, "compiled timeline", scaffold=True)
    square = directory / "square.png"
    PillowImage.new("RGBA", (128, 128), "orange").save(square)
    import_image(directory, 0, "square", square)
    shutil.copyfile(EXAMPLE, directory / "scenes" / "timeline.py")
    configure_timeline_build(directory, 1, "scenes.timeline")

    with export_build(directory) as build:
        assert build.timeline is not None
        publish_timeline(directory, build.timeline, 2, capture_root=build.root)
    return directory


def cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "beatwright.cli", *args, "--json"],
        capture_output=True,
        text=True,
        timeout=300,
    )


def test_the_example_compiles_into_one_page(tmp_path: Path) -> None:
    directory = published_timeline(tmp_path)

    pages, _, canvas = load_timeline(directory / "timeline")
    assert canvas == (960, 540)
    assert len(pages) == 1
    assert len(pages[0]["rows"]) == 1


def test_compiled_rows_keep_the_authored_drawable_id(tmp_path: Path) -> None:
    directory = published_timeline(tmp_path)

    pages, _, _ = load_timeline(directory / "timeline")

    assert [row["id"] for page in pages for row in page["rows"]] == ["compiled"]


def test_sampled_frames_show_the_image_fading_in(tmp_path: Path) -> None:
    timeline = published_timeline(tmp_path) / "timeline"

    for time_ms, opacity in (("250", 0.5), ("1000", 1.0)):
        sampled = cli("timeline", "frame", str(timeline), time_ms)
        assert sampled.returncode == 0, sampled.stderr
        (drawable,) = json.loads(sampled.stdout)["data"]["drawables"]
        assert drawable["opacity"] == opacity


def test_a_frame_index_samples_the_video_export_clock(tmp_path: Path) -> None:
    directory = published_timeline(tmp_path)
    timeline = directory / "timeline"

    sampled = cli("timeline", "frame", str(timeline), "0", "--index", "45", "--fps", "30")
    assert sampled.returncode == 0, sampled.stderr
    assert json.loads(sampled.stdout)["data"]["drawables"], "frame 45 at 30 fps shows the square"

    exact = cli("timeline", "frame", str(timeline), "1500")
    assert exact.returncode == 0, exact.stderr
    assert (
        json.loads(exact.stdout)["data"]["drawables"]
        == json.loads(sampled.stdout)["data"]["drawables"]
    )

    refused = cli("timeline", "frame", str(timeline), "0", "--index", "45")
    assert refused.returncode == 1
    error = json.loads(refused.stderr)["error"]
    assert error["code"] == "invalid_input"
    assert "--index requires --fps" in error["message"]


def test_a_pooled_timeline_delivers_one_sprite_with_a_gated_fade(tmp_path: Path) -> None:
    from beatwright.targets.osu.readback import _track, read_osb

    directory = published_timeline(tmp_path)
    revision = load_project(directory)[0]["revision"]
    dot = tmp_path / "dot.png"
    PillowImage.new("RGBA", (4, 4), (200, 40, 40, 255)).save(dot)
    import_image(directory, revision, "dot", dot)
    revision = load_project(directory)[0]["revision"]
    (directory / "scenes" / "timeline.py").write_text(
        "from beatwright.author import Image, Timeline, at_ms, curve, tween\n"
        "def build_timeline(ctx):\n"
        "    art = ctx.asset('dot')\n"
        "    fade = curve(0, (\n"
        "        tween(at_ms(0), at_ms(500), 0, 1),\n"
        "        tween(at_ms(700), at_ms(1200), 0, 1),\n"
        "    ))\n"
        "    ring = Image('ring', [(at_ms(0), at_ms(500)), (at_ms(700), at_ms(1200))],\n"
        "                 4.5, 4.5, art, opacity=fade)\n"
        "    return Timeline(ctx.canvas, (ring,))\n",
        encoding="utf-8",
    )
    compiled = cli("timeline", "compile", str(directory), "--revision", str(revision))
    assert compiled.returncode == 0, compiled.stderr
    receipt = json.loads(compiled.stdout)["data"]
    assert receipt["drawables"] == 1
    pages, _, _ = load_timeline(directory / "timeline")
    (row,) = pages[0]["rows"]
    assert row["windows"] == [[0, 500], [700, 1200]]

    output = directory / "build" / "osu"
    built = cli("build", str(directory), "--target", "osu", "--output", str(output))
    assert built.returncode == 0, built.stderr
    (sprite,) = read_osb(next(output.glob("*.osb")))
    assert sprite["path"].startswith("sb/")
    # The sprite is visible inside both windows and hidden during the handover.
    assert _track(sprite, "F", 600, (1,)) == (0,)
    assert _track(sprite, "F", 250, (0,))[0] > 0
    assert _track(sprite, "F", 1000, (0,))[0] > 0

    report = cli("check", "compare-timeline", str(directory), str(output))
    assert report.returncode == 0, report.stderr
    data = json.loads(report.stdout)["data"]
    assert data["worst_displacement"] < 1e-6


def test_the_compile_receipt_says_where_the_time_went(tmp_path: Path) -> None:
    directory = published_timeline(tmp_path)

    compiled = cli("timeline", "compile", str(directory), "--revision", "current")
    assert compiled.returncode == 0, compiled.stderr
    receipt = json.loads(compiled.stdout)["data"]

    timing = receipt["timing_ms"]
    assert set(timing) == {"timeline_module", "pages", "verify", "publish"}
    assert all(value >= 0 for value in timing.values())


def test_editing_a_source_marks_the_compiled_timeline_stale(tmp_path: Path) -> None:
    directory = published_timeline(tmp_path)
    project, lyrics = load_project(directory)
    assert timeline_status(project, lyrics, capture_sources(directory))["stale"] is False

    timeline_module = directory / "scenes" / "timeline.py"
    timeline_module.write_text(f"{timeline_module.read_text(encoding='utf-8')}\n# edited\n")
    project, lyrics = load_project(directory)
    assert timeline_status(project, lyrics, capture_sources(directory))["stale"] is True


def test_a_stale_timeline_refuses_delivery_until_it_is_allowed(tmp_path: Path) -> None:
    directory = published_timeline(tmp_path)
    output = directory / "build" / "osu"
    (directory / "scenes" / "timeline.py").write_text(EMPTY_SCENE, encoding="utf-8")

    refused = cli("build", str(directory), "--target", "osu", "--output", str(output))
    assert refused.returncode == 1
    error = json.loads(refused.stderr)["error"]
    assert error["code"] == "stale_timeline"
    assert "--allow-stale-timeline" in error["hint"]
    assert not output.exists()

    delivered = cli(
        "build",
        str(directory),
        "--target",
        "osu",
        "--output",
        str(output),
        "--allow-stale-timeline",
    )
    assert delivered.returncode == 0, delivered.stderr


def test_a_source_that_does_not_parse_refuses_delivery_by_name(tmp_path: Path) -> None:
    directory = published_timeline(tmp_path)
    (directory / "scenes" / "timeline.py").write_text(
        "from beatwright.author import Scene\ndef broken(:\n", encoding="utf-8"
    )
    broken_line = 2

    refused = cli("build", str(directory), "--target", "osu", "--output", str(directory / "build"))
    assert refused.returncode == 1
    error = json.loads(refused.stderr)["error"]
    assert error["code"] == "scene_build_failed"
    assert f"scenes/timeline.py:{broken_line}" in error["message"]
    detail = error["details"]["scenes.timeline"]
    assert detail["scene_file"] == "scenes/timeline.py"
    assert detail["entry"] == "scenes.timeline"
    assert detail["line"] == broken_line

    delivered = cli(
        "build",
        str(directory),
        "--target",
        "osu",
        "--output",
        str(directory / "build" / "osu"),
        "--allow-stale-timeline",
    )
    assert delivered.returncode == 0, delivered.stderr


def test_delivery_status_names_the_source_that_moved(tmp_path: Path) -> None:
    directory = published_timeline(tmp_path)
    output = directory / "build" / "osu"
    assert cli("build", str(directory), "--target", "osu", "--output", str(output)).returncode == 0

    project, _ = load_project(directory)
    status = delivery_status(directory, project, capture_sources(directory))
    assert status is not None
    assert status["stale"] is False
    assert status["changed"] == []

    (directory / "scenes" / "timeline.py").write_text(EMPTY_SCENE, encoding="utf-8")
    project, _ = load_project(directory)
    status = delivery_status(directory, project, capture_sources(directory))
    assert status is not None
    assert status["stale"] is True
    assert status["changed"] == ["scenes/timeline.py"]
