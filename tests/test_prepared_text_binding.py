"""Registered text joins the native raster pipeline through verified coverage."""

from __future__ import annotations

import hashlib
import io
import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Protocol, Self

import pytest
from PIL import Image
from pytest import MonkeyPatch

from beatwright.compiler.config import configure_scenes
from beatwright.compiler.registry import CodeRegistry, PublishedBuild
from beatwright.model import JsonObject
from beatwright.model.temporal import Side
from beatwright.project import init_project
from beatwright.project.assets import import_font, import_image
from beatwright.render.text_density import TextRasterTarget
from beatwright.runtime import raster_binding as binding
from beatwright.runtime.engine import CancellationToken, RasterOwner, native_module
from beatwright.runtime.raster_adapter import EXPERIMENTAL_PROFILE, AdapterRefusal
from beatwright.runtime.scene import NativeDrawSession
from beatwright.runtime.text_binding import BoundCoverage, CapturedText, capture_text

pytestmark = pytest.mark.skipif(
    not os.getenv("BEATWRIGHT_ENGINE_BUNDLE"), reason="requires native bundle"
)
FONT = Path(__file__).parent / "fixtures/fonts/dejavu/DejaVuSans.ttf"
FONT_SHA = "6038a160b491e121c1f12c7bccb4a9c8730296e3adc1086a059404ed84b7451c"
JP_FONT = (
    Path(__file__).resolve().parents[1] / "examples/timed-lyrics/font/NotoSansCJKjp-Regular.otf"
)
JP_SHA = "68a3fc98800b2a27b371f2fb79991daf3633bd89309d4ffaa6946fd587f375b5"
ENTRY = "scenes/main.py"
OPTIONS = {"backing_size": (960, 540), "profile": EXPERIMENTAL_PROFILE}
SOURCE = """from beatwright.author import Canvas, Rect, Scene, Text, Transform, at_ms
from beatwright.model.composition import ENCODED_PROFILE
def build(ctx):
    window = at_ms(0), at_ms(100)
    paint = '#dc2864'
    layers = (
        Rect('base', window, 64, 64, '#25598d',
             transform=Transform(position=(80, 160)), order=0),
        Text('text', (at_ms(10), at_ms(90)), text='fi', font=ctx.font('latin'),
             font_size=256, direction='ltr', language='en', ink=paint,
             transform=Transform(position=(32, 300)), order=1),
        Rect('over', window, 16, 16, '#ff0000',
             transform=Transform(position=(80, 160)), order=2),
    )
    return Scene('text', Canvas(960, 540), layers, compositing_profile=ENCODED_PROFILE)
"""


class _Publish(Protocol):
    def __call__(self: Self, source: str = ...) -> PublishedBuild: ...


@pytest.fixture
def publish(tmp_path: Path, request: pytest.FixtureRequest) -> Iterator[_Publish]:
    init_project(tmp_path, "Prepared text")
    font, digest = getattr(request, "param", (FONT, FONT_SHA))
    assert hashlib.sha256(font.read_bytes()).hexdigest() == digest
    import_font(tmp_path, 0, "latin", font)
    configure_scenes(tmp_path, 1, ("scenes.main",), ("scenes",))
    registry = CodeRegistry(tmp_path, raster_target=lambda _: TextRasterTarget.canvas(960, 540))

    def load(source: str = SOURCE) -> PublishedBuild:
        (tmp_path / ENTRY).write_text(source)
        registry.refresh()
        assert not registry.errors
        return registry.acquire()

    yield load
    if registry.current is not None:
        for session in registry.current._draw_sessions.values():
            session.close()
        registry.current = None


def _command(owner: RasterOwner, op: str, **fields: object) -> JsonObject:
    return json.loads(owner.command(json.dumps({"version": 1, "op": op, **fields}).encode()))


def assert_frame_bytes(actual: bytes, expected: bytearray) -> None:
    # Keep full artifacts out of pytest's assertion failure operands.
    actual_size, expected_size = len(actual), len(expected)
    actual_sha = hashlib.sha256(actual).hexdigest()
    expected_sha = hashlib.sha256(expected).hexdigest()
    assert actual_size == expected_size
    assert actual_sha == expected_sha


