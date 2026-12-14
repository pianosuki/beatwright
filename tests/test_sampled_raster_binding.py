"""Capture uses the publication's immutable scenes even if decoded projections change."""

from __future__ import annotations

import json
import struct
from collections.abc import Callable
from dataclasses import FrozenInstanceError
from fractions import Fraction
from pathlib import Path
from types import ModuleType

import pytest
from pytest import MonkeyPatch

from beatwright.compiler.config import configure_scenes
from beatwright.compiler.registry import CodeRegistry
from beatwright.model import JsonObject
from beatwright.model.temporal.clips import Side
from beatwright.project import init_project
from beatwright.render.text_density import TextRasterTarget
from beatwright.runtime.engine import CancellationToken
from beatwright.runtime.raster_adapter import EXPERIMENTAL_PROFILE, AdapterRefusal, Request
from beatwright.runtime.raster_binding import (
    SampledRasterSnapshot,
    _PlanBudget,
    bind_snapshot,
    capture_build,
    request_command,
)
from beatwright.runtime.scene import NativeDrawSession, ValidatedDrawScene

SOURCE = """from beatwright.author import Canvas, Rect, Scene, Transform, at_ms, srgb
from beatwright.model.composition import ENCODED_PROFILE
def build(ctx):
    return Scene({name!r}, Canvas(64, 64), (
        Rect("shape", (at_ms(0), at_ms(100)), 2, 2, srgb({color!r}),
             transform=Transform(position=(4, 4))),
    ), compositing_profile=ENCODED_PROFILE)
"""


def test_capture_requires_published_build() -> None:
    with pytest.raises(TypeError, match="PublishedBuild"):
        capture_build({}, 25, backing_size=(64, 64), profile=EXPERIMENTAL_PROFILE)


def test_real_build_identity_order_and_private_sample_observation(tmp_path: Path) -> None:
    init_project(tmp_path, "Raster identity")
    path = tmp_path / "project.json"
    project = json.loads(path.read_text())
    project["canvas"] = {"width": 64, "height": 64}
    path.write_text(json.dumps(project))
    (tmp_path / "scenes/main.py").write_text(SOURCE.format(name="A", color="#ff0000"))
    (tmp_path / "scenes/second.py").write_text(SOURCE.format(name="B", color="#0000ff"))
    configure_scenes(tmp_path, 0, ("scenes.main", "scenes.second"), ("scenes",))
    registry = CodeRegistry(tmp_path, raster_target=lambda _: TextRasterTarget.canvas(64, 64))
    registry.refresh()
    assert not registry.errors
    build = registry.acquire()

    def capture(backing: tuple[int, int] = (64, 64)) -> SampledRasterSnapshot:
        return capture_build(build, "25/3", backing_size=backing, profile=EXPERIMENTAL_PROFILE)

    first = capture()
    assert [item.scene_id for item in first.scenes] == ["A", "B"]
    assert all(item.version == 4 and item.canvas[1:] == (64, 64) for item in first.scenes)
    assert first.build_id == build.id
    assert first.descriptor.frames[0].time[:2] == (
        ("numerator", "25"),
        ("denominator", "3"),
    )
    assert first == capture()
    for record in (first, first.descriptor, first.descriptor.frames[0].layers[0]):
        with pytest.raises(TypeError):
            vars(record)["rgba"] = (0, 0, 255, 255)
    assert first == capture()
    with pytest.raises(FrozenInstanceError):
        first.scenes = ()
    mutable = build.draw_frames("25/3")
    mutable[0]["drawables"][0]["destination_space"] = "tampered"
    mutable[0]["passes"].append({"operation": "unsupported"})
    assert first == capture()
    with pytest.raises(AdapterRefusal, match="unit backing"):
        capture((128, 128))
    session = build._draw_sessions.pop("B")
    try:
        with pytest.raises(AdapterRefusal, match="one to four"):
            capture()
    finally:
        build._draw_sessions["B"] = session
    # Reordering private session storage does not reorder the captured build.
    build._draw_sessions = dict(reversed(tuple(build._draw_sessions.items())))
    assert first == capture()
    command = json.loads(request_command(first))
    assert [row["rgba"] for row in command["layers"]] == [[255, 0, 0, 255], [0, 0, 255, 255]]


