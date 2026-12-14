"""Private adapter contracts against native-sampled frames and malformed input."""

from __future__ import annotations

import copy
from collections.abc import Callable
from dataclasses import FrozenInstanceError
from typing import Self

import pytest

from beatwright.author import Canvas, CanvasRect, Isolation, Rect, Scene, Transform, at_ms, srgb
from beatwright.author import Group as AuthorGroup
from beatwright.model import JsonObject
from beatwright.model.composition import ENCODED_PROFILE
from beatwright.runtime.raster_adapter import (
    EXPERIMENTAL_PROFILE,
    AdapterRefusal,
    Group,
    Request,
    adapt_sampled_frames,
    descriptor_wire,
)
from beatwright.runtime.scene import open_native


@pytest.fixture(scope="module")
def sampled() -> dict[str, object]:
    window = (at_ms(0), at_ms(100))
    rect = lambda name, x: Rect(  # noqa: E731
        name, window, 4, 4, srgb("#ff0000"), transform=Transform(position=(x, 4))
    )
    inner = AuthorGroup(
        "inner", window, (rect("inside", 4),), isolation=Isolation(CanvasRect(2, 0, 6, 8), 1)
    )
    outer = AuthorGroup(
        "outer", window, (rect("first", 2), inner), isolation=Isolation(CanvasRect(0, 0, 8, 8), 1)
    )
    scene = Scene(
        "scene",
        Canvas(8, 8),
        (rect("before", 2), outer, rect("after", 6)),
        compositing_profile=ENCODED_PROFILE,
    ).lower()
    with open_native(scene) as session:
        return session.sample(50)


def adapt(*frames: JsonObject) -> Request:
    return adapt_sampled_frames(
        frames,
        build_id="build",
        scene_ids=["scene"] * len(frames),
        logical_size=(8, 8),
        backing_size=(8, 8),
        profile=EXPERIMENTAL_PROFILE,
    )


@pytest.fixture
def synthetic() -> dict[str, object]:
    def row(name: str, x: int) -> JsonObject:
        return {
            "id": name,
            "kind": "rect",
            "map": {"a": 1.0, "b": 0.0, "c": 0.0, "d": 1.0, "tx": x, "ty": 4.0},
            "source_space": name,
            "destination_space": "canvas",
            "width": 4.0,
            "height": 4.0,
            "opacity": 1.0,
            "source_path": [name],
            "color": {"r": 1.0, "g": 0.0, "b": 0.0, "a": 1.0, "space": "encoded_srgb"},
        }

    def group(
        name: str, parent: str | None, first: int, end: int, bounds: JsonObject
    ) -> JsonObject:
        return {
            "id": name,
            "parent_id": parent,
            "first": first,
            "end": end,
            "bounds": bounds,
            "source_path": [name],
            "opacity": 1.0,
        }

    return {
        "composition_profile": ENCODED_PROFILE,
        "exact_time": {"numerator": "50", "denominator": "1"},
        "side": None,
        "drawables": [row("before", 2), row("first", 2), row("inside", 4), row("after", 6)],
        "passes": [
            group("outer", None, 1, 3, {"x": 0, "y": 0, "width": 8, "height": 8}),
            group("inner", "outer", 2, 3, {"x": 2, "y": 0, "width": 6, "height": 8}),
        ],
    }


def test_synthetic_wire_order_freeze_and_equal_intervals(synthetic: dict[str, object]) -> None:
    synthetic["passes"][1]["first"] = 1
    request = adapt(synthetic, synthetic)
    wire = descriptor_wire(request)
    assert len(wire["frames"]) == 2
    assert [x["kind"] for x in wire["frames"][0]["layers"]] == ["rectangle", "group", "rectangle"]
    assert wire["frames"][0]["layers"][1]["children"][0]["interval"] == [1, 3]
    assert wire == descriptor_wire(request)
    changed = copy.deepcopy(synthetic)
    changed["drawables"][0]["color"]["r"] = 0
    assert (
        descriptor_wire(adapt(changed, synthetic))["request_identity"] != wire["request_identity"]
    )
    changed = copy.deepcopy(synthetic)
    changed["exact_time"]["numerator"] = "51"
    assert (
        descriptor_wire(adapt(changed, synthetic))["request_identity"] != wire["request_identity"]
    )
    assert len(wire["frames"][0]["layers"][0]["source_identity"]) < 128
    # Ordinary vars() must not expose a writable dictionary behind frozen records.
    frame = request.frames[0]
    for record in (
        request,
        frame,
        frame.provenance,
        frame.layers[0],
        frame.layers[0].provenance,
        frame.layers[1],
    ):
        with pytest.raises(TypeError):
            vars(record)["rgba"] = (0, 0, 255, 255)
    assert descriptor_wire(request) == wire
    with pytest.raises(FrozenInstanceError):
        request.frames[0].layers = ()


