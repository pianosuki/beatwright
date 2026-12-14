"""Create the demo project from the bundled percussion loop."""

from __future__ import annotations

from importlib.resources import files
from pathlib import Path

from beatwright.model import JsonObject
from beatwright.project import init_project, load_project, relink_audio
from beatwright.project.clock import TempoChange, rational

SCENE = '''"""Draw one rectangle per beat and alternate its color."""

from beatwright.author import BuildContext, Rect, Scene, Transform, at_ms

BEATS = 16


def build(ctx: BuildContext) -> Scene:
    """Move the rectangle one step across the canvas per beat."""
    start = at_ms(0)
    x, y = ctx.canvas.center
    drawables = []
    for index in range(BEATS):
        begin = ctx.offset_beats(start, index)
        end = ctx.offset_beats(start, index + 1)
        drawables.append(
            Rect(
                id=f"beat-{index}",
                during=(begin, end),
                width=56,
                height=56,
                fill="#4488ff" if index % 2 else "#ff4488",
                transform=Transform(position=(x - 240 + (index % 8) * 60, y)),
            )
        )
    return Scene("demo", ctx.canvas, tuple(drawables))
'''


def create_demo(directory: Path) -> JsonObject:
    """Create a project with the bundled loop and a scene that follows its beat."""
    directory = directory.expanduser()
    tempo = [TempoChange(rational(0), rational(60_000) / rational(128), 4, 4)]
    init_project(directory, "Beatwright demo", tempo=tempo, scaffold=True)
    media = directory / "media"
    media.mkdir()
    loop = files("beatwright.demo").joinpath("loop.wav")
    (media / "loop.wav").write_bytes(loop.read_bytes())
    relink_audio(directory, 0, media / "loop.wav")
    (directory / "scenes" / "main.py").write_text(SCENE, encoding="utf-8")
    return load_project(directory)[0]
