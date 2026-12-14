"""Affine author/draw contracts preserve local geometry and old scene versions."""

from __future__ import annotations

import copy
import json
import struct

import pytest

from beatwright.author import (
    Canvas,
    Clip,
    Group,
    Image,
    Rect,
    Scene,
    Transform,
    at_ms,
    curve,
    deg,
    lms,
    ms,
    tween,
)
from beatwright.model.affine import SpaceMap
from beatwright.model.ir.signals import Ref
from beatwright.runtime.scene import DrawSceneError, ImageAsset, _decode_frame, validate_draw_scene


def _bits(value: int) -> str:
    return struct.pack(">d", value).hex()


def _asset(ref: str) -> ImageAsset:
    return ImageAsset(ref, "a" * 64, 8, 4)


def test_group_map_opacity_and_version_boundary() -> None:
    ordinary = Scene(
        "old",
        Canvas(100, 100),
        (Rect("r", (at_ms(0), at_ms(100)), 20, 10, "#112233"),),
    ).lower()
    assert ordinary.version == 2
    assert "center_ref" in ordinary.to_dict()["drawables"][0]

    scene = Scene(
        "rig",
        Canvas(100, 100),
        (
            Group(
                "g",
                (at_ms(0), at_ms(100)),
                (
                    Rect(
                        "r",
                        (at_ms(0), at_ms(100)),
                        20,
                        10,
                        "#112233",
                        Transform(position=(5, 0)),
                        opacity=0.5,
                    ),
                ),
                Transform(position=(20, 30), rotation=deg(90)),
                opacity=0.5,
            ),
        ),
    )
    draw = scene.lower()
    assert draw.version == 3
    row = draw.to_dict()["drawables"][0]
    assert row["source_path"] == ["g", "r"]
    assert row["local_space"] != "canvas"
    assert "center_ref" not in row
    assert validate_draw_scene(draw.dumps()).dumps() == draw.dumps()
    results = draw.program.prepare().at(50, outputs=(Ref(row["map_ref"]), Ref(row["opacity_ref"])))
    transform = results[row["map_ref"]]
    assert isinstance(transform, SpaceMap)
    assert transform.matrix.apply_point(0, 0) == pytest.approx((20, 35))
    assert transform.source.id == row["local_space"]
    assert results[row["opacity_ref"]].value == 0.25


def test_image_descriptor_and_native_frame_decode() -> None:
    source = "sha256:" + "b" * 64
    image = Image(
        "logo", (at_ms(0), at_ms(100)), 40, 20, source, Transform(position=(50, 60), scale=(-1, 0))
    )
    draw = Scene("image", Canvas(100, 100), (image,)).lower(asset_resolver=_asset)
    admitted = validate_draw_scene(draw.dumps())
    row = draw.to_dict()["drawables"][0]
    assert row["asset"] == {
        "source_ref": source,
        "capture_sha256": "a" * 64,
        "pixel_width": 8,
        "pixel_height": 4,
    }
    assert row["source_path"] == ["logo"]
    assert draw.program.prepare().at(50, outputs=(Ref(row["map_ref"]),))[
        row["map_ref"]
    ].matrix.bounds(-20, -10, 20, 10) == (30, 60, 70, 60)
    values = [
        {
            "output": row["map_ref"],
            "value": {
                "type": "map",
                "source": row["local_space"],
                "destination": "canvas",
                "a": _bits(-1),
                "b": _bits(0),
                "c": _bits(0),
                "d": _bits(0),
                "tx": _bits(50),
                "ty": _bits(60),
            },
        },
        {"output": row["opacity_ref"], "value": {"type": "scalar", "bits": _bits(1)}},
    ]
    result = {
        "format": "beatwright.exact_result",
        "version": 1,
        "author_sha256": admitted.author_sha256,
        "plan_sha256": admitted.plan_sha256,
        "results": [{"query_index": 0, "status": "success", "values": values}],
    }
    frame = _decode_frame(
        admitted, json.dumps(result).encode(), 50, None, admitted.rects, admitted.output_ids
    )
    assert frame["drawables"][0]["map"] == {"a": -1, "b": 0, "c": 0, "d": 0, "tx": 50, "ty": 60}
    assert frame["drawables"][0]["asset"] == row["asset"]
    assert frame["drawables"][0]["source_space"] == row["local_space"]
    assert frame["drawables"][0]["destination_space"] == "canvas"

    bad = copy.deepcopy(draw.to_dict())
    bad["drawables"][0]["asset"]["pixel_width"] = 9
    with pytest.raises(DrawSceneError):
        validate_draw_scene(bad)
    bad = copy.deepcopy(draw.to_dict())
    bad["drawables"][0]["source_path"] = ["other"]
    with pytest.raises(DrawSceneError, match="source path"):
        validate_draw_scene(bad)
    with pytest.raises(DrawSceneError):
        ImageAsset(source, "a" * 64, 4096, 4096)
    with pytest.raises(ValueError, match="mismatched"):
        Scene("image", Canvas(100, 100), (image,)).lower(
            asset_resolver=lambda _: ImageAsset("sha256:" + "c" * 64, "a" * 64, 8, 4)
        )


def test_group_global_curve_and_clip_window() -> None:
    motion = curve((10, 0), (tween(at_ms(0), at_ms(100), (10, 0), (30, 0)),))
    group = Group(
        "g",
        (at_ms(20), at_ms(80)),
        (Rect("r", (at_ms(0), at_ms(100)), 10, 10, "#112233"),),
        Transform(position=motion),
    )
    draw = Scene("motion", Canvas(100, 100), (group,)).lower()
    row = draw.to_dict()["drawables"][0]
    assert row["exact_window"] == {
        "start": {"numerator": "20", "denominator": "1"},
        "end": {"numerator": "80", "denominator": "1"},
    }
    output = draw.program.prepare().at(50, outputs=(Ref(row["map_ref"]),))
    assert output[row["map_ref"]].matrix.tx == pytest.approx(20)

    clip = Clip(
        ms(100),
        (Group("g", (lms(20), lms(80)), (Rect("r", (lms(0), lms(100)), 10, 10, "#112233"),)),),
    )
    nested = Scene("nested", Canvas(100, 100), (clip.place(id="one", at=at_ms(1000)),)).lower()
    assert nested.to_dict()["drawables"][0]["source_path"] == ["one", "g", "r"]
    assert nested.rects[0].exact_window == (1020, 1080)


def test_component_shear_pivot_and_angle_curve() -> None:
    rotation = curve(deg(0), (tween(at_ms(0), at_ms(100), deg(0), deg(180)),))
    rect = Rect(
        "r",
        (at_ms(0), at_ms(100)),
        10,
        10,
        "#112233",
        Transform(position=(7, 9), pivot=(3, -2), rotation=rotation, shear=(2, 3), scale=(2, 1)),
    )
    draw = Scene("components", Canvas(100, 100), (rect,)).lower()
    row = draw.to_dict()["drawables"][0]
    transform = draw.program.prepare().at(50, outputs=(Ref(row["map_ref"]),))[row["map_ref"]]
    assert transform.matrix.apply_point(3, -2) == pytest.approx((10, 7))
    assert transform.matrix.apply_vector(1, 1) == pytest.approx((-13, 4))
