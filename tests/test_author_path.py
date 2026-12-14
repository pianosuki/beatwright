"""Authored path preparation uses canonical, reproducible image coverage."""

from __future__ import annotations

import copy
import hashlib
import io
from dataclasses import replace
from pathlib import Path as FilePath

import pytest
from PIL import Image
from pytest import MonkeyPatch

from beatwright.author import (
    Canvas,
    Clip,
    Group,
    Path,
    PlacedClip,
    Scene,
    at_ms,
    lms,
    ms,
    srgb,
)
from beatwright.model.authoring import walk_path_geometries
from beatwright.model.composition import ENCODED_PROFILE
from beatwright.model.temporal.local import LocalInstant
from beatwright.render.geometry import renderer_signature
from beatwright.render.images import read_image
from beatwright.render.paths import (
    admit_path_geometries,
    prepare_path,
    reproduce_path_sources,
)
from beatwright.render.reference_sources import ReferencePreparationBudget
from beatwright.runtime.scene import _canonical, open_native, validate_draw_scene

RIBBON = (
    {"op": "M", "points": [-14, 0]},
    {"op": "Q", "points": [-6, -8, 0, 0]},
    {"op": "C", "points": [4, 8, 10, -5, 14, 0]},
)


def path(during: tuple[LocalInstant, LocalInstant] | None = None, **kwargs: object) -> Path:
    return Path(
        "ribbon",
        during or (at_ms(0), at_ms(100)),
        30,
        20,
        copy.deepcopy(RIBBON),
        srgb("#a43668"),
        **kwargs,
    )


def scene(*items: Path | PlacedClip) -> Scene:
    return Scene("paths", Canvas(960, 540), items, compositing_profile=ENCODED_PROFILE)


def test_context_path_capture_is_admitted_before_allocation(
    monkeypatch: MonkeyPatch, tmp_path: FilePath
) -> None:
    from beatwright.compiler.worker import CodeContext
    from beatwright.render import paths as draw_path

    context = CodeContext.__new__(CodeContext)
    context.directory = tmp_path
    context._draw_paths = {}
    context.reference_budget = ReferencePreparationBudget()
    context.reference_budget.capture_pixels = 64 * 1024 * 1024
    calls = []
    monkeypatch.setattr(draw_path, "prepare_path", lambda *args: calls.append(args))
    with pytest.raises(ValueError, match="pending work"):
        scene(path()).lower(path_resolver=context.resolve_path)
    assert calls == []
    assert context._draw_paths == {}


def test_context_path_capture_reuses_aggregate_admission(
    monkeypatch: MonkeyPatch, tmp_path: FilePath
) -> None:
    from beatwright.compiler.worker import CodeContext
    from beatwright.render import paths as draw_path

    context = CodeContext.__new__(CodeContext)
    context.directory = tmp_path
    context._draw_paths = {}
    context.reference_budget = ReferencePreparationBudget()
    geometry = path()._geometry()
    admit_path_geometries((geometry,), context.reference_budget)
    charge = context.reference_budget.capture_pixels
    calls = []

    def capture(*args: object) -> str:
        calls.append(args)
        return "captured"

    monkeypatch.setattr(draw_path, "prepare_path", capture)
    assert context.resolve_path(geometry) == "captured"
    assert context.resolve_path(geometry) == "captured"
    assert context.reference_budget.capture_pixels == charge
    assert len(calls) == 1


def test_authored_path_freezes_normalized_geometry() -> None:
    commands = list(copy.deepcopy(RIBBON))
    commands[0]["points"][0] = -14.0000000001
    authored = replace(path(), commands=commands)
    commands[0]["points"][0] = 0
    assert authored.commands == path().commands
    assert replace(authored, stroke_width=0.9).stroke_width == 0.9
    with pytest.raises(ValueError, match="explicit Scene compositing_profile"):
        Scene("paths", Canvas(960, 540), (authored,))
    with pytest.raises(ValueError, match="path resolver"):
        scene(authored).lower()
    with pytest.raises(ValueError, match="must be finite numbers"):
        replace(authored, commands=[{"op": "M", "points": [True, 0]}, commands[1]])
    with pytest.raises(ValueError, match="stroke width"):
        replace(authored, stroke_width=True)


def test_path_source_replays_and_refuses_changed_commands_and_dual_paint(
    tmp_path: FilePath,
) -> None:
    draw = (
        scene(path(stroke_width=0.9))
        .lower(path_resolver=lambda geometry: prepare_path(tmp_path, geometry))
        .to_dict()
    )
    assert validate_draw_scene(draw).to_dict() == draw
    record = draw["path_sources"]["records"][0]
    assert record["registration"] == "centered_viewport_v1"
    assert record["asset"]["pixel_width"] == 60
    assert record["asset"]["pixel_height"] == 40
    assert draw["drawables"][0]["asset"] == record["asset"]
    assert draw["drawables"][0]["kind"] == "image"
    with Image.open(io.BytesIO(read_image(tmp_path, record["asset"]))) as image:
        assert (
            hashlib.sha256(image.getchannel("A").tobytes()).hexdigest()
            == (record["coverage_sha256"])
        )
        assert all(lo == hi == 255 for lo, hi in image.getextrema()[:3])
        assert image.getchannel("A").getextrema() == (0, 255)

    cache = {}
    reproduce_path_sources(tmp_path, draw, cache)
    assert len(cache) == 1
    forged = copy.deepcopy(draw)
    forged["path_sources"]["records"][0]["coverage_sha256"] = "a" * 64
    assert validate_draw_scene(forged).to_dict() == forged
    with pytest.raises(ValueError, match="differs from reproduced"):
        reproduce_path_sources(tmp_path, forged, cache)
    forged["path_sources"]["records"][0]["path_fill"] = True
    with pytest.raises(ValueError, match="more than one ink"):
        validate_draw_scene(forged)