def test_empty_disconnected_limits_and_unknown_fields(synthetic: dict[str, object]) -> None:
    empty = copy.deepcopy(synthetic)
    empty.update(drawables=[], passes=[])
    assert adapt(empty).frames[0].layers == ()
    bad = copy.deepcopy(synthetic)
    bad["passes"][0]["parent_id"] = "inner"
    with pytest.raises(AdapterRefusal, match="connected"):
        adapt(bad)
    bad = copy.deepcopy(synthetic)
    bad["drawables"][0]["mask"] = {}
    with pytest.raises(AdapterRefusal, match="fields"):
        adapt(bad)
    bad = copy.deepcopy(synthetic)
    bad["drawables"] *= 65
    with pytest.raises(AdapterRefusal, match="node limit"):
        adapt(bad)
    bad = copy.deepcopy(synthetic)
    bad["passes"] = [
        {**bad["passes"][0], "id": str(i), "parent_id": str(i - 1) if i else None}
        for i in range(17)
    ]
    with pytest.raises(AdapterRefusal, match="depth"):
        adapt(bad)


def test_exact_edges_and_grid_types(synthetic: dict[str, object]) -> None:
    synthetic["drawables"][0]["map"]["tx"] = 0.1
    with pytest.raises(AdapterRefusal, match="binary64"):
        adapt(synthetic)
    with pytest.raises(AdapterRefusal, match="grid"):
        adapt_sampled_frames(
            [],
            build_id="b",
            scene_ids=[],
            logical_size=(8, 8),
            backing_size=(8.0, 8),
            profile=EXPERIMENTAL_PROFILE,
        )
    with pytest.raises(AdapterRefusal, match="grid"):
        adapt_sampled_frames(
            [],
            build_id="b",
            scene_ids=[],
            logical_size=(4097, 8),
            backing_size=(4097, 8),
            profile=EXPERIMENTAL_PROFILE,
        )


def test_native_projected_active_pass_intervals() -> None:
    window = (at_ms(0), at_ms(100))
    early = Rect(
        "early", (at_ms(0), at_ms(40)), 4, 4, srgb("#ff0000"), transform=Transform(position=(2, 4))
    )
    late = Rect(
        "late", (at_ms(40), at_ms(100)), 4, 4, srgb("#0000ff"), transform=Transform(position=(6, 4))
    )
    inner = AuthorGroup(
        "inner", window, (early, late), isolation=Isolation(CanvasRect(0, 0, 8, 8), 1)
    )
    outer = AuthorGroup("outer", window, (inner,), isolation=Isolation(CanvasRect(0, 0, 8, 8), 1))
    scene = Scene("scene", Canvas(8, 8), (outer,), compositing_profile=ENCODED_PROFILE).lower()
    with open_native(scene) as session:
        first, second, empty = session.sample(20), session.sample(60), session.sample(100)
    request = adapt(first, second, empty)
    for frame in request.frames[:2]:
        outer_layer = frame.layers[0]
        assert outer_layer.interval == (0, 1)
        assert outer_layer.children[0].interval == (0, 1)
    assert request.frames[0].layers[0].children[0].children[0].rgba == (255, 0, 0, 255)
    assert request.frames[1].layers[0].children[0].children[0].rgba == (0, 0, 255, 255)
    assert request.frames[2].layers == ()


def test_native_sample_preserves_frames_passes_and_global_geometry(
    sampled: dict[str, object],
) -> None:
    frame = sampled
    request = adapt(frame, frame)
    first = request.frames[0]
    assert len(request.frames) == 2
    assert [x.provenance.item_id for x in first.layers] == [
        frame["drawables"][0]["id"],
        frame["passes"][0]["id"],
        frame["drawables"][-1]["id"],
    ]
    group = first.layers[1]
    assert isinstance(group, Group)
    assert group.interval == (1, 3)
    assert isinstance(group.children[1], Group)
    assert group.children[1].clip == (2, 0, 8, 8)
    assert group.children[1].children[0].destination == (2, 2, 4, 4)
    assert first.time == (("numerator", "50"), ("denominator", "1"), ("side", None))
    assert descriptor_wire(request)["frames"][0]["layers"][1]["children"][1]["clip"] == [2, 0, 6, 8]
    with pytest.raises(FrozenInstanceError):
        request.backend = "changed"