def test_registered_text_exact_coverage_order_visibility_and_retirement(publish: _Publish) -> None:
    build = publish()
    capture = capture_text(build, ENTRY, "text")
    original = capture.planes[0]
    source_png = (build.root / ".cache/assets" / (original.encoded_sha256 + ".png")).read_bytes()
    assert original.encoded_bytes == len(source_png)
    with Image.open(io.BytesIO(source_png)) as image:
        pixels = image.tobytes()
        coverage = pixels[3::4]
    assert coverage == original.data and 0 < min(a for a in coverage if a) < 255
    assert all(
        rgba[3] == 0 or rgba[:3] == (255, 255, 255)
        for rgba in zip(*(pixels[index::4] for index in range(4)), strict=True)
    )
    prepared = binding.prepare_build(build, **OPTIONS)
    receipt = binding.preparation_wire(prepared)
    (source,) = receipt["alpha_sources"]
    (relation,) = receipt["alpha_bindings"]
    assert source == {"sha256": original.sha256, "width": 161, "height": 195}
    assert relation["font_sha256"] == FONT_SHA
    assert relation["producer_profile"] == "host-raqm-whole-run-v1"
    assert relation["registration"] == "baseline_union_v1"
    assert relation["source_sha256"] == hashlib.sha256(capture.source_json.encode()).hexdigest()
    assert relation["drawable_sha256"] == hashlib.sha256(capture.drawable_json.encode()).hexdigest()
    assert relation["png_sha256"] == original.encoded_sha256
    assert binding.prepared_coverage(prepared, original.sha256) == original
    for time, side, active in (
        (10, Side.LEFT, False),
        (10, Side.RIGHT, True),
        (90, Side.LEFT, True),
        (90, Side.RIGHT, False),
    ):
        snapshot = binding.sample_prepared(prepared, time, side=side)
        assert binding.snapshot_coverage_sources(snapshot) == ((source,) if active else ())
        layers = json.loads(binding.request_command(snapshot))["layers"]
        assert [layer["type"] for layer in layers] == (
            ["rectangle", "alpha", "rectangle"] if active else ["rectangle", "rectangle"]
        )
    snapshot = binding.sample_prepared(prepared, 10)
    alpha = json.loads(binding.request_command(snapshot))["layers"][1]
    assert alpha["alpha"] == f"alpha8:{original.sha256}"
    assert alpha["translation"] == [32, 105]
    assert alpha["paint"] == [220, 40, 100, 255]
    assert alpha["destination"] == {"x": 32, "y": 105, "width": 161, "height": 195, "stride": 644}

    native = native_module()
    domain = native.ResourceDomain(
        1, 1, 1, 1, 1, sampler_bytes=8 * 1024 * 1024, sampler_work=100_000_000
    )
    with native.RasterOwner(domain) as owner:
        request = binding.bind_snapshot(owner, snapshot)
        retained = domain.sampler_snapshot()
        assert retained["bytes"] >= len(coverage)
        session = _command(owner, "session", request=request.handle)["handle"]
        frame = _command(owner, "render", session=session)["handle"]
        actual = owner.read(frame)
        expected = bytearray(960 * 540 * 4)
        base = (37, 89, 141)
        paint = (220, 40, 100)
        for y in range(105, 300):
            for x in range(32, 193):
                index = (y * 960 + x) * 4
                a = coverage[(y - 105) * 161 + x - 32]
                if 72 <= x < 88 and 152 <= y < 168:
                    color = (255, 0, 0, 255)
                elif 48 <= x < 112 and 128 <= y < 192:
                    color = (
                        *(
                            (ink * a + background * (255 - a) + 127) // 255
                            for ink, background in zip(paint, base, strict=True)
                        ),
                        255,
                    )
                elif a:
                    color = (*paint, a)
                else:
                    continue
                expected[index : index + 4] = bytes(color)
        assert_frame_bytes(actual, expected)
        for kind, handle in (("frame", frame), ("session", session), ("request", request.handle)):
            _command(owner, "release", kind=kind, handle=handle)
        assert domain.sampler_snapshot() == {"bytes": 0, "work": 0}


def test_baseline_union_and_contain_fit_determine_coverage_extent(publish: _Publish) -> None:
    build = publish(
        SOURCE.replace("font_size=256", "font_size=512").replace("(32, 300)", "(32, 400)")
    )
    capture = capture_text(build, ENTRY, "text")
    source = json.loads(capture.source_json)
    assert source["reference_bounds"]["width"] == 161
    assert source["capture_bounds"]["width"] == 161.5
    prepared = binding.prepare_build(build, **(OPTIONS | {"backing_size": (962, 540)}))
    snapshot = binding.sample_prepared(prepared, 20)
    alpha = json.loads(binding.request_command(snapshot))["layers"][1]
    assert alpha["translation"] == [33, 10]
    assert alpha["destination"] == {"x": 33, "y": 10, "width": 323, "height": 390, "stride": 1292}


