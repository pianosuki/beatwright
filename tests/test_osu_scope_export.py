"""Shared target scopes count physical commands once and retain source ownership."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

from beatwright.compiler.config import configure_scenes
from beatwright.model import JsonObject
from beatwright.project import init_project, put_project_settings
from beatwright.targets.osu.export import build_osu
from beatwright.targets.osu.readback import read_osb

pytestmark = pytest.mark.integration

SOURCE = """from beatwright.author import Scene, Rect, Transform, at_ms, srgb, curve, step
from beatwright.model.composition import ENCODED_PROFILE

def build(ctx):
    return Scene(NAME, ctx.canvas, (
        Rect("paint", (at_ms(0), at_ms(100)), 135, 137, srgb(COLOR),
            transform=Transform(position=(63.5,64.5))),
    ), compositing_profile=ENCODED_PROFILE)
"""


def inventory(path: Path) -> JsonObject:
    return {
        p.relative_to(path).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in path.rglob("*")
        if p.is_file()
    }


def test_shared_scope_export_counts_once_and_failed_rebuild_preserves_delivery(
    tmp_path: Path,
) -> None:
    project = tmp_path / "日本語 project"
    init_project(project, "Scope ownership")
    put_project_settings(project, 0, {"canvas": {"width": 127, "height": 129}})
    for name, color in (("back", "#ff0000"), ("front", "#0000ff")):
        (project / "scenes" / f"{name}.py").write_text(
            SOURCE.replace("NAME", repr(name)).replace("COLOR", repr(color)), encoding="utf-8"
        )
    configure_scenes(project, 1, ("scenes.back", "scenes.front"), ("scenes",))
    command = [
        sys.executable,
        "-m",
        "beatwright.cli",
        "plan",
        str(project),
        "--target",
        "osu",
        "--json",
    ]
    default = json.loads(subprocess.check_output(command))["data"]
    refused = subprocess.run([*command, "--direct-only"], capture_output=True, text=True)
    direct = json.loads(refused.stdout)["data"]
    assert refused.returncode == 3
    assert default["ready"]
    assert default["outputs"][0]["kind"] == "canvas_scope"
    assert not direct["ready"]
    assert "direct-only" in direct["issue"]
    output = tmp_path / "delivery"
    manifest = build_osu(project, output, allow_static_bake=True)
    commands = sum(len(sprite["commands"]) for sprite in read_osb(output / "beatwright.osb"))
    assert commands == manifest["command_count"]
    assert manifest["commands_by_scene"] == {"back": 0, "front": 0}
    assert len(manifest["commands_by_scope"]) == 1
    assert sum(manifest["commands_by_scope"].values()) == commands
    assert manifest["command_line_count"] == sum(manifest["command_lines_by_scope"].values())
    assert sum(manifest["command_bytes_by_scope"].values()) < manifest["osb_bytes"]
    assert len(manifest["target_plan"]["outputs"]) == 1
    assert manifest["target_plan"]["outputs"][0]["source_scene_ids"] == ["back", "front"]
    before = inventory(output)
    path = project / "scenes/front.py"
    path.write_text(
        path.read_text().replace(
            "transform=Transform(position=(63.5,64.5))",
            "transform=Transform(position=(63.5,64.5)), "
            "opacity=curve(0, (step(at_ms(50), 1), step(at_ms(51), 0)))",
        )
    )
    with pytest.raises(ValueError, match="varying"):
        build_osu(project, output, allow_static_bake=True)
    assert inventory(output) == before