@pytest.mark.parametrize(
    "mutation, message",
    [
        (lambda f: f["drawables"][0].update(opacity=0.5), "opacity"),
        (lambda f: f["drawables"][0]["color"].update(r=128 / 255), "color.r"),
        (lambda f: f["drawables"][0]["map"].update(b=0.01), "axis-aligned"),
        (lambda f: f["passes"][0]["bounds"].update(x=0.5), "integral"),
        (lambda f: f["drawables"][0].update(kind="image"), "image"),
        (lambda f: f["passes"].reverse(), "preorder"),
        (lambda f: f["passes"][1].update(parent_id="missing"), "parent"),
        (lambda f: f["passes"][1].update(first=0), "nested"),
        (lambda f: f.update(composition_profile="other"), "profile"),
    ],
)
def test_refuses_unrepresentable_or_malformed(
    synthetic: dict[str, object], mutation: Callable[[dict[str, object]], None], message: str
) -> None:
    frame = copy.deepcopy(synthetic)
    mutation(frame)
    with pytest.raises(AdapterRefusal, match=message):
        adapt(frame)


def test_explicit_profile_and_unit_grid(synthetic: dict[str, object]) -> None:
    frame = synthetic
    with pytest.raises(AdapterRefusal, match="profile"):
        adapt_sampled_frames(
            [frame],
            build_id="b",
            scene_ids=["s"],
            logical_size=(8, 8),
            backing_size=(8, 8),
            profile="svg",
        )
    with pytest.raises(AdapterRefusal, match="grid"):
        adapt_sampled_frames(
            [frame],
            build_id="b",
            scene_ids=["s"],
            logical_size=(8, 8),
            backing_size=(16, 16),
            profile=EXPERIMENTAL_PROFILE,
        )


def test_profile_rejects_mutable_and_string_subclass_proxies() -> None:
    class MutableProfile(list):
        def __ne__(self: Self, other: object) -> bool:
            return False

    class ProfileString(str):
        pass

    for profile in (MutableProfile(), ProfileString(EXPERIMENTAL_PROFILE)):
        with pytest.raises(AdapterRefusal, match="profile"):
            adapt_sampled_frames(
                [],
                build_id="build",
                scene_ids=[],
                logical_size=(8, 8),
                backing_size=(8, 8),
                profile=profile,
            )


def test_empty_frame_set_retains_build_identity_in_wire() -> None:
    def request(build_id: str) -> Request:
        return adapt_sampled_frames(
            [],
            build_id=build_id,
            scene_ids=[],
            logical_size=(8, 8),
            backing_size=(8, 8),
            profile=EXPERIMENTAL_PROFILE,
        )

    first = request("first-build")
    second = request("second-build")
    first_wire = descriptor_wire(first)
    second_wire = descriptor_wire(second)
    assert first.build_id == first_wire["build_id"] == "first-build"
    assert second.build_id == second_wire["build_id"] == "second-build"
    assert first_wire["frames"] == second_wire["frames"] == []
    assert first_wire == descriptor_wire(first)
    assert first_wire["request_identity"] != second_wire["request_identity"]


def test_invalid_utf8_identities_refuse_and_multibyte_boundary(
    synthetic: dict[str, object],
) -> None:
    def request(build_id: str, scene_id: str, frame: JsonObject) -> Request:
        return adapt_sampled_frames(
            [frame],
            build_id=build_id,
            scene_ids=[scene_id],
            logical_size=(8, 8),
            backing_size=(8, 8),
            profile=EXPERIMENTAL_PROFILE,
        )

    with pytest.raises(AdapterRefusal, match="build identity"):
        request("\ud800", "scene", synthetic)
    with pytest.raises(AdapterRefusal, match="scene identity"):
        request("build", "\ud800", synthetic)
    invalid_path = copy.deepcopy(synthetic)
    invalid_path["drawables"][0]["source_path"] = ["\ud800"]
    with pytest.raises(AdapterRefusal, match="source path component"):
        request("build", "scene", invalid_path)
    assert request("é" * 64, "scene", synthetic).build_id == "é" * 64
    with pytest.raises(AdapterRefusal, match="build identity"):
        request("é" * 65, "scene", synthetic)