@pytest.mark.parametrize("publish", [(JP_FONT, JP_SHA)], indirect=True)
def test_pinned_japanese_coverage_is_clipped_once_by_enclosing_group(
    publish: tuple[Path, str],
) -> None:
    build = publish("""from beatwright.author import (
    Canvas, CanvasRect, Group, Isolation, Scene, Text, Transform, at_ms
)
from beatwright.model.composition import ENCODED_PROFILE
def build(ctx):
    window = at_ms(0), at_ms(100)
    run = Text('text', window, text='夜空', font=ctx.font('latin'), font_size=256,
               direction='ltr', language='ja', ink='#ffffff',
               transform=Transform(position=(32, 300)))
    group = Group('clip', window, (run,),
                  isolation=Isolation(CanvasRect(80, 80, 240, 240), 1))
    return Scene('text', Canvas(960, 540), (group,), compositing_profile=ENCODED_PROFILE)
""")
    prepared = binding.prepare_build(build, **OPTIONS)
    receipt = binding.preparation_wire(prepared)
    (source,) = receipt["alpha_bindings"]
    assert source["font_sha256"] == JP_SHA
    plane = binding.prepared_coverage(prepared, source["sha256"])
    snapshot = binding.sample_prepared(prepared, 50)
    (group,) = json.loads(binding.request_command(snapshot))["layers"]
    assert group["type"] == "group"
    (alpha,) = group["children"]
    assert alpha["type"] == "alpha" and alpha["paint"] == [255] * 4
    x0, y0 = alpha["translation"]
    expected = bytearray(960 * 540 * 4)
    visible = outside = 0
    for index, a in enumerate(plane.data):
        if a:
            y, x = divmod(index, plane.width)
            x += x0
            y += y0
            if 80 <= x < 320 and 80 <= y < 320:
                offset = (y * 960 + x) * 4
                expected[offset : offset + 4] = bytes((255, 255, 255, a))
                visible += 1
            else:
                outside += 1
    assert visible and outside
    native = native_module()
    domain = native.ResourceDomain(
        1, 1, 1, 1, 1, sampler_bytes=8 * 1024 * 1024, sampler_work=100_000_000
    )
    with native.RasterOwner(domain) as owner:
        request = binding.bind_snapshot(owner, snapshot)
        session = _command(owner, "session", request=request.handle)["handle"]
        frame = _command(owner, "render", session=session)["handle"]
        assert_frame_bytes(owner.read(frame), expected)
    assert domain.sampler_snapshot() == {"bytes": 0, "work": 0}


@pytest.mark.parametrize(
    ("change", "options", "expected"),
    [
        (("(32, 300)", "(32.5, 300)"), {}, "device origin must be integral"),
        (("font_size=256", "font_size=128"), {}, "extent differs from coverage density"),
        (
            ("font_size=256", "font_size=128"),
            {"backing_size": (1920, 1080)},
            "rectangle destination is empty or exceeds producer limit",
        ),
        (("font=ctx.font('latin')", "font=None"), {}, "pinned project font"),
    ],
)
def test_registered_text_refuses_inactive_source_before_sampling(
    publish: _Publish,
    monkeypatch: MonkeyPatch,
    change: tuple[str, ...],
    options: dict[str, object],
    expected: str,
) -> None:
    build = publish(SOURCE.replace(*change))
    monkeypatch.setattr(NativeDrawSession, "sample", lambda *_: pytest.fail("sampled during prep"))
    with pytest.raises(AdapterRefusal, match=expected):
        binding.prepare_build(build, **(OPTIONS | options))


def test_unchanged_image_bytes_are_insufficient_and_verify_each_capture(
    publish: _Publish, monkeypatch: MonkeyPatch
) -> None:
    build = publish()
    plane = capture_text(build, ENTRY, "text").planes[0]
    unsigned = PublishedBuild(build.inputs, build.scenes(), "")
    try:
        assert unsigned.scenes() == build.scenes()
        monkeypatch.setattr(
            NativeDrawSession, "sample", lambda *_: pytest.fail("sampled unsigned source")
        )
        with pytest.raises(AdapterRefusal, match="relationship was not verified"):
            binding.prepare_build(unsigned, **OPTIONS)
    finally:
        for session in unsigned._draw_sessions.values():
            session.close()

    prepared = binding.prepare_build(build, **OPTIONS)
    mask = build.root / ".cache/assets" / (plane.encoded_sha256 + ".png")
    original = mask.read_bytes()
    try:
        mask.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
        with pytest.raises(AdapterRefusal, match="capture could not be verified"):
            binding.prepared_coverage(prepared, plane.sha256)
    finally:
        mask.write_bytes(original)


