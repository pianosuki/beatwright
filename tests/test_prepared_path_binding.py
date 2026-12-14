"""Canonical resvg path coverage crosses the same ordered boundary as text."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from pathlib import Path as FilePath
from typing import Protocol, Self

import pytest
from pytest import MonkeyPatch

import test_prepared_text_binding as text_support
from beatwright.compiler.config import configure_scenes
from beatwright.compiler.registry import CodeRegistry, PublishedBuild
from beatwright.model.temporal import Side
from beatwright.project import init_project
from beatwright.project.assets import import_font, import_image
from beatwright.runtime import raster_binding as binding
from beatwright.runtime.engine import CancellationToken, RasterOwner, native_module
from beatwright.runtime.path_binding import CapturedPath, capture_path
from beatwright.runtime.raster_adapter import EXPERIMENTAL_PROFILE, AdapterRefusal
from beatwright.runtime.text_binding import BoundCoverage, CapturedText, capture_text

pytestmark = text_support.pytestmark

ENTRY = "scenes/main.py"
OPTIONS = {"backing_size": (240, 160), "profile": EXPERIMENTAL_PROFILE}
# One tenth of the stroke-only ribbon from examples/scenes/curves.py.
SOURCE = """from beatwright.author import Canvas, Path, Rect, Scene, Text, Transform, at_ms, srgb
from beatwright.model.composition import ENCODED_PROFILE
def build(ctx):
    window = at_ms(0), at_ms(100)
    layers = (
        Rect('base', window, 16, 16, '#25598d', transform=Transform(position=(40, 35))),
        Path('ribbon', (at_ms(10), at_ms(90)), 30, 20,
             [('M', (-14, 0)), ('Q', (-6, -8, 0, 0)), ('C', (4, 8, 10, -5, 14, 0))],
             srgb('#dc2864'), stroke_width=0.9, transform=Transform(position=(40, 35)), order=1),
        Rect('over', window, 4, 4, '#ff0000', transform=Transform(position=(40, 35)), order=2),
    )
    return Scene('prepared_path', Canvas(120, 80), layers, compositing_profile=ENCODED_PROFILE)
"""
MIXED = SOURCE.replace("Canvas(120, 80)", "Canvas(240, 160)").replace(
    "    )\n    return Scene",
    """        Text('text', (at_ms(20), at_ms(80)), text='fi', font=ctx.font('latin'),
             font_size=128, direction='ltr', language='en', ink='#ffffff',
             transform=Transform(position=(100, 135)), order=3),
    )
    return Scene""",
)


def set_canvas(directory: FilePath, width: int, height: int) -> None:
    path = directory / "project.json"
    project = json.loads(path.read_text())
    project["canvas"] = {"width": width, "height": height}
    path.write_text(json.dumps(project))


class _Publish(Protocol):
    def __call__(self: Self, source: str, *, canvas: tuple[int, int] = ...) -> PublishedBuild: ...


@pytest.fixture
def publish(tmp_path: FilePath) -> Iterator[_Publish]:
    init_project(tmp_path, "Prepared path")
    assert hashlib.sha256(text_support.FONT.read_bytes()).hexdigest() == text_support.FONT_SHA
    import_font(tmp_path, 0, "latin", text_support.FONT)
    configure_scenes(tmp_path, 1, ("scenes.main",), ("scenes",))
    registry = CodeRegistry(tmp_path)

    def load(source: str, *, canvas: tuple[int, int] = (120, 80)) -> PublishedBuild:
        set_canvas(tmp_path, *canvas)
        (tmp_path / ENTRY).write_text(source)
        registry.refresh()
        assert not registry.errors, registry.errors
        return registry.acquire()

    yield load
    if registry.current is not None:
        for session in registry.current._draw_sessions.values():
            session.close()
        registry.current = None


def test_path_registration_order_visibility_and_retirement(publish: _Publish) -> None:
    build = publish(SOURCE)
    capture = capture_path(build, ENTRY, "ribbon")
    (plane,) = capture.planes
    prepared = binding.prepare_build(build, **OPTIONS)
    receipt = binding.preparation_wire(prepared)
    (relation,) = receipt["alpha_bindings"]
    (source,) = receipt["alpha_sources"]
    assert source == {"sha256": plane.sha256, "width": 60, "height": 40}
    assert relation["producer_profile"] == "host-resvg-path-v1"
    assert relation["registration"] == "centered_viewport_v1"
    assert relation["source_sha256"] == hashlib.sha256(capture.source_json.encode()).hexdigest()
    assert relation["drawable_sha256"] == hashlib.sha256(capture.drawable_json.encode()).hexdigest()
    assert relation["png_sha256"] == plane.encoded_sha256
    assert "font_sha256" not in relation
    assert any(0 < a < 255 for a in plane.data)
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
    assert alpha["translation"] == [50, 50]
    assert alpha["paint"] == [220, 40, 100, 255]
    assert alpha["alpha"] == f"alpha8:{plane.sha256}"

    expected = bytearray(240 * 160 * 4)
    for y in range(50, 90):
        for x in range(50, 110):
            a = plane.data[(y - 50) * 60 + x - 50]
            if 76 <= x < 84 and 66 <= y < 74:
                color = (255, 0, 0, 255)
            elif 64 <= x < 96 and 54 <= y < 86:
                color = (
                    *(
                        (ink * a + background * (255 - a) + 127) // 255
                        for ink, background in zip((220, 40, 100), (37, 89, 141), strict=True)
                    ),
                    255,
                )
            elif a:
                color = (220, 40, 100, a)
            else:
                continue
            offset = (y * 240 + x) * 4
            expected[offset : offset + 4] = bytes(color)
    native = native_module()
    domain = native.ResourceDomain(
        1, 1, 1, 1, 1, sampler_bytes=8 * 1024 * 1024, sampler_work=100_000_000
    )
    with native.RasterOwner(domain) as owner:
        request = binding.bind_snapshot(owner, snapshot)
        session = text_support._command(owner, "session", request=request.handle)["handle"]
        frame = text_support._command(owner, "render", session=session)["handle"]
        text_support.assert_frame_bytes(owner.read(frame), expected)
    assert domain.sampler_snapshot() == {"bytes": 0, "work": 0}


@pytest.mark.parametrize(
    ("source", "size", "reason"),
    [
        (SOURCE, (120, 80), "extent differs from coverage density"),
        (
            SOURCE.replace(
                "0.9, transform=Transform(position=(40, 35))",
                "0.9, transform=Transform(position=(40.25, 35))",
            ),
            (240, 160),
            "device origin must be integral",
        ),
    ],
)
def test_path_refuses_unregistered_inactive_row(
    publish: _Publish, monkeypatch: MonkeyPatch, source: str, size: tuple[int, ...], reason: str
) -> None:
    from beatwright.runtime.scene import NativeDrawSession

    build = publish(source)
    monkeypatch.setattr(NativeDrawSession, "sample", lambda *_: pytest.fail("sampled during prep"))
    with pytest.raises(AdapterRefusal, match=reason):
        binding.prepare_build(build, **(OPTIONS | {"backing_size": size}))


def test_path_requires_verified_relationship_and_unchanged_capture(
    publish: _Publish, tmp_path: FilePath
) -> None:
    build = publish(SOURCE)
    unsigned = PublishedBuild(build.inputs, build.scenes(), "")
    try:
        with pytest.raises(AdapterRefusal, match="relationship was not verified"):
            binding.prepare_build(unsigned, **OPTIONS)
    finally:
        for session in unsigned._draw_sessions.values():
            session.close()

    prepared = binding.prepare_build(build, **OPTIONS)
    plane = capture_path(build, ENTRY, "ribbon").planes[0]
    png = build.root / ".cache/assets" / (plane.encoded_sha256 + ".png")
    original = png.read_bytes()
    try:
        png.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
        with pytest.raises(AdapterRefusal, match="capture could not be verified"):
            binding.prepared_coverage(prepared, plane.sha256)
    finally:
        png.write_bytes(original)
    import_image(tmp_path, 2, "copied", png)
    image_build = publish("""from beatwright.author import Canvas, Image, Scene, Transform, at_ms
