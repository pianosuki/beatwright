"""Independent boundary checks for scene inventory, transport and target planning."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pytest import MonkeyPatch

from beatwright.author import Canvas, Image, Rect, ReferenceText, Scene, Text, Transform, at_ms
from beatwright.compiler.worker import CodeContext, _write_result
from beatwright.model import JsonObject
from beatwright.model.composition import ENCODED_PROFILE
from beatwright.project import init_project, load_project
from beatwright.project.assets import import_font
from beatwright.runtime.resources import validate_scene_set
from beatwright.runtime.scene import ImageAsset, validate_draw_scene
from beatwright.targets.osu.scene_plan import plan_osu_scene

FONT = Path(__file__).parent / "fixtures/fonts/dejavu/DejaVuSans.ttf"
CANVAS = Canvas(960, 540)
WINDOW = (at_ms(0), at_ms(100))
PROJECT = {"canvas": {"width": 960, "height": 540}}


def image_scene(asset: ImageAsset) -> JsonObject:
    image = Image("glyph_as_image", WINDOW, 16, 16, asset.source_ref)
    return Scene("image", CANVAS, (image,)).lower(asset_resolver=lambda _: asset).to_dict()


def test_inventory_aliases_a_reference_mask_and_image_across_scenes(tmp_path: Path) -> None:
    init_project(tmp_path, "Audit")
    font = import_font(tmp_path, 0, "latin", FONT)["font"]["ref"]
    project, lyrics = load_project(tmp_path)

    def text_scene(name: str) -> JsonObject:
        row = Text("label", WINDOW, text="A", font=font, reference=ReferenceText())
        scene = Scene(name, CANVAS, (row,), compositing_profile=ENCODED_PROFILE)
        return CodeContext(project, lyrics, tmp_path).lower(scene)

    first, second = text_scene("z"), text_scene("a")
    mask = ImageAsset(**first["drawables"][0]["text_run"]["masks"][0])
    inventory = validate_scene_set({"z": first, "image": image_scene(mask), "a": second})
    assert tuple(inventory.draws) == ("z", "image", "a")
    assert tuple(inventory.assets) == (mask.capture_sha256,)
    assert inventory.to_report()["decoded_pixels"] == mask.pixel_width * mask.pixel_height
    assert len(inventory.sources) == 1
    assert inventory.to_report()["reference_source_bytes"] == sum(
        len(body.encode("utf-8")) for body in first["reference_sources"]["sources"].values()
    )
    first["reference_sources"]["sources"].clear()
    assert len(inventory.sources) == 1

    mismatched = ImageAsset(
        mask.source_ref, mask.capture_sha256, mask.pixel_width + 1, mask.pixel_height
    )
    with pytest.raises(ValueError, match=r"disagree|inconsistent"):
        validate_scene_set({"image": image_scene(mismatched), "text": second})


def test_worker_counts_encoded_bytes_at_multibyte_escape_boundary(tmp_path: Path) -> None:
    path = tmp_path / "result.json"
    value = {"z": ["品" * 8191 + '"\\\n' + "品" * 8191], "a": [True, 9, None]}
    expected = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()
    path.write_bytes(b"previous")
    with pytest.raises(ValueError, match="exceed"):
        _write_result(path, value, limit=len(expected) - 1)
    assert path.read_bytes() == b"previous"
    assert list(tmp_path.iterdir()) == [path]
    _write_result(path, value, limit=len(expected))
    assert path.read_bytes() == expected


def test_package_readback_keeps_group_opacity_and_scene_order(tmp_path: Path) -> None:
    from beatwright.author import CanvasRect, Group, Isolation, srgb
    from beatwright.targets.osu.bake import admit_osu_plans, admit_prepared_osu, prepare_osu_scene
    from beatwright.targets.osu.readback import load_delivery, render_loaded_frame

    window = at_ms(123), at_ms(151)
    position = Transform(position=(100, 80))
    base = Rect("base", (at_ms(0), at_ms(170)), 30, 30, "#00ff00", transform=position)
    leaves = tuple(
        Rect(name, window, 16, 16, srgb(color), transform=position, order=order)
        for order, (name, color) in enumerate((("red", "#ff0000"), ("blue", "#0000ff")))
    )
    group = Group("isolated", window, leaves, isolation=Isolation(CanvasRect(96, 72, 8, 16), 0.5))
    scenes = (
        Scene("z_base", CANVAS, (base,)),
        Scene("a_top", CANVAS, (group,), compositing_profile=ENCODED_PROFILE),
    )
    plans = [plan_osu_scene(validate_draw_scene(s.lower().to_dict()), PROJECT) for s in scenes]
    assert [op.classification for p in plans for op in p.operations] == [
        "direct",
        "bounded_raster_bake",
    ]
    with pytest.raises(ValueError, match="direct-only"):
        admit_osu_plans(plans)
    admit_osu_plans(plans, allow_static_bake=True)
    outputs = [prepare_osu_scene(p, PROJECT, directory=tmp_path) for p in plans]
    assert admit_prepared_osu(outputs)["asset_count"] == 2
    (tmp_path / "sb").mkdir()
    for output in outputs:
        for path, data in output.assets:
            (tmp_path / path).write_bytes(data)
    (tmp_path / "proof.osb").write_text(
        "\n".join(["[Events]", *(line for o in outputs for line in o.lines)])
    )
    sprites, textures = load_delivery(tmp_path)
    assert len(sprites) == 2
    for t in (122, 123, 150, 151):
        frame = render_loaded_frame(sprites, textures, t)
        expected = (0, 127, 128) if 123 <= t < 151 else (0, 255, 0)
        pixel = frame.getpixel((100, 80))[:3]
        assert max(abs(a - b) for a, b in zip(pixel, expected, strict=True)) <= 1
        assert frame.getpixel((93, 80))[:3] == (0, 255, 0)


def test_tiny_canvas_bake_preserves_visible_subpixel_ink(tmp_path: Path) -> None:
    from io import BytesIO

    from PIL import Image as Raster

    from beatwright.author import srgb
    from beatwright.targets.osu.bake import admit_osu_plans, prepare_osu_scene

    canvas = Canvas(64, 64)
    project = {"canvas": {"width": 64, "height": 64}}
    mark = Rect(
        "mark",
        WINDOW,
        0.25,
        0.25,
        srgb("#ffffff"),
        transform=Transform(position=(30.125, 30.125)),
    )
    scene = Scene("mark", canvas, (mark,), compositing_profile=ENCODED_PROFILE)
    plan = plan_osu_scene(validate_draw_scene(scene.lower().to_dict()), project)
    admit_osu_plans([plan], allow_static_bake=True)
    output = prepare_osu_scene(plan, project, directory=tmp_path)
    with Raster.open(BytesIO(output.assets[0][1])) as image:
        assert image.getchannel("A").getextrema()[1] >= 240
        assert min(image.size) >= 2


@pytest.mark.parametrize("count", (20, 32))
def test_overdraw_limit_combines_separately_admissible_scenes(count: int) -> None:
    from beatwright.author import CanvasRect, Group, Isolation, srgb
    from beatwright.targets.osu.bake import MAX_BAKE_WORK, admit_osu_plans

    layers = tuple(
        Rect(
            f"ink_{index}",
            WINDOW,
            960,
            540,
            srgb("#00ccff", alpha=0.9),
            transform=Transform(position=(480, 270)),
            order=index,
        )
        for index in range(count)
    )
    group = Group("all", WINDOW, layers, isolation=Isolation(CanvasRect(0, 0, 960, 540), 0.8))
    plans = []
    for name in ("z", "a"):
        scene = Scene(name, CANVAS, (group,), compositing_profile=ENCODED_PROFILE)
        plan = plan_osu_scene(validate_draw_scene(scene.lower().to_dict()), PROJECT)
        if count == 32:
            with pytest.raises(ValueError, match=r"work|32 Mi"):
                admit_osu_plans([plan], allow_static_bake=True)
            return
        admitted = admit_osu_plans([plan], allow_static_bake=True)
        assert MAX_BAKE_WORK // 2 < admitted["raster_work_pixels_upper_bound"] <= MAX_BAKE_WORK
        plans.append(plan)
    with pytest.raises(ValueError, match=r"work|32 Mi"):
        admit_osu_plans(plans, allow_static_bake=True)


def test_known_direct_texture_cost_is_checked_before_execution(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    from beatwright.targets.osu import bake as draw_osu_bake
    from beatwright.targets.osu.planning import plan_draw_set

    row = Rect("base", WINDOW, 20, 20, "#22ff00", transform=Transform(position=(40, 40)))
    scenes = {name: Scene(name, CANVAS, (row,)).lower().to_dict() for name in ("z", "a")}
    resources = validate_scene_set(scenes)
    # The two direct declarations share the generated white 1x1 texture.
    monkeypatch.setattr(draw_osu_bake, "MAX_ASSET_PIXELS", 1)
    _, fits = plan_draw_set(resources, PROJECT, directory=tmp_path)
    assert fits["ready"]
    monkeypatch.setattr(draw_osu_bake, "MAX_ASSET_PIXELS", 0)
    _, over = plan_draw_set(resources, PROJECT, directory=tmp_path)
    assert not over["ready"]