def test_ordinary_image_with_identical_png_still_requires_image_admission(
    publish: _Publish, tmp_path: Path
) -> None:
    text_build = publish()
    plane = capture_text(text_build, ENTRY, "text").planes[0]
    png = text_build.root / ".cache/assets" / (plane.encoded_sha256 + ".png")
    import_image(tmp_path, 2, "copied", png)
    image_build = publish("""from beatwright.author import Canvas, Image, Scene, Transform, at_ms
from beatwright.model.composition import ENCODED_PROFILE
def build(ctx):
    image = Image('copied', (at_ms(10), at_ms(90)), 161, 195, ctx.asset('copied'),
                  transform=Transform(position=(112.5, 202.5)))
    return Scene('text', Canvas(960, 540), (image,), compositing_profile=ENCODED_PROFILE)
""")
    assert image_build.scenes()[ENTRY]["drawables"][0]["asset"]["capture_sha256"] == (
        plane.encoded_sha256
    )
    with pytest.raises(AdapterRefusal, match="relationship was not verified"):
        binding.prepare_build(image_build, **OPTIONS)


def test_capture_inventory_precedes_decode_and_rejects_colored_coverage(
    publish: _Publish, monkeypatch: MonkeyPatch
) -> None:
    from beatwright.render import images as draw_assets

    build = publish()
    original = draw_assets.read_image
    with monkeypatch.context() as patch:
        patch.setattr(binding, "_MAX_ALPHA_COVERAGE_BYTES", 1)
        patch.setattr(
            draw_assets, "read_image", lambda *_: pytest.fail("decoded before byte bound")
        )
        with pytest.raises(AdapterRefusal, match="coverage byte limit"):
            binding.prepare_build(build, **OPTIONS)

    with monkeypatch.context() as patch:
        patch.setattr(binding, "_MAX_ALPHA_PNG_BYTES", 1)
        with pytest.raises(AdapterRefusal, match="encoded byte limit"):
            binding.prepare_build(build, **OPTIONS)

    def colored_capture(*args: object, **kwargs: object) -> bytes:
        data = original(*args, **kwargs)
        with Image.open(io.BytesIO(data)) as image:
            image.putpixel((0, 0), (16, 0, 255, 255))
            result = io.BytesIO()
            image.save(result, format="PNG")
            return result.getvalue()

    # Leave provenance and dimensions intact to isolate the RGB rejection.
    monkeypatch.setattr(draw_assets, "read_image", colored_capture)
    with pytest.raises(AdapterRefusal, match="non-white visible source pixels"):
        binding.prepare_build(build, **OPTIONS)


def test_second_native_alpha_ingress_cancellation_retires_first_source(
    publish: _Publish, monkeypatch: MonkeyPatch
) -> None:
    second = """
        Text('second', (at_ms(10), at_ms(90)), text='ff', font=ctx.font('latin'),
             font_size=256, direction='ltr', language='en', ink=paint,
             transform=Transform(position=(300, 300)), order=3),
"""
    build = publish(SOURCE.replace("    )\n    return Scene", second + "    )\n    return Scene"))
    prepared = binding.prepare_build(build, **OPTIONS)
    snapshot = binding.sample_prepared(prepared, 20)
    sources = binding.snapshot_coverage_sources(snapshot)
    assert len(sources) == 2 and sources[0]["sha256"] != sources[1]["sha256"]
    native = native_module()
    token = native.CancellationToken()
    domain = native.ResourceDomain(
        1, 1, 1, 1, 1, sampler_bytes=8 * 1024 * 1024, sampler_work=100_000_000
    )
    original = binding.bind_coverage
    published = []

    def cancel_second(
        owner: RasterOwner, capture: CapturedText, plane: int, *, token: CancellationToken
    ) -> BoundCoverage:
        if published:
            assert domain.sampler_snapshot()["bytes"] == sources[0]["width"] * sources[0]["height"]
            token.cancel()
        bound = original(owner, capture, plane, token=token)
        published.append(bound.handle)
        return bound

    with native.RasterOwner(domain) as owner:
        with monkeypatch.context() as patch:
            patch.setattr(binding, "bind_coverage", cancel_second)
            with pytest.raises(native.CancelledError):
                binding.bind_snapshot(owner, snapshot, token=token)
        assert len(published) == 1
        assert domain.sampler_snapshot() == {"bytes": 0, "work": 0}
        request = binding.bind_snapshot(owner, snapshot)
        _command(owner, "release", kind="request", handle=request.handle)
        assert domain.sampler_snapshot() == {"bytes": 0, "work": 0}
