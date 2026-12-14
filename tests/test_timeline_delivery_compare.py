"""Check that the timeline branch of delivery comparison measures its authored sprites."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from test_compiled_timeline_example import cli, published_timeline

pytestmark = pytest.mark.integration


def delivered(directory: Path) -> Path:
    """Build the osu! package the project's registered timeline delivers."""
    folder = directory / "build" / "osu"
    built = cli("build", str(directory), "--target", "osu", "--output", str(folder))
    assert built.returncode == 0, built.stderr
    return folder


def repackage(folder: Path, name: str, text: str) -> None:
    """Replace one packaged file and record it in the manifest again."""
    path = folder / name
    path.write_text(text, encoding="utf-8")
    manifest_path = folder / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    data = path.read_bytes()
    manifest["files"][name] = {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    manifest_path.write_text(
        json.dumps(manifest, sort_keys=True, indent=2) + "\n", encoding="utf-8"
    )


def test_a_delivered_package_draws_the_sprites_the_timeline_authored(tmp_path: Path) -> None:
    directory = published_timeline(tmp_path)
    folder = delivered(directory)

    result = cli("check", "compare-timeline", str(directory), str(folder))

    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)["data"]
    assert data["checked_count"] >= 2
    assert data["worst_displacement"] < 1e-6
    assert data["worst_sprite"]["id"] == "compiled"
    assert data["worst_sprite"]["asset"].startswith("sb/")


def test_resize_combines_with_animated_scale_and_rotation(tmp_path: Path) -> None:
    from test_pooled_timeline_fidelity import compile_fixture

    directory = compile_fixture(
        tmp_path,
        """
        def build_timeline(ctx: CodeContext) -> Timeline:
            from beatwright.author import deg
            start, mid, end = at_ms(120), at_ms(220), at_ms(320)
            scale = curve((1, 1), (tween(start, mid, (1, 1), (1.2, .7)),
                                   tween(mid, end, (1.2, .7), (.75, 1.4))))
            motion = Transform(position=(480, 270), scale=scale,
                               rotation=tween(start, end, deg(0), deg(90)))
            return Timeline(ctx.canvas, (Image(
                "sail", (start, end), 320, 64, ctx.asset("dot"),
                transform=motion, fidelity=Fidelity(pixel_tolerance=0.01),
            ),))
        """,
    )
    folder = delivered(directory)
    result = cli("check", "compare-timeline", str(directory), str(folder))
    assert result.returncode == 0, result.stderr
    frames = json.loads(result.stdout)["data"]["frames"]
    assert sum(frame["sprite_count"] for frame in frames) > 4
    assert all(not frame["authored_only"] and not frame["delivered_only"] for frame in frames)
    assert max(frame["worst_displacement"] for frame in frames) < 0.001


def test_a_rotated_delivery_reports_the_displacement_and_its_sprite(tmp_path: Path) -> None:
    directory = published_timeline(tmp_path)
    folder = delivered(directory)
    storyboard = next(folder.glob("*.osb"))
    repackage(folder, storyboard.name, storyboard.read_text().replace(" R,0,0,0,0", " R,0,0,0,1.5"))

    result = cli("check", "compare-timeline", str(directory), str(folder))

    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)["data"]
    assert data["worst_displacement"] > 100
    assert data["worst_sprite"]["id"] == "compiled"


def test_a_package_built_from_another_timeline_is_refused(tmp_path: Path) -> None:
    directory = published_timeline(tmp_path)
    folder = delivered(directory)
    manifest_path = folder / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["timeline_manifest_sha256"] = "0" * 64
    manifest_path.write_text(
        json.dumps(manifest, sort_keys=True, indent=2) + "\n", encoding="utf-8"
    )

    result = cli("check", "compare-timeline", str(directory), str(folder))

    assert result.returncode == 1
    error = json.loads(result.stderr)["error"]
    assert error["code"] == "invalid_input"
    assert "another compiled timeline" in error["message"]
