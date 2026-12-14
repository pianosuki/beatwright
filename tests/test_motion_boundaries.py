"""Check held-motion phase, arithmetic, placement and admission independently."""

from __future__ import annotations

import io
import os
from dataclasses import replace
from fractions import Fraction
from pathlib import Path

import pytest
import resvg_py
from PIL import Image, ImageChops
from pytest import MonkeyPatch

from beatwright.author import (
    Canvas,
    CanvasRect,
    Group,
    Isolation,
    Rect,
    Scene,
    Transform,
    at_ms,
    curve,
    srgb,
    step,
    tween,
)
from beatwright.compiler.snapshot import SnapshotCancelled
from beatwright.model import JsonObject
from beatwright.model.composition import ENCODED_PROFILE
from beatwright.model.curves import Scalar
from beatwright.model.ir.signals import Arithmetic, Constant, Ref, ScalarMath, Signal
from beatwright.render.frames import render_draw_frames_svg
from beatwright.runtime.resources import ValidatedSceneSet, validate_scene_set
from beatwright.runtime.scene import DrawScene, open_native
from beatwright.targets.osu.canvas import canvas_projection, fit_native_svg
from beatwright.targets.osu.commands import DrawOsuUnsupported
from beatwright.targets.osu.planning import PreparedOsuScene, plan_draw_set, prepare_draw_set
from beatwright.targets.osu.readback import load_delivery, render_loaded_frame

PROJECT = {"canvas": {"width": 127, "height": 128}}
DURING = (at_ms(5), at_ms(32))
CLIP = CanvasRect(5, 5, 110, 110)


def make_group(
    *, x: float = 65.125, shift: int = -32, bounds: CanvasRect = CLIP, opacity: int = 1
) -> Group:
    movement = curve(
        (x, 40.5),
        (step(at_ms(19), (x + shift, 72.5)), step(at_ms(20), (x, 40.5))),
    )
    children = (
        Rect("lo", DURING, 12, 9.5, srgb("#fc2277", alpha=0.8), Transform((0.25, 0.5))),
        Group(
            "nested",
            DURING,
            (Rect("hi", DURING, 8.5, 5.25, srgb("#114470", alpha=0.6), Transform((2.25, 1.5))),),
            isolation=Isolation(CLIP, 0.7),
        ),
    )
    return Group(
        "unit", DURING, children, Transform(movement), isolation=Isolation(bounds, opacity)
    )


def direct(name: str) -> Rect:
    movement = curve((10, 15), (tween(*DURING, (10, 15), (12, 15)),))
    return Rect(name, DURING, 2, 2, srgb("#225588"), Transform(movement))


def lower(*items: Group | Rect) -> DrawScene:
    return Scene("review", Canvas(127, 128), items, compositing_profile=ENCODED_PROFILE).lower()


def resources(scene: DrawScene) -> ValidatedSceneSet:
    return validate_scene_set({"review": scene.to_dict()})


def test_fractional_render_phase_can_change_at_integer_displacement() -> None:
    # The native rect path resolves this off-grid fractional edge on opposite
    # sides of a raster coverage threshold after an exact integer displacement.
    def render(origin: int) -> Image.Image:
        center = origin + 0.1249847412109375 + 3.6875
        svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" width="960" height="8">'
            f'<rect x="-3.6875" y="1.25" transform="matrix(1 0 0 1 {center} 0)" '
            'width="7.375" height="3.5" fill="#cc8844" opacity="0.6"/></svg>'
        )
        with Image.open(io.BytesIO(resvg_py.svg_to_bytes(svg_string=svg))) as image:
            return image.convert("RGBA").crop((origin - 1, 0, origin + 10, 8))

    # Find an actual threshold crossing in the backend's matrix path.
    errors = [
        ImageChops.difference(render(origin), render(origin + 512)).getchannel("A").getextrema()[1]
        for origin in (1, 12, 220)
    ]
    assert max(errors) == 38


