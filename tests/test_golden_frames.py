"""Check three SVG frames sampled from a compiled timeline at exact times.

The test uses a synthetic project. ``tools/check_empress_baseline.py`` checks
the separately pinned delivery frames in ``docs/releases/1.0.0.md``.
"""

from __future__ import annotations

import hashlib
import subprocess
import sys
from pathlib import Path

import pytest
from PIL import Image

from beatwright.compiler.config import configure_scenes, configure_timeline_build
from beatwright.project import init_project
from beatwright.project.assets import import_image

pytestmark = pytest.mark.slow

FRAMES = {
    0: "6dcdea6d794edc14fa7f371d47ac83b8e245e204f14d72e09c30abba2847ca4f",
    900: "0014556a16d2ea04d44e9a532da8670efe19aa05dffa574b7c31b94aac58db20",
    1900: "fe941709a2ab0ae4bf1fb0afc5300d1e02706b0fefea7875ded49839e1c9ff1c",
}

TIMELINE = """\
from beatwright.author import Image, Timeline, Transform, at_ms


def build_timeline(ctx):
    dot = ctx.asset('dot')
    return Timeline(ctx.canvas, (
        Image('a', (at_ms(0), at_ms(1200)), 40.5, 40.5, dot,
              transform=Transform((200, 200))),
        Image('b', (at_ms(600), at_ms(1800)), 80.5, 80.5, dot,
              transform=Transform((480, 270))),
        Image('c', (at_ms(1200), at_ms(2000)), 20.5, 20.5, dot,
              transform=Transform((760, 340))),
    ))
"""


def cli(*arguments: str) -> None:
    subprocess.run(
        [sys.executable, "-m", "beatwright.cli", *arguments],
        check=True,
        capture_output=True,
        text=True,
    )


def test_three_sampled_frames_keep_their_composed_bytes(tmp_path: Path) -> None:
    directory = tmp_path / "project"
    init_project(directory, "golden")
    dot = tmp_path / "dot.png"
    Image.new("RGBA", (4, 4), (200, 40, 40, 255)).save(dot)
    import_image(directory, 0, "dot", dot)
    (directory / "scenes/main.py").write_text(
        "from beatwright.author import Scene\n"
        "def build(ctx):\n"
        "    return Scene('main', ctx.canvas, ())\n",
        encoding="utf-8",
    )
    (directory / "scenes/spike.py").write_text(TIMELINE, encoding="utf-8")
    configure_scenes(directory, 1, ["scenes.main"])
    configure_timeline_build(directory, 2, "scenes.spike")
    cli("compile-timeline", str(directory), "--revision", "3")
    for time_ms, expected in FRAMES.items():
        output = tmp_path / f"frame-{time_ms}.svg"
        cli(
            "render-still",
            str(directory),
            str(time_ms),
            str(output),
            "--timeline",
            str(directory / "timeline"),
        )
        assert hashlib.sha256(output.read_bytes()).hexdigest() == expected, time_ms