@pytest.mark.parametrize(("width", "pixels", "forged_width"), [(30, 60, 60.0), (0.5, 1, True)])
def test_path_sidecar_requires_integer_asset_dimensions(
    width: float, pixels: int, forged_width: bool | float
) -> None:
    authored = replace(path(), width=width)
    asset_digest = "a" * 64
    recorded = {
        **authored._geometry(),
        "profile": "host-resvg-path-v1",
        "registration": "centered_viewport_v1",
        "renderer": renderer_signature(),
        "asset": {
            "capture_sha256": asset_digest,
            "source_ref": f"sha256:{asset_digest}",
            "pixel_width": pixels,
            "pixel_height": 40,
        },
        "coverage_sha256": "b" * 64,
    }
    draw = scene(authored).lower(path_resolver=lambda _: _canonical(recorded))
    raw = draw.to_dict()
    sidecar = raw["path_sources"]["records"][0]
    sidecar["asset"]["pixel_width"] = forged_width

    with pytest.raises(ValueError, match="differs from drawable image geometry"):
        replace(draw, path_sources=(_canonical(sidecar),))
    with pytest.raises(ValueError, match="differs from drawable image geometry"):
        validate_draw_scene(raw)


def test_path_preflight_counts_clipped_placements_before_capture() -> None:
    visible = path((lms(0), lms(10)), stroke_width=0.9)
    clipped = replace(visible, id="clipped", during=(lms(15), lms(20)), width=2049, height=2049)
    group = Group("group", (lms(0), lms(10)), (visible, clipped))
    clip = Clip(ms(20), (group,))
    first = clip.place(id="a", at=at_ms(0))
    second = clip.place(id="b", at=at_ms(25))
    author = scene(first, second)
    geometries = list(walk_path_geometries(author.items))
    assert len(geometries) == 4
    with pytest.raises(ValueError, match="4 Mi-pixel"):
        admit_path_geometries(geometries, ReferencePreparationBudget())
    with pytest.raises(ValueError, match="256 authored"):
        admit_path_geometries([visible._geometry()] * 257, ReferencePreparationBudget())


def test_path_uses_normal_svg_composition_and_clips_to_authored_viewport(
    tmp_path: FilePath,
) -> None:
    import resvg_py

    from beatwright.author import Transform
    from beatwright.render.frames import render_draw_frames_svg

    author = Scene(
        "fill_path",
        Canvas(48, 32),
        (
            replace(
                path(),
                width=6,
                height=4,
                commands=(
                    ("M", (-4, -3)),
                    ("L", (4, -3)),
                    ("L", (4, 3)),
                    ("L", (-4, 3)),
                    ("Z", ()),
                ),
                ink=srgb("#ff0000"),
                opacity=0.5,
                transform=Transform(position=(12, 10)),
            ),
        ),
        compositing_profile=ENCODED_PROFILE,
    )
    draw = author.lower(path_resolver=lambda geometry: prepare_path(tmp_path, geometry))
    with open_native(draw) as session:
        sampled = session.sample(50)
    svg = render_draw_frames_svg(48, 32, [sampled], directory=tmp_path, transparent=True)
    png = resvg_py.svg_to_bytes(svg_string=svg, width=48, height=32)
    with Image.open(io.BytesIO(png)) as rendered:
        assert rendered.getpixel((12, 10)) == (255, 0, 0, 128)
        assert rendered.getpixel((15, 10))[3] == 0
        assert rendered.getpixel((12, 12))[3] == 0


def test_compiler_refuses_a_prepared_plan_from_an_author(tmp_path: FilePath) -> None:
    from beatwright.compiler.config import configure_scenes
    from beatwright.compiler.registry import CodeRegistry
    from beatwright.project import init_project

    init_project(tmp_path, "Path")
    source = tmp_path / "scenes/main.py"
    body = """
from beatwright.author import Path, Scene, at_ms, srgb
from beatwright.model.composition import ENCODED_PROFILE

def build(ctx):
    path = Path("ink", (at_ms(0), at_ms(100)), 30, 20,
                [("M", (-14, 0)), ("L", (14, 0))], srgb("#a43668"), stroke_width=1)
    scene = Scene("paths", ctx.canvas, (path,), compositing_profile=ENCODED_PROFILE)
    return scene
"""
    source.write_text(body)
    configure_scenes(tmp_path, 0, ("scenes.main",), ("scenes",))
    registry = CodeRegistry(tmp_path)
    registry.refresh()
    assert not registry.errors
    previous = registry.acquire()
    assert len(previous._verified_path_relations) == 1
    source.write_text(
        body.removesuffix("    return scene\n")
        + """
    import json

    def forge(geometry):
        source = json.loads(ctx.resolve_path(geometry))
        source["coverage_sha256"] = "a" * 64
        return json.dumps(source)

    return scene.lower(path_resolver=forge)
"""
    )
    registry.refresh()
    assert registry.acquire() is previous
    assert "must return beatwright.author.Scene" in registry.errors["scenes.main"]["message"]