@pytest.mark.parametrize(
    ("group", "reason"),
    (
        (make_group(x=33.125, shift=32, bounds=CanvasRect(45, 5, 72, 110)), "clip"),
        (make_group(x=65.12498474121094), "dyadic"),
    ),
)
def test_unqualified_group_is_local_between_direct_siblings(
    tmp_path: Path, group: Group, reason: str
) -> None:
    scenes, _ = plan_draw_set(
        resources(lower(direct("before"), group, direct("after"))),
        PROJECT,
        directory=tmp_path,
        allow_static_bake=True,
    )
    before, failed, after = scenes[0].operations
    assert [(o.source_path, o.classification) for o in (before, failed, after)] == [
        (("before",), "direct"),
        (("unit",), "unsupported"),
        (("after",), "direct"),
    ]
    assert reason in failed.reason


def test_amplified_subnormal_root_fade_refuses_only_its_unit(tmp_path: Path) -> None:
    lo, hi = 2.0**-1074, 2.0**-1073
    scene = lower(
        direct("before"), make_group(opacity=curve(lo, (tween(*DURING, lo, hi),))), direct("after")
    )
    outer, inner = scene.composition.passes
    nodes = list(scene.program.signals)
    root = outer.opacity_ref
    for i, factor in enumerate((2.0**1023, 2.0**50)):
        scalar, product = Ref(f"factor{i}"), Ref(f"product{i}")
        nodes.append(Signal(scalar.id, Constant(Scalar(factor))))
        nodes.append(Signal(product.id, ScalarMath(Arithmetic.MULTIPLY, root, scalar)))
        root = product
    wire = replace(
        scene,
        program=replace(
            scene.program, signals=tuple(nodes), outputs=(*scene.program.outputs, root)
        ),
        composition=replace(scene.composition, passes=(replace(outer, opacity_ref=root), inner)),
    )
    targets, _ = plan_draw_set(resources(wire), PROJECT, directory=tmp_path, allow_static_bake=True)
    before, failed, after = targets[0].operations
    assert before.classification == after.classification == "direct"
    assert failed.classification == "unsupported" and "opacity intermediate" in failed.reason