def test_captured_build_enters_real_rust_owner(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    from beatwright.runtime.engine import native_module

    native = native_module()
    init_project(tmp_path, "Raster binding")
    path = tmp_path / "project.json"
    project = json.loads(path.read_text())
    project["canvas"] = {"width": 64, "height": 64}
    path.write_text(json.dumps(project))
    (tmp_path / "scenes/main.py").write_text(SOURCE.format(name="A", color="#ff0000"))
    configure_scenes(tmp_path, 0, ("scenes.main",), ("scenes",))
    registry = CodeRegistry(tmp_path, raster_target=lambda _: TextRasterTarget.canvas(64, 64))
    registry.refresh()
    assert not registry.errors
    snapshot = capture_build(
        registry.acquire(), 25, backing_size=(64, 64), profile=EXPERIMENTAL_PROFILE
    )
    domain = native.ResourceDomain(1, 1, 1, 1, 1, sampler_bytes=65536, sampler_work=100000)
    with native.RasterOwner(domain) as owner:
        bound = bind_snapshot(owner, snapshot)
        from beatwright.runtime import raster_binding as binding

        original_loads = binding.json.loads
        failure = MemoryError("request publication")

        def parse_reply(data: bytes, *args: object, **kwargs: object) -> JsonObject:
            if type(data) is bytes and b'"handle"' in data:
                raise failure
            return original_loads(data, *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(binding.json, "loads", parse_reply)
            # More failures than the live-request cap must not consume slots or
            # retire the caller's earlier successful request.
            for _ in range(257):
                with pytest.raises(MemoryError) as caught:
                    bind_snapshot(owner, snapshot)
                assert caught.value is failure

        def refuse_record(*args: object, **kwargs: object) -> None:
            raise failure

        with monkeypatch.context() as patch:
            patch.setattr(binding, "BoundRasterRequest", refuse_record)
            with pytest.raises(MemoryError) as caught:
                bind_snapshot(owner, snapshot)
            assert caught.value is failure
        retry = bind_snapshot(owner, snapshot)
        owner.command(
            json.dumps(
                {"version": 1, "op": "release", "kind": "request", "handle": retry.handle}
            ).encode()
        )
        session = json.loads(
            owner.command(
                json.dumps({"version": 1, "op": "session", "request": bound.handle}).encode()
            )
        )["handle"]
        frame = json.loads(
            owner.command(json.dumps({"version": 1, "op": "render", "session": session}).encode())
        )["handle"]
        pixels = owner.read(frame)
        assert len(pixels) == 64 * 64 * 4
        assert pixels[(3 * 64 + 3) * 4 : (3 * 64 + 3) * 4 + 4] == bytes([255, 0, 0, 255])
        assert sum(pixels) == 4 * 510
    assert domain.sampler_snapshot() == {"bytes": 0, "work": 0}
    assert pixels[(3 * 64 + 3) * 4 : (3 * 64 + 3) * 4 + 4] == bytes([255, 0, 0, 255])


def test_hidden_reference_text_does_not_establish_rectangle_scene_support(tmp_path: Path) -> None:
    from beatwright.project.assets import import_font

    init_project(tmp_path, "Whole scene capability")
    path = tmp_path / "project.json"
    project = json.loads(path.read_text())
    project["canvas"] = {"width": 64, "height": 64}
    path.write_text(json.dumps(project))
    import_font(
        tmp_path, 0, "latin", Path(__file__).parent / "fixtures/fonts/dejavu/DejaVuSans.ttf"
    )
    (tmp_path / "scenes/main.py").write_text(
        """from beatwright.author import Canvas, Rect, ReferenceText, Scene, Text, at_ms
from beatwright.model.composition import ENCODED_PROFILE
def build(ctx):
    return Scene("mixed", Canvas(64, 64), (
        Rect("shape", (at_ms(0), at_ms(100)), 2, 2, "#ff0000"),
        Text("hidden", (at_ms(0), at_ms(10)), text="Ink", font=ctx.font("latin"),
             reference=ReferenceText()),
    ), compositing_profile=ENCODED_PROFILE)
"""
    )
    configure_scenes(tmp_path, 1, ("scenes.main",), ("scenes",))
    registry = CodeRegistry(tmp_path, raster_target=lambda _: TextRasterTarget.canvas(64, 64))
    registry.refresh()
    assert not registry.errors
    build = registry.acquire()
    assert build.scenes()["scenes/main.py"]["version"] == 5
    assert [row["kind"] for row in build.draw_frames(75)[0]["drawables"]] == ["rect"]
    with pytest.raises(AdapterRefusal, match="whole-scene version 4"):
        capture_build(build, 75, backing_size=(64, 64), profile=EXPERIMENTAL_PROFILE)


def _publish(
    tmp_path: Path, source: str, *, size: tuple[int, int] = (64, 64), first: str | None = None
) -> CodeRegistry:
    init_project(tmp_path, "Whole raster preparation")
    path = tmp_path / "project.json"
    project = json.loads(path.read_text())
    project["canvas"] = dict(zip(("width", "height"), size, strict=True))
    path.write_text(json.dumps(project))
    entries = ("scenes.main",)
    (tmp_path / "scenes/main.py").write_text(source if first is None else first)
    if first is not None:
        (tmp_path / "scenes/second.py").write_text(source)
        entries += ("scenes.second",)
    configure_scenes(tmp_path, 0, entries, ("scenes",))
    registry = CodeRegistry(tmp_path, raster_target=lambda _: TextRasterTarget.canvas(*size))
    registry.refresh()
    assert not registry.errors
    return registry


_STATIC_SOURCE = """from beatwright.author import (
    Canvas, CanvasRect, Group, Isolation, Rect, Scene, Transform, at_ms
)
from beatwright.model.composition import ENCODED_PROFILE

def build(ctx):
    before = (at_ms(0), at_ms(10))
    after = (at_ms(10), at_ms(100))
    inside = Rect("red", before, 6, 6, "#ff0000",
                  transform=Transform(position=(3, 4)))
    group = Group("group", before, (inside,),
                  transform=Transform(position=(1, 0)),
                  isolation=Isolation(CanvasRect(2, 2, 4, 4), 1))
    blue = Rect("blue", after, 2, 2, "#0000ff",
                transform=Transform(position=(4, 4)))
    return Scene("first", Canvas(64, 64), (group, blue), compositing_profile=ENCODED_PROFILE)
"""


def test_signed_zero_matches_native_observation_and_selects_byte_zero(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    from beatwright.runtime.raster_adapter import adapt_sampled_frames
    from beatwright.runtime.raster_binding import prepare_build, sample_prepared
    from beatwright.runtime.scene import NativeDrawSession

    source = """from beatwright.author import Canvas, Rect, Scene, Transform, at_ms
from beatwright.model.curves import Color, ColorSpace
from beatwright.model.composition import ENCODED_PROFILE

def build(ctx):
    colors = ((-0.0, 58 / 255), (0.0, 58 / 255), (-0.0, 0), (0.0, 0))
    rows = tuple(
        Rect(f"row-{i}", (at_ms(0), at_ms(10)), 2, 2,
             Color(red, green, 1, 1, ColorSpace.ENCODED_SRGB),
             transform=Transform(position=(4 + i * 2, 4)))
        for i, (red, green) in enumerate(colors)
    )
    return Scene("signed-zero", Canvas(64, 64), rows, compositing_profile=ENCODED_PROFILE)
"""
    build = _publish(tmp_path, source).acquire()
    options = {"backing_size": (64, 64), "profile": EXPERIMENTAL_PROFILE}
    prepared = prepare_build(build, **options)
    frames = build.draw_frames(5)
    zero_bits = ["8000000000000000", "0000000000000000"]
    assert [
        struct.pack(">d", row["color"]["r"]).hex() for row in frames[0]["drawables"]
    ] == zero_bits * 2
    mixed = [[0, 58, 255, 255]] * 2
    endpoints = [[0, 0, 255, 255]] * 2
    sampled = sample_prepared(prepared, 5)
    assert [row["rgba"] for row in json.loads(request_command(sampled))["layers"]] == (
        mixed + endpoints
    )

    frames[0]["drawables"] = frames[0]["drawables"][2:]
    legacy = adapt_sampled_frames(
        frames, build_id=build.id, scene_ids=("signed-zero",), logical_size=(64, 64), **options
    )
    assert [list(row.rgba) for row in legacy.frames[0].layers] == endpoints

    original = NativeDrawSession.sample

    def change_zero_sign(session: NativeDrawSession, *args: object, **kwargs: object) -> JsonObject:
        frame = original(session, *args, **kwargs)
        frame["drawables"][0]["color"]["r"] = 0.0
        return frame

    monkeypatch.setattr(NativeDrawSession, "sample", change_zero_sign)
    with pytest.raises(AdapterRefusal, match="disagree with preparation"):
        sample_prepared(prepared, 5)


@pytest.mark.parametrize(
    ("replacement", "message"),
    [
        ("Transform(position=(4, 4), rotation=deg(1))", "axis-aligned"),
        ("Transform(position=(4, 4)), opacity=0.5", "representable as a byte"),
        (
            "Transform(position=(4, 4)), opacity=curve(1, (step(at_ms(5), 0),))",
            "cannot prove static",
        ),
        (
            "Transform(position=curve((4, 4), (tween(at_ms(3), at_ms(7), (4, 4), (6, 4)),)))",
            "step-only translation",
        ),
        ('Transform(position=(4, 4)), tint="#555555"', "representable as a byte"),
        ("Transform(position=(4, 4), scale=(40, 40))", "producer limit"),
    ],
)
def test_later_scene_inactive_properties_fail_before_any_sample(
    tmp_path: Path, monkeypatch: MonkeyPatch, replacement: str, message: str
) -> None:
    from beatwright.runtime.raster_binding import prepare_build
    from beatwright.runtime.scene import NativeDrawSession

    first = SOURCE.format(name="first", color="#ff0000")
    second = (
        SOURCE.format(name="second", color="#ffffff")
        .replace("at_ms, srgb", "at_ms, srgb, curve, step, tween, deg")
        .replace("at_ms(100)", "at_ms(10)")
        .replace("Transform(position=(4, 4))", replacement)
    )
    build = _publish(tmp_path, second, first=first).acquire()

    def unexpected_sample(*args: object, **kwargs: object) -> None:
        pytest.fail("preparation sampled a scene")

    monkeypatch.setattr(NativeDrawSession, "sample", unexpected_sample)
    with pytest.raises(AdapterRefusal, match=message):
        prepare_build(build, backing_size=(96, 96), profile=EXPERIMENTAL_PROFILE)


_STEP_SOURCE = """from fractions import Fraction
from beatwright.author import Canvas, Group, Rect, Scene, Transform, at_ms, curve, step
from beatwright.model.composition import ENCODED_PROFILE

def build(ctx):
    window = (at_ms(20), at_ms(30))
    moving = Rect("moving", window, 2, 2, "#3a00ff", transform=Transform(position=curve(
        (90, 4), (step(at_ms(20), (4, 4)), step(at_ms(Fraction(61, 3)), (8, 4)),
                  step(at_ms(30), (90, 4))),
    )))
    group = Group("parent", window, (moving,), transform=Transform(position=(1, 0)))
    visible_later = Rect("later", (at_ms(25), at_ms(35)), 2, 2, "#ffffff",
                         transform=Transform(position=(12, 4)))
    return Scene("step", Canvas(64, 64), (group, visible_later),
                 compositing_profile=ENCODED_PROFILE)
"""


def test_prepared_step_motion_has_exact_side_and_timed_membership(tmp_path: Path) -> None:
    from fractions import Fraction

    from beatwright.model.temporal import Side
    from beatwright.runtime.raster_binding import prepare_build, sample_prepared

    build = _publish(tmp_path, _STEP_SOURCE).acquire()
    prepared = prepare_build(build, backing_size=(64, 64), profile=EXPERIMENTAL_PROFILE)
    member = json.loads(prepared.receipt_json)["membership"][0]
    assert len(member["alternatives"]) == 1
    alternative = member["alternatives"][0]
    assert alternative["id"] == member["rows"][0]["id"]
    assert member["rows"][0]["map"]["tx"] == 5
    assert alternative["states"][0]["map"]["tx"] == 9
    assert alternative["states"][0]["cut"] == {"numerator": "61", "denominator": "3"}

    def origins(at: Fraction | int, side: Side | None = None) -> list[int]:
        sample = sample_prepared(prepared, at, side=side)
        return [
            layer["destination"]["x"] for layer in json.loads(request_command(sample))["layers"]
        ]

    cut = Fraction(61, 3)
    offset = Fraction(1, 10**40)
    assert float(cut - offset) == float(cut + offset)
    assert origins(20, Side.LEFT) == []
    assert origins(20) == [4]
    assert origins(cut - offset) == [4]
    assert origins(cut, Side.LEFT) == [4]
    assert origins(cut, Side.RIGHT) == [8]
    assert origins(cut) == [8]
    assert origins(cut + offset) == [8]
    assert origins(25, Side.LEFT) == [8]
    assert origins(25) == [8, 11]
    assert origins(30, Side.LEFT) == [8, 11]
    assert origins(30) == [11]
    assert origins(35) == []


def test_moving_rectangle_whole_member_alternative_is_checked_before_sampling(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    from beatwright.runtime.raster_binding import prepare_build
    from beatwright.runtime.scene import NativeDrawSession

    source = _STEP_SOURCE.replace("Fraction(61, 3)), (8, 4)", "Fraction(61, 3)), (80, 4)")
    build = _publish(tmp_path, source).acquire()

    def unexpected_sample(*args: object, **kwargs: object) -> None:
        pytest.fail("preparation sampled before rejecting the invalid all-member alternative")

    monkeypatch.setattr(NativeDrawSession, "sample", unexpected_sample)
    with pytest.raises(AdapterRefusal, match="rectangle destination is empty"):
        prepare_build(build, backing_size=(64, 64), profile=EXPERIMENTAL_PROFILE)


@pytest.mark.parametrize(
    ("limit", "value", "message"),
    [
        ("_MAX_ALTERNATIVES", 0, "alternative limit"),
        ("_MAX_SAMPLE_VISITS", 1, "aggregate finite-state work limit"),
        ("_MAX_MOTION_RECEIPT_BYTES", 1024, "finite-state receipt byte limit"),
    ],
)
def test_motion_limits_refuse_before_native_sampling(
    tmp_path: Path, monkeypatch: MonkeyPatch, limit: str, value: int, message: str
) -> None:
    from beatwright.runtime import raster_binding as binding
    from beatwright.runtime.scene import NativeDrawSession

    build = _publish(tmp_path, _STEP_SOURCE).acquire()
    monkeypatch.setattr(binding, limit, value)

    def unexpected_sample(*args: object, **kwargs: object) -> None:
        pytest.fail("preparation sampled a scene before charging the complete proof")

    monkeypatch.setattr(NativeDrawSession, "sample", unexpected_sample)
    with pytest.raises(AdapterRefusal, match=message):
        binding.prepare_build(build, backing_size=(64, 64), profile=EXPERIMENTAL_PROFILE)


def test_simultaneous_steps_charge_all_member_cartesian_product(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    from beatwright.runtime.raster_binding import prepare_build
    from beatwright.runtime.scene import NativeDrawSession

    source = _STEP_SOURCE.replace(
        "from fractions", "from dataclasses import replace\nfrom fractions"
    ).replace("(group, visible_later)", "tuple(replace(moving, id=f'row-{i}') for i in range(6))")
    build = _publish(tmp_path, source).acquire()

    def unexpected_sample(*args: object, **kwargs: object) -> None:
        pytest.fail("preparation sampled before charging all 64 complete operator combinations")

    monkeypatch.setattr(NativeDrawSession, "sample", unexpected_sample)
    with pytest.raises(AdapterRefusal, match="aggregate finite-state work limit"):
        prepare_build(build, backing_size=(64, 64), profile=EXPERIMENTAL_PROFILE)


def test_proof_admits_even_unsynchronized_all_member_combinations(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    from beatwright.runtime import raster_binding as binding

    source = _STEP_SOURCE.replace(
        "from fractions", "from dataclasses import replace\nfrom fractions"
    ).replace("(group, visible_later)", "(moving, replace(moving, id='second'))")
    build = _publish(tmp_path, source).acquire()
    preflight = binding._preflight
    complete_cases = set()

    def observe(native: ModuleType, descriptor: Request) -> None:
        frame = descriptor.frames[0]
        if dict(frame.time)["numerator"] == "0":
            complete_cases.add(tuple(layer.destination[0] for layer in frame.layers))
        return preflight(native, descriptor)

    monkeypatch.setattr(binding, "_preflight", observe)
    binding.prepare_build(build, backing_size=(64, 64), profile=EXPERIMENTAL_PROFILE)
    assert complete_cases == {(3, 3), (3, 7), (7, 3), (7, 7)}


def test_prepare_refuses_native_disagreement_in_step_alternative(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    from fractions import Fraction

    from beatwright.model.temporal import Side
    from beatwright.runtime.raster_binding import prepare_build
    from beatwright.runtime.scene import NativeDrawSession

    build = _publish(tmp_path, _STEP_SOURCE).acquire()
    sample = NativeDrawSession.sample

    def different_position(
        session: NativeDrawSession, time: Fraction, *, side: Side, token: CancellationToken | None
    ) -> JsonObject:
        frame = sample(session, time, side=side, token=token)
        if time == Fraction(61, 3) and side is Side.RIGHT:
            frame["drawables"][0]["map"]["tx"] += 1
        return frame

    monkeypatch.setattr(NativeDrawSession, "sample", different_position)
    with pytest.raises(AdapterRefusal, match="values disagree with preparation"):
        prepare_build(build, backing_size=(64, 64), profile=EXPERIMENTAL_PROFILE)


def test_preparation_rejects_a_nonidentity_translation_clock(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    from beatwright.runtime import raster_binding as binding

    build = _publish(tmp_path, _STEP_SOURCE).acquire()
    outputs = binding._plan_outputs

    def reverse(
        scene: ValidatedDrawScene, budget: _PlanBudget
    ) -> tuple[JsonObject, JsonObject, frozenset[str]]:
        plan, values, constants = outputs(scene, budget)
        placed = next(
            clock for clock in plan["clocks"] if clock["id"] == plan["bindings"][0]["clock"]
        )
        placed["source_rate"] = {"numerator": "-1", "denominator": "1"}
        placed["source_start"] = placed["source_extent"]
        return plan, values, constants

    monkeypatch.setattr(binding, "_plan_outputs", reverse)
    with pytest.raises(AdapterRefusal, match="forward identity millisecond clock"):
        binding.prepare_build(build, backing_size=(64, 64), profile=EXPERIMENTAL_PROFILE)


def test_fixed_grid_receipt_pass_projection_and_native_bytes(tmp_path: Path) -> None:
    import hashlib

    from beatwright.model.temporal import Side
    from beatwright.runtime.engine import native_module
    from beatwright.runtime.raster_binding import preparation_wire, prepare_build, sample_prepared

    build = _publish(tmp_path, _STATIC_SOURCE).acquire()
    prepared = prepare_build(
        build,
        backing_size=(96, 100),
        css_size=(37.25, 19.5),
        dpr=1.5,
        profile=EXPERIMENTAL_PROFILE,
    )
    receipt = preparation_wire(prepared)
    assert hashlib.sha256(prepared.receipt_json).hexdigest() == prepared.identity
    assert receipt["engine"] == build.engine
    assert receipt["grid"] == prepared.grid.wire()
    assert prepared.grid.offset == (0, 2)
    assert [row["source_path"] for row in receipt["membership"][0]["rows"]] == [
        ["group", "red"],
        ["blue"],
    ]
    receipt["membership"][0]["rows"].clear()
    assert len(preparation_wire(prepared)["membership"][0]["rows"]) == 2
    with pytest.raises(FrozenInstanceError):
        prepared.grid.css = (1.0, 1.0)

    left = sample_prepared(prepared, 10, side=Side.LEFT)
    right = sample_prepared(prepared, 10)
    group = json.loads(request_command(left))["layers"][0]
    assert group["clip"] == {"x": 3, "y": 5, "width": 6, "height": 6, "stride": 24}
    assert group["children"][0]["grid"] == prepared.grid.wire()
    assert right.descriptor.frames[0].layers[0].rgba == (0, 0, 255, 255)
    assert right.identity != left.identity

    native = native_module()
    domain = native.ResourceDomain(1, 1, 1, 1, 1, sampler_bytes=100_000, sampler_work=1_000_000)
    with native.RasterOwner(domain) as owner:
        request = bind_snapshot(owner, left)
        session = json.loads(
            owner.command(
                json.dumps({"version": 1, "op": "session", "request": request.handle}).encode()
            )
        )["handle"]
        frame = json.loads(
            owner.command(json.dumps({"version": 1, "op": "render", "session": session}).encode())
        )["handle"]
        pixels = owner.read(frame)
        expected = bytearray(96 * 100 * 4)
        for y in range(5, 11):
            expected[(y * 96 + 3) * 4 : (y * 96 + 9) * 4] = bytes([255, 0, 0, 255]) * 6
        assert pixels == expected
    assert domain.sampler_snapshot() == {"bytes": 0, "work": 0}


def test_preparation_refuses_fractional_pass_and_native_budget_before_sampling(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    from beatwright.runtime.raster_binding import prepare_build
    from beatwright.runtime.scene import NativeDrawSession

    build = _publish(tmp_path, _STATIC_SOURCE).acquire()
    monkeypatch.setattr(NativeDrawSession, "sample", lambda *_: pytest.fail("sampled during prep"))
    with pytest.raises(AdapterRefusal, match="fractional backing edges"):
        prepare_build(build, backing_size=(96, 99), profile=EXPERIMENTAL_PROFILE)

    # The rectangle fits the producer cap. Its backing allocation
    # exceeds the native browser limit.
    large_box = (4096, 64)
    other = tmp_path / "other"
    other.mkdir()
    source = SOURCE.format(name="small", color="#ff0000").replace(
        "Canvas(64, 64)", "Canvas(4096, 64)"
    )
    canvas_build = _publish(other, source, size=large_box).acquire()
    with pytest.raises(AdapterRefusal, match="raster request admission refused"):
        prepare_build(canvas_build, backing_size=(4096, 4096), profile=EXPERIMENTAL_PROFILE)


def test_sample_must_match_prepared_rows_passes_and_exact_query(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    from beatwright.runtime.engine import native_module
    from beatwright.runtime.raster_binding import prepare_build, sample_prepared
    from beatwright.runtime.scene import DrawSceneError, NativeDrawSession

    build = _publish(tmp_path, _STATIC_SOURCE.replace("#ff0000", "#3a7d21")).acquire()
    prepared = prepare_build(build, backing_size=(64, 64), profile=EXPERIMENTAL_PROFILE)
    original = NativeDrawSession.sample
    token = native_module().CancellationToken()
    token.cancel()
    with pytest.raises(DrawSceneError, match="cancelled"):
        sample_prepared(prepared, 5, token=token)
    expected = sample_prepared(prepared, 5)

    def bad_map(frame: JsonObject) -> None:
        frame["drawables"][0]["map"]["tx"] += 1

    def bad_source_space(frame: JsonObject) -> None:
        frame["drawables"][0]["source_space"] += "-wrong"

    def bad_pass(frame: JsonObject) -> None:
        frame["passes"][0]["bounds"]["x"] += 1

    def bad_time(frame: JsonObject) -> None:
        frame["exact_time"]["numerator"] = "6"

    def bad_rgb(frame: JsonObject) -> None:
        frame["drawables"][0]["color"]["r"] = 59 / 255

    for tamper in (
        bad_map,
        bad_source_space,
        bad_pass,
        bad_time,
        bad_rgb,
        lambda frame: frame["drawables"].clear(),
    ):

        def altered(
            session: NativeDrawSession,
            *args: object,
            tamper: Callable[[JsonObject], None] = tamper,
            **kwargs: object,
        ) -> JsonObject:
            frame = original(session, *args, **kwargs)
            tamper(frame)
            return frame

        with monkeypatch.context() as patch:
            patch.setattr(NativeDrawSession, "sample", altered)
            with pytest.raises(AdapterRefusal, match="disagree with preparation"):
                sample_prepared(prepared, 5)
    assert sample_prepared(prepared, 5) == expected


@pytest.mark.parametrize("first_byte", (0, 64, 128, 192))
def test_all_canonical_rgb_bytes_reach_native_raster(tmp_path: Path, first_byte: int) -> None:
    from beatwright.runtime.engine import native_module
    from beatwright.runtime.raster_adapter import adapt_sampled_frames
    from beatwright.runtime.raster_binding import preparation_wire, prepare_build, sample_prepared

    source = """from beatwright.author import Canvas, Rect, Scene, Transform, at_ms, srgb
from beatwright.model.composition import ENCODED_PROFILE
from beatwright.model.curves import Color, ColorSpace

def build(ctx):
    def paint(i):
        if i == 58:
            return Color(i / 255, (255 - i) / 255, 33 / 255, 1, ColorSpace.ENCODED_SRGB)
        return srgb(f"#{i:02x}{255 - i:02x}21")
    rows = tuple(
        Rect(f"row-{i}", (at_ms(0), at_ms(10)), 1, 1, paint(i),
             transform=Transform(position=(i % 16 + 0.5, i // 16 + 0.5)))
        for i in range(FIRST_BYTE, FIRST_BYTE + 64)
    )
    return Scene("palette", Canvas(64, 64), rows, compositing_profile=ENCODED_PROFILE)
"""
    build = _publish(tmp_path, source.replace("FIRST_BYTE", str(first_byte))).acquire()
    options = {"backing_size": (64, 64), "profile": EXPERIMENTAL_PROFILE}
    prepared = prepare_build(build, **options)
    pixels_by_row = [[i, 255 - i, 33, 255] for i in range(first_byte, first_byte + 64)]
    receipt = preparation_wire(prepared)
    assert [row["rgba"] for row in receipt["membership"][0]["operators"]] == pixels_by_row
    sample = sample_prepared(prepared, 5)
    assert [row["rgba"] for row in json.loads(request_command(sample))["layers"]] == pixels_by_row
    with pytest.raises(AdapterRefusal, match="representable as a byte"):
        adapt_sampled_frames(
            build.draw_frames(5),
            build_id=build.id,
            scene_ids=("palette",),
            logical_size=(64, 64),
            **options,
        )
    native = native_module()
    domain = native.ResourceDomain(1, 1, 1, 1, 1, sampler_bytes=100_000, sampler_work=1_000_000)
    with native.RasterOwner(domain) as owner:
        request = bind_snapshot(owner, sample)
        session = json.loads(
            owner.command(
                json.dumps({"version": 1, "op": "session", "request": request.handle}).encode()
            )
        )["handle"]
        frame = json.loads(
            owner.command(json.dumps({"version": 1, "op": "render", "session": session}).encode())
        )["handle"]
        pixels = owner.read(frame)
        expected = bytearray(64 * 64 * 4)
        for i, rgba in enumerate(pixels_by_row, start=first_byte):
            offset = (i // 16 * 64 + i % 16) * 4
            expected[offset : offset + 4] = bytes(rgba)
        assert pixels == expected


@pytest.mark.parametrize(
    ("paint", "replacement", "message"),
    [
        ("Color(0.5, 0, 0, 1, ColorSpace.ENCODED_SRGB)", "", "canonical normalized byte"),
        (
            "Color(nextafter(58 / 255, 0), 0, 0, 1, ColorSpace.ENCODED_SRGB)",
            "",
            "canonical normalized byte",
        ),
        (
            "Color(nextafter(58 / 255, 1), 0, 0, 1, ColorSpace.ENCODED_SRGB)",
            "",
            "canonical normalized byte",
        ),
        ("srgb('#3a0000', alpha=58 / 255)", "", "color.a is not exactly"),
        ("srgb('#3a0000')", ', tint="#ffffff"', "color.r is not exactly"),
        ("srgb('#3a0000')", ", opacity=58 / 255", "drawable opacity is not exactly"),
    ],
)
def test_noncanonical_or_unproven_inactive_paint_refuses(
    tmp_path: Path, monkeypatch: MonkeyPatch, paint: str, replacement: str, message: str
) -> None:
    from beatwright.runtime.raster_binding import prepare_build
    from beatwright.runtime.scene import NativeDrawSession

    first = SOURCE.format(name="first", color="#ff0000")
    second = (
        "from math import nextafter\nfrom beatwright.model.curves import Color, ColorSpace\n"
        + SOURCE.format(name="second", color="#ffffff")
        .replace("srgb('#ffffff')", paint)
        .replace("at_ms(0)", "at_ms(50)")
        .replace("Transform(position=(4, 4))", "Transform(position=(4, 4))" + replacement)
    )
    build = _publish(tmp_path, second, first=first).acquire()
    monkeypatch.setattr(NativeDrawSession, "sample", lambda *_: pytest.fail("sampled during prep"))
    with pytest.raises(AdapterRefusal, match=message):
        prepare_build(build, backing_size=(64, 64), profile=EXPERIMENTAL_PROFILE)