from beatwright.model.composition import ENCODED_PROFILE
def build(ctx):
    copied = Image('ribbon', (at_ms(10), at_ms(90)), 30, 20, ctx.asset('copied'),
                   transform=Transform(position=(40, 35)))
    return Scene('prepared_path', Canvas(120, 80), (copied,), compositing_profile=ENCODED_PROFILE)
""")
    assert image_build.scenes()[ENTRY]["drawables"][0]["asset"]["capture_sha256"] == (
        plane.encoded_sha256
    )
    with pytest.raises(AdapterRefusal, match="relationship was not verified"):
        binding.prepare_build(image_build, **OPTIONS)


def test_inactive_text_and_path_share_inventory_and_retire_on_second_ingress(
    publish: _Publish, monkeypatch: MonkeyPatch
) -> None:
    build = publish(MIXED, canvas=(240, 160))
    target = OPTIONS | {"backing_size": (480, 320)}
    path = capture_path(build, ENTRY, "ribbon").planes[0]
    text = capture_text(build, ENTRY, "text").planes[0]
    for limit, value, reason in (
        ("_MAX_ALPHA_CAPTURES", 1, "capture count limit"),
        ("_MAX_ALPHA_COVERAGE_BYTES", max(len(path.data), len(text.data)), "coverage byte limit"),
        ("_MAX_ALPHA_PNG_BYTES", max(path.encoded_bytes, text.encoded_bytes), "encoded byte limit"),
    ):
        with monkeypatch.context() as patch:
            patch.setattr(binding, limit, value)
            patch.setattr(
                binding, "_capture_alpha", lambda *_, **__: pytest.fail("capture before limit")
            )
            with pytest.raises(AdapterRefusal, match=reason):
                binding.prepare_build(build, **target)

    prepared = binding.prepare_build(build, **target)
    wire = binding.preparation_wire(prepared)
    assert {row["producer_profile"] for row in wire["alpha_bindings"]} == {
        "host-raqm-whole-run-v1",
        "host-resvg-path-v1",
    }
    assert not binding.snapshot_coverage_sources(binding.sample_prepared(prepared, 0))
    snapshot = binding.sample_prepared(prepared, 20)
    sources = binding.snapshot_coverage_sources(snapshot)
    assert [source["sha256"] for source in sources] == [path.sha256, text.sha256]
    native = native_module()
    token = native.CancellationToken()
    domain = native.ResourceDomain(
        1, 1, 1, 1, 1, sampler_bytes=8 * 1024 * 1024, sampler_work=100_000_000
    )
    original = binding.bind_coverage
    published = []

    def cancel_second(
        owner: RasterOwner,
        capture: CapturedPath | CapturedText,
        plane: int,
        *,
        token: CancellationToken,
    ) -> BoundCoverage:
        if published:
            assert domain.sampler_snapshot()["bytes"] == len(path.data)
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
        text_support._command(owner, "release", kind="request", handle=request.handle)
        assert domain.sampler_snapshot() == {"bytes": 0, "work": 0}