def test_one_less_command_refuses_before_sample_then_cancellation_propagates(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    import beatwright.targets.osu.bake as adapter

    state = resources(lower(make_group()))
    _, report = plan_draw_set(state, PROJECT, directory=tmp_path, allow_static_bake=True)
    maximum = report["estimated_costs"]["commands_upper_bound"]
    assert maximum == 7
    calls = []

    def cancelled(scene_id: str, time: Fraction) -> None:
        calls.append((scene_id, time))
        raise SnapshotCancelled("held capture cancelled")

    def prepare() -> tuple[list[PreparedOsuScene], JsonObject]:
        return prepare_draw_set(
            state, PROJECT, directory=tmp_path, allow_static_bake=True, sample=cancelled
        )

    monkeypatch.setattr(adapter, "MAX_DIRECT_COMMANDS", maximum - 1)
    with pytest.raises(DrawOsuUnsupported, match="commands"):
        prepare()
    assert not calls
    monkeypatch.setattr(adapter, "MAX_DIRECT_COMMANDS", maximum)
    with pytest.raises(SnapshotCancelled, match="held capture cancelled"):
        prepare()
    assert calls == [("review", 5)]
    assert not list(tmp_path.iterdir())


def test_one_millisecond_diagonal_return_reuses_one_registered_png(tmp_path: Path) -> None:
    state = resources(lower(make_group()))
    samples = []
    session = open_native(state.draws["review"])
    try:

        def sample(scene_id: str, time: Fraction) -> JsonObject:
            samples.append((scene_id, time))
            return session.sample(time)

        outputs, report = prepare_draw_set(
            state, PROJECT, directory=tmp_path, allow_static_bake=True, sample=sample
        )
        assert samples == [("review", 5)]
        (output,) = outputs
        (tmp_path / "sb").mkdir()
        (tmp_path / "review.osb").write_text("\n".join(("[Events]", *output.lines)))
        (asset,) = output.assets
        (tmp_path / asset[0]).write_bytes(asset[1])
        sprites, textures = load_delivery(tmp_path)
        assert len(sprites) == len(textures) == 1
        commands = sprites[0]["commands"]
        moves = [c for c in commands if c[0] == "M"]
        assert len(commands) == report["estimated_costs"]["commands_upper_bound"] == 7
        assert [(start, end) for _, start, end, _, _ in moves] == [(5, 5), (19, 19), (20, 20)]
        assert all(values[:2] == values[2:] for _, _, _, values, _ in moves)
        assert moves[2][3] == moves[0][3]
        mx, my = moves[0][3][:2]
        assert (moves[1][3][0] - mx) * 9 / 8 == pytest.approx(-135, abs=1e-11, rel=0)
        assert (moves[1][3][1] - my) * 9 / 8 == pytest.approx(135, abs=1e-11, rel=0)
        for t in (4, 5, 18, 19, 20, 31, 32):
            svg = render_draw_frames_svg(
                127, 128, (session.sample(t),), directory=tmp_path, transparent=True
            )
            fitted = fit_native_svg(svg, canvas_projection(PROJECT), transparent=True)
            with Image.open(io.BytesIO(resvg_py.svg_to_bytes(svg_string=fitted))) as ref:
                assert (
                    ref.convert("RGBA").tobytes()
                    == render_loaded_frame(sprites, textures, t, transparent=True).tobytes()
                )
    finally:
        session.close()


def test_fixed_clip_reveals_previously_hidden_ink(tmp_path: Path) -> None:
    group = make_group(x=33.125, shift=32, bounds=CanvasRect(45, 5, 72, 110))
    state = resources(lower(group))
    session = open_native(state.draws["review"])
    try:

        def bbox(at: int) -> tuple[int, ...] | None:
            svg = render_draw_frames_svg(
                127, 128, (session.sample(at),), directory=tmp_path, transparent=True
            )
            stage = fit_native_svg(svg, canvas_projection(PROJECT), transparent=True)
            with Image.open(io.BytesIO(resvg_py.svg_to_bytes(svg_string=stage))) as image:
                return image.convert("RGBA").getchannel("A").getbbox()

        assert bbox(18) is None
        assert bbox(19) is not None
        assert bbox(20) is None
    finally:
        session.close()


def test_large_cancelling_pivot_differs_from_algebraic_center(tmp_path: Path) -> None:
    # Native map composition adds the nonzero pivot and then subtracts it.
    # That intermediate binary64 rounding survives even at unit scale.
    track = curve((100, 60), (tween(*DURING, (100, 60), (101, 60)),))
    rect = Rect("pivot", DURING, 2, 2, srgb("#ffffff"), Transform(track, pivot=(2**60, 0)))
    state = resources(lower(rect))
    session = open_native(state.draws["review"])
    try:
        for t in (5, 19, 31):
            assert session.sample(t)["drawables"][0]["map"]["tx"] == 0
    finally:
        session.close()
    _, report = plan_draw_set(state, PROJECT, directory=tmp_path, allow_static_bake=True)
    assert not report["ready"] and "pivot" in report["issue"]


def test_capture_render_cancellation_retains_preexisting_files_and_retry_succeeds(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    import beatwright.targets.osu.bake as adapter

    state = resources(lower(make_group()))
    existing = tmp_path / "previous.osb"
    existing.write_bytes(b"[Events]\n// previous delivery\n")
    with monkeypatch.context() as patch:

        def cancel_render(*args: object, **kwargs: object) -> None:
            raise SnapshotCancelled("cancel during reference raster")

        patch.setattr(adapter.resvg_py, "svg_to_bytes", cancel_render)
        with pytest.raises(SnapshotCancelled, match="cancel during reference raster"):
            prepare_draw_set(state, PROJECT, directory=tmp_path, allow_static_bake=True)
    assert list(tmp_path.iterdir()) == [existing]
    assert existing.read_bytes() == b"[Events]\n// previous delivery\n"
    prepared, _ = prepare_draw_set(state, PROJECT, directory=tmp_path, allow_static_bake=True)
    assert len(prepared) == len(prepared[0].assets) == 1
    assert prepared[0].command_count == 7


def test_odd_checker_motion_keeps_registered_texels_between_direct_siblings(tmp_path: Path) -> None:
    import hashlib

    from beatwright.author import Image as ImageLayer
    from beatwright.runtime.scene import ImageAsset

    width, height = 61, 19
    texture = Image.new("RGBA", (width, height))
    texture.putdata([(0, 255 * ((x + y) % 2), 0, 255) for y in range(height) for x in range(width)])
    png = io.BytesIO()
    texture.save(png, format="PNG")
    data = png.getvalue()
    digest = hashlib.sha256(data).hexdigest()
    cache = tmp_path / ".cache" / "assets"
    cache.mkdir(parents=True)
    (cache / f"{digest}.png").write_bytes(data)
    asset = ImageAsset("sha256:" + digest, digest, width, height)
    move = curve((320.5, 184.5), (step(at_ms(19), (329.5, 193.5)),))
    leaf = ImageLayer(
        "checker",
        DURING,
        width,
        height,
        asset.source_ref,
        transform=Transform(move),
        tint=srgb("#5d80a1"),
    )
    scene = Scene(
        "review",
        Canvas(960, 540),
        (direct("before"), leaf, direct("after")),
        compositing_profile=ENCODED_PROFILE,
    ).lower(asset_resolver=lambda ref: asset)
    state = resources(scene)
    project = {"canvas": {"width": 960, "height": 540}}
    plans, report = plan_draw_set(state, project, directory=tmp_path)
    before, checker, after = plans[0].operations
    assert report["ready"]
    assert [op.classification for op in (before, checker, after)] == ["direct"] * 3
    assert checker.source_path == ("checker",)
    assert checker.motion.image_appearance == "opaque_held_pixel_aligned_1to1_v2"
    assert checker.assets == ((f"sb/{digest}.png", data),)
    outputs, _ = prepare_draw_set(
        state, project, directory=tmp_path, sample=lambda *a: pytest.fail("unexpected bake sample")
    )
    (output,) = outputs
    (tmp_path / "sb").mkdir()
    for name, contents in output.assets:
        (tmp_path / name).write_bytes(contents)
    (tmp_path / "review.osb").write_text("\n".join(("[Events]", *output.lines)))
    sprites, textures = load_delivery(tmp_path)
    assert [sprite["path"] for sprite in sprites].count(f"sb/{digest}.png") == 1
    assert textures[f"sb/{digest}.png"].tobytes() == texture.tobytes()

    # This region encloses both checker poses and excludes the two unrelated rectangles.
    region = (289, 174, 361, 204)
    tint = Image.new("RGBA", texture.size)
    tint.putdata([(0, 128 * ((x + y) % 2), 0, 255) for y in range(height) for x in range(width)])
    session = open_native(state.draws["review"]) if os.getenv("BEATWRIGHT_ENGINE_BUNDLE") else None
    try:
        for time in (4, 5, 18, 19, 31, 32):
            expected = Image.new("RGBA", (region[2] - region[0], region[3] - region[1]))
            if 5 <= time < 32:
                shift = 9 if time >= 19 else 0
                expected.paste(tint, (1 + shift, 1 + shift))
            target = render_loaded_frame(sprites, textures, time, transparent=True)
            assert target.crop(region).tobytes() == expected.tobytes()
            if session is not None:
                svg = render_draw_frames_svg(
                    960, 540, (session.sample(time),), directory=tmp_path, transparent=True
                )
                with Image.open(io.BytesIO(resvg_py.svg_to_bytes(svg_string=svg))) as native:
                    assert native.convert("RGBA").crop(region).tobytes() == expected.tobytes()
    finally:
        if session is not None:
            session.close()
