"""Affine target proofs refuse unsupported motion before numerical evaluation."""

from __future__ import annotations

import importlib.util
from dataclasses import asdict
from fractions import Fraction
from pathlib import Path
from typing import Self

import pytest
from pytest import MonkeyPatch

from beatwright.author import Canvas, Image, Scene, Transform, at_ms, curve, tween
from beatwright.model import JsonObject
from beatwright.render.images import capture_image
from beatwright.runtime.scene import DrawScene, ImageAsset, ValidatedDrawScene
from beatwright.targets.osu.commands import DrawOsuUnsupported, plan_draw_osu


def example(tmp_path: Path, *, shear: bool = False) -> tuple[Path, JsonObject, DrawScene]:
    from beatwright.project import init_project
    from beatwright.project.assets import import_image

    root = Path(__file__).resolve().parents[1]
    module = importlib.util.spec_from_file_location(
        "affine_example", root / "tests/fixtures/scene-programs/scenes/affine.py"
    )
    example = importlib.util.module_from_spec(module)
    module.loader.exec_module(example)
    init_project(tmp_path / "project", "Affine")
    directory = tmp_path / "project"
    resource = import_image(
        directory, 0, "affine_tile", root / "tests/fixtures/scene-programs/assets/affine-tile.png"
    )
    import json

    project = json.loads((directory / "project.json").read_text())
    reference = project["imported_assets"]["affine_tile"]["ref"]
    assert resource
    draw = example.make_scene(reference, shear=shear).lower(
        asset_resolver=lambda ref: capture_image(directory, ref)
    )
    return directory, project, draw


def reference_session(draw: DrawScene, monkeypatch: MonkeyPatch) -> list[Fraction | int]:
    """Provide a test double for the native evaluator used in production proofs."""
    prepared = draw.program.prepare()
    queries = []

    class Session:
        def sample(self: Self, at: int) -> JsonObject:
            queries.append(at)
            active = [row for row in draw.rects if row.exact_window[0] <= at < row.exact_window[1]]
            roots = tuple(
                dict.fromkeys(ref for row in active for ref in (row.map_ref, row.opacity_ref))
            )
            values = prepared.at(at, outputs=roots)
            return {
                "drawables": [
                    {"id": row.id, "map": asdict(values[row.map_ref.id].matrix)} for row in active
                ]
            }

        def close(self: Self) -> None:
            pass

    monkeypatch.setattr("beatwright.targets.osu.affine.open_native", lambda scene: Session())
    return queries


def test_static_positive_maps_export_png_using_physical_dimensions(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    directory, project, draw = example(tmp_path)
    queries = reference_session(draw, monkeypatch)
    lines, assets, count = plan_draw_osu(draw.to_dict(), project, directory=directory)
    assert queries == [0, 1500]
    assert len([line for line in lines if line.startswith("Sprite,")]) == 4
    assert len(assets) == 2 and count > 0
    from beatwright.targets.osu.canvas import canvas_projection

    scale = canvas_projection(project)["scale"] * 480 / 540
    expected = f" _V,0,0,0,{96 * 1.5 * scale / 12!r},{48 * 0.75 * scale / 8!r}"
    assert expected in lines
    assert " _F,0,1000,1000,0" in lines and " _F,0,2500,2500,0" in lines


def test_real_shear_refuses_instead_of_discarding_world_columns(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    directory, project, draw = example(tmp_path, shear=True)
    reference_session(draw, monkeypatch)
    with pytest.raises(DrawOsuUnsupported, match="axis-aligned"):
        plan_draw_osu(draw.to_dict(), project, directory=directory)


def test_animated_map_refused_before_opening_native(monkeypatch: MonkeyPatch) -> None:
    motion = curve((100, 100), (tween(at_ms(0), at_ms(1000), (100, 100), (200, 100)),))
    asset = ImageAsset("sha256:" + "1" * 64, "2" * 64, 12, 8)
    image = Image(
        "image",
        (at_ms(0), at_ms(1000)),
        96,
        48,
        asset.source_ref,
        transform=Transform(position=motion),
    )
    draw = Scene("test", Canvas(960, 540), (image,)).lower(asset_resolver=lambda ref: asset)
    monkeypatch.setattr(
        "beatwright.targets.osu.affine.open_native", lambda scene: pytest.fail("must prove first")
    )
    with pytest.raises(DrawOsuUnsupported, match="animated maps"):
        plan_draw_osu(draw.to_dict(), {"canvas": {"width": 960, "height": 540}})


@pytest.mark.parametrize(
    ("component", "value", "message"), [("a", -1, "reflection"), ("tx", -1000, "corners")]
)
def test_mirrored_or_outside_map_refused(
    tmp_path: Path, monkeypatch: MonkeyPatch, component: str, value: int, message: str
) -> None:
    directory, project, draw = example(tmp_path)
    reference_session(draw, monkeypatch)
    from beatwright.targets.osu.affine import open_native

    original = open_native

    class Modified:
        def __init__(self: Self, scene: ValidatedDrawScene) -> None:
            self.session = original(scene)

        def sample(self: Self, at: int) -> JsonObject:
            frame = self.session.sample(at)
            frame["drawables"][0]["map"][component] = value
            return frame

        def close(self: Self) -> None:
            self.session.close()

    monkeypatch.setattr("beatwright.targets.osu.affine.open_native", Modified)
    with pytest.raises(DrawOsuUnsupported, match=message):
        plan_draw_osu(draw.to_dict(), project, directory=directory)
