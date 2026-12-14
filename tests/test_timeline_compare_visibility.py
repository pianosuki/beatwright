"""Compare the compiled pool with storyboard readback at visibility changes."""

from __future__ import annotations

import json
from pathlib import Path
from typing import cast

import pytest
from PIL import Image

from beatwright.compiler.config import configure_scenes, configure_timeline_build
from beatwright.model import JsonObject
from beatwright.project import init_project
from beatwright.project.assets import import_image
from test_compiled_timeline_example import EMPTY_SCENE, cli
from test_timeline_delivery_compare import delivered, repackage

pytestmark = pytest.mark.integration


@pytest.fixture
def beams(tmp_path: Path) -> tuple[Path, Path]:
    directory = tmp_path / "beams"
    init_project(directory, "Beams")
    asset = tmp_path / "beam.png"
    Image.new("RGBA", (4, 4), "white").save(asset)
    import_image(directory, 0, "beam", asset)
    (directory / "scenes" / "main.py").write_text(EMPTY_SCENE, encoding="utf-8")
    (directory / "scenes" / "pool.py").write_text(
        """from beatwright.author import Image, Timeline, Transform, at_ms

def build_timeline(ctx):
    art = ctx.asset('beam')
    return Timeline(ctx.canvas, (
        Image('first', (at_ms(10), at_ms(110)), 4.5, 4.5, art,
              transform=Transform((100, 270))),
        Image('middle', [(at_ms(15), at_ms(40)), (at_ms(60), at_ms(100))], 4.5, 4.5, art,
              transform=Transform((300, 270))),
        Image('last', (at_ms(10), at_ms(110)), 4.5, 4.5, art,
              transform=Transform((480, 270))),
    ))
""",
        encoding="utf-8",
    )
    configure_scenes(directory, 1, ["scenes.main"])
    configure_timeline_build(directory, 2, "scenes.pool")
    compiled = cli("timeline", "compile", str(directory), "--revision", "3")
    assert compiled.returncode == 0, compiled.stderr
    return directory, delivered(directory)


def compare(directory: Path, folder: Path, max_frames: int = 128) -> dict[int, JsonObject]:
    result = cli(
        "check", "compare-timeline", str(directory), str(folder), "--max-frames", str(max_frames)
    )
    assert result.returncode == 0, result.stderr
    envelope = json.loads(result.stdout)
    assert envelope["ok"] is True
    return {frame["time_ms"]: frame for frame in envelope["data"]["frames"]}


def storyboard_parts(folder: Path) -> tuple[Path, list[str]]:
    storyboard = next(folder.glob("*.osb"))
    parts = storyboard.read_text(encoding="utf-8").split("\nSprite,")
    assert len(parts) == 4
    return storyboard, parts


def test_pooled_gap_keeps_the_same_texture_matches_at_both_cuts(beams: tuple[Path, Path]) -> None:
    directory, folder = beams
    storyboard, parts = storyboard_parts(folder)
    move = " M,0,10,10,320.0,240.0\n"
    assert move in parts[3]
    parts[3] = parts[3].replace(move, " M,0,10,10,320.888888889,240\n")
    repackage(folder, storyboard.name, "\nSprite,".join(parts))

    frames = compare(directory, folder)

    for time, count in [(43, 2), (39, 3), (40, 2), (41, 2), (59, 2), (60, 3), (61, 3)]:
        frame = frames[time]
        assert frame["sprite_count"] == count
        assert frame["authored_only"] == frame["delivered_only"] == []
        assert frame["worst_displacement"] == pytest.approx(1)
        assert cast("JsonObject", frame["worst_sprite"])["id"] == "last"
    assert frames[109]["sprite_count"] == 2
    for time in (110, 111):
        assert frames[time]["sprite_count"] == 0
        assert frames[time]["delivered_only"] == []
    capped = compare(directory, folder, max_frames=2)
    assert {time: frame["sprite_count"] for time, frame in capped.items()} == {10: 2, 109: 2}


def test_a_missing_declaration_leaves_later_same_texture_matches_intact(
    beams: tuple[Path, Path],
) -> None:
    directory, folder = beams
    storyboard, parts = storyboard_parts(folder)
    del parts[2]
    repackage(folder, storyboard.name, "\nSprite,".join(parts))

    frames = compare(directory, folder)

    assert frames[35]["sprite_count"] == 2
    assert frames[35]["authored_only"] == ["middle"]
    assert frames[35]["delivered_only"] == []
    assert frames[35]["worst_displacement"] == 0
    assert frames[40]["authored_only"] == []


def test_one_sided_visibility_does_not_turn_into_geometry_error(beams: tuple[Path, Path]) -> None:
    directory, folder = beams
    storyboard, parts = storyboard_parts(folder)
    hide_middle = " F,0,40,40,0\n"
    assert hide_middle in parts[2]
    parts[2] = parts[2].replace(hide_middle, " F,0,40,40,1\n")
    for time in (10, 110):
        fade = f" F,0,{time},{time},1.0\n"
        assert fade in parts[3]
        parts[3] = parts[3].replace(fade, f" F,0,{time},{time},0\n")
    repackage(folder, storyboard.name, "\nSprite,".join(parts))

    frames = compare(directory, folder)

    assert frames[35]["sprite_count"] == 2
    assert frames[35]["authored_only"] == ["last"]
    assert frames[35]["delivered_only"] == []
    assert frames[35]["worst_displacement"] == 0
    assert frames[40]["sprite_count"] == 1
    assert frames[40]["authored_only"] == ["last"]
    path = cast("JsonObject", frames[35]["worst_sprite"])["asset"]
    assert frames[40]["delivered_only"] == [path]
    assert frames[40]["worst_displacement"] == 0


def test_a_shortened_group_with_identical_declaration_keys_is_left_unpaired(
    beams: tuple[Path, Path],
) -> None:
    directory, folder = beams
    storyboard, parts = storyboard_parts(folder)
    del parts[1]
    repackage(folder, storyboard.name, "\nSprite,".join(parts))

    frame = compare(directory, folder)[39]

    assert frame["sprite_count"] == 1
    assert frame["authored_only"] == ["first", "last"]
    assert frame["worst_displacement"] == 0
    assert cast("JsonObject", frame["worst_sprite"])["id"] == "middle"
    assert len(frame["delivered_only"]) == 1


def test_checkpoints_are_repeatable_and_explicit(beams: tuple[Path, Path]) -> None:
    args = ("check", "compare-timeline", *map(str, beams))
    reply = cli(
        "--json", "--color", "never", *args, "--at-ms", "60", "--at-ms", "47", "--at-ms", "60"
    )
    assert reply.returncode == 0, reply.stderr
    data = json.loads(reply.stdout)["data"]
    assert data["checked_count"] == 2
    assert [(f["time_ms"], f["sprite_count"]) for f in data["frames"]] == [(47, 2), (60, 3)]
    for flags in [
        ("--at-ms", "-1"),
        ("--at-ms", "1") * 129,
        ("--at-ms", "47", "--max-frames", "2"),
    ]:
        invalid = cli(*args, *flags)
        assert invalid.returncode != 0
        assert json.loads(invalid.stderr)["error"]["code"] == "invalid_input"
