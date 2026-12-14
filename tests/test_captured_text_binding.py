"""Check text coverage from the compiler and the rules specific to that producer."""

from __future__ import annotations

import hashlib
import io
import json
import sys
import threading
from collections.abc import Iterator
from dataclasses import FrozenInstanceError, replace
from pathlib import Path
from types import FrameType
from typing import Self

import pytest
from PIL import Image
from pytest import MonkeyPatch

from beatwright.compiler.config import configure_scenes
from beatwright.compiler.registry import CodeRegistry, PublishedBuild
from beatwright.model import JsonObject
from beatwright.project import init_project
from beatwright.project.assets import import_font
from beatwright.render.text_density import TextRasterTarget
from beatwright.runtime.raster_adapter import AdapterRefusal
from beatwright.runtime.text_binding import bind_coverage, capture_text

FONT = Path(__file__).parent / "fixtures/fonts/dejavu/DejaVuSans.ttf"
SOURCE = """from beatwright.author import Canvas, ReferenceText, Scene, Text, at_ms
from beatwright.model.composition import ENCODED_PROFILE
def build(ctx):
    window = at_ms(0), at_ms(100)
    return Scene("text", Canvas(960, 540), (
        Text("raqm", window, text="office á", font=ctx.font("latin"),
             direction="ltr", language="en", font_size=16),
        Text("reference", window, text="office á", font=ctx.font("latin"),
             direction="ltr", language="en", font_size=16, reference=ReferenceText()),
    ), compositing_profile=ENCODED_PROFILE)
"""


def test_text_capture_requires_publication() -> None:
    with pytest.raises(TypeError, match="PublishedBuild"):
        capture_text({}, "scene", "text")


@pytest.fixture
def held(tmp_path: Path) -> Iterator[tuple[CodeRegistry, PublishedBuild]]:
    init_project(tmp_path, "Text coverage")
    import_font(tmp_path, 0, "latin", FONT)
    (tmp_path / "scenes/main.py").write_text(SOURCE)
    configure_scenes(tmp_path, 1, ("scenes.main",), ("scenes",))
    registry = CodeRegistry(tmp_path, raster_target=lambda _: TextRasterTarget.canvas(960, 540))
    registry.refresh()
    assert not registry.errors
    build = registry.acquire()
    try:
        yield registry, build
    finally:
        for session in build._draw_sessions.values():
            session.close()
        registry.current = None


def test_compiler_relationship_and_exact_coverage(
    held: tuple[CodeRegistry, PublishedBuild],
) -> None:
    _, build = held
    entry = "scenes/main.py"
    for name, profile in (
        ("raqm", "host-raqm-whole-run-v1"),
        ("reference", "host-reference-glyph-paint-v1"),
    ):
        before = {p: p.read_bytes() for p in (build.root / ".cache/assets").glob("*.png")}
        capture = capture_text(build, entry, name)
        assert capture == capture_text(build, entry, name)
        assert capture.profile == profile
        source = json.loads(capture.source_json)
        if name == "raqm":
            assert source["wording"] == "office á"
            assert source["request"]["language"] == "en"
            assets = [source["asset"]]
            assert "glyphs" not in source
        else:
            assert source["geometry"]["text"] == "office á"
            assert source["geometry"]["glyphs"]
            assert source["run"]["contributions"]
            assets = source["run"]["masks"]
        assert len(capture.planes) == len(assets)
        for plane, asset in zip(capture.planes, assets, strict=True):
            encoded = before[build.root / ".cache/assets" / (asset["capture_sha256"] + ".png")]
            with Image.open(io.BytesIO(encoded)) as image:
                expected = image.getchannel("A").tobytes()
            assert plane.data == expected
            assert plane.sha256 == hashlib.sha256(expected).hexdigest()
            assert plane.encoded_sha256 == hashlib.sha256(encoded).hexdigest()
        assert {p: p.read_bytes() for p in before} == before
        with pytest.raises(FrozenInstanceError):
            capture.profile = "other"
        with pytest.raises(TypeError):
            vars(capture)

    # A valid publication confirms the structure. Reproduction requires its own check.
    unverified = PublishedBuild(build.inputs, build.scenes(), "")
    try:
        for name in ("raqm", "reference"):
            with pytest.raises(AdapterRefusal, match="not verified"):
                capture_text(unverified, entry, name)
    finally:
        for session in unverified._draw_sessions.values():
            session.close()
    saved = build._verified_text_relations
    try:
        build._verified_text_relations = tuple(
            (*record[:6], ("0" if record[6][0] != "0" else "1") + record[6][1:], record[7])
            for record in saved
        )
        with pytest.raises(AdapterRefusal, match="not verified"):
            capture_text(build, entry, "reference")
    finally:
        build._verified_text_relations = saved

    # Recheck actual held font bytes even after the producer warmed its cache.
    source = json.loads(capture_text(build, entry, "raqm").source_json)
    from beatwright.project.assets import font_path

    path = font_path(build.root, source["font_sha256"])
    original_font = path.read_bytes()
    try:
        path.write_bytes(original_font[:-1] + bytes([original_font[-1] ^ 1]))
        with pytest.raises((ValueError, FileNotFoundError)):
            capture_text(build, entry, "raqm")
    finally:
        path.write_bytes(original_font)
    captured = capture_text(build, entry, "raqm")
    path = build.root / ".cache/assets" / (captured.planes[0].encoded_sha256 + ".png")
    original_mask = path.read_bytes()
    try:
        path.write_bytes(original_mask[:-1] + bytes([original_mask[-1] ^ 1]))
        with pytest.raises((ValueError, FileNotFoundError)):
            capture_text(build, entry, "raqm")
    finally:
        path.write_bytes(original_mask)


def test_alpha_binding_rollback_and_identity(
    held: tuple[CodeRegistry, PublishedBuild], monkeypatch: MonkeyPatch
) -> None:
    from beatwright.runtime import text_binding as binding
    from beatwright.runtime.engine import native_module

    _, build = held
    capture = capture_text(build, "scenes/main.py", "raqm")
    native = native_module()
    domain = native.ResourceDomain(
        1, 1, 1, 1, 1, sampler_bytes=16 * 1024 * 1024, sampler_work=64 * 1024 * 1024
    )
    with native.RasterOwner(domain) as owner:
        bound = bind_coverage(owner, capture, 0)
        assert bound.capture is capture and bound.plane == 0
        expected_bytes = len(capture.planes[0].data)
        assert domain.sampler_snapshot() == {"bytes": expected_bytes, "work": 0}
        with pytest.raises(AdapterRefusal, match="bytes disagree"):
            plane = replace(capture.planes[0], data=capture.planes[0].data + b"x")
            bind_coverage(owner, replace(capture, planes=(plane,)), 0)
        with pytest.raises(AdapterRefusal, match="engine identity"):
            bind_coverage(owner, replace(capture, engine_json=b"{}"), 0)
        original = binding.json.loads
        for phase in ("parse", "record"):
            for failure in (MemoryError("alpha reply"), KeyboardInterrupt("alpha reply")):
                with monkeypatch.context() as patch:
                    if phase == "parse":

                        def parse(
                            data: bytes,
                            *args: object,
                            _failure: BaseException = failure,
                            **kwargs: object,
                        ) -> JsonObject:
                            if type(data) is bytes and b"raw-alpha8-v1" in data:
                                raise _failure
                            return original(data, *args, **kwargs)

                        patch.setattr(binding.json, "loads", parse)
                    else:

                        def record(
                            *args: object, _failure: BaseException = failure, **kwargs: object
                        ) -> None:
                            raise _failure

                        patch.setattr(binding, "BoundCoverage", record)
                    with pytest.raises(type(failure)) as caught:
                        bind_coverage(owner, capture, 0)
                    assert caught.value is failure
                assert domain.sampler_snapshot() == {"bytes": expected_bytes, "work": 0}
        token = native.CancellationToken()
        token.cancel()
        with pytest.raises(native.CancelledError):
            capture_text(build, "scenes/main.py", "raqm", token=token)
        with pytest.raises(native.CancelledError):
            bind_coverage(owner, capture, 0, token=token)
        assert domain.sampler_snapshot() == {"bytes": expected_bytes, "work": 0}
        owner.command(
            json.dumps(
                {"version": 1, "op": "release", "kind": "alpha", "handle": bound.handle}
            ).encode()
        )
        assert domain.sampler_snapshot() == {"bytes": 0, "work": 0}
    assert domain.sampler_snapshot() == {"bytes": 0, "work": 0}


def test_status_cannot_mutate_published_engine_identity(
    held: tuple[CodeRegistry, PublishedBuild],
) -> None:
    registry, build = held
    before = capture_text(build, "scenes/main.py", "raqm")
    identity = build.engine
    status = registry.state()
    status["shared_engine"]["consumer_sha256"].clear()
    assert build.engine == identity
    status["shared_engine"].clear()
    status["shared_engine"]["nested"] = {"changed": [True]}
    view = build.engine
    view.clear()
    assert build.engine == identity
    assert registry.state()["shared_engine"] == identity
    assert capture_text(build, "scenes/main.py", "raqm") == before


def test_immutable_capture_does_not_queue_behind_sampling(
    held: tuple[CodeRegistry, PublishedBuild],
) -> None:
    from beatwright.runtime.engine import native_module

    _, build = held
    expected = capture_text(build, "scenes/main.py", "raqm")
    results = []
    with build._draw_lock:
        worker = threading.Thread(
            target=lambda: results.append(capture_text(build, "scenes/main.py", "raqm"))
        )
        worker.start()
        worker.join(2)
        completed_while_sampling_locked = not worker.is_alive()
    worker.join(2)
    assert completed_while_sampling_locked and results == [expected]

    native = native_module()
    token = native.CancellationToken()
    started, proceed, cancelled = threading.Event(), threading.Event(), threading.Event()

    class ObservedToken:
        def is_cancelled(self: Self) -> bool:
            started.set()
            assert proceed.wait(2)
            return token.is_cancelled()

    def capture() -> None:
        try:
            capture_text(build, "scenes/main.py", "raqm", token=ObservedToken())
        except native.CancelledError:
            cancelled.set()

    with build._draw_lock:
        worker = threading.Thread(target=capture)
        worker.start()
        assert started.wait(2)
        token.cancel()
        proceed.set()
        completed_while_sampling_locked = cancelled.wait(2)
    worker.join(2)
    assert completed_while_sampling_locked and not worker.is_alive()


def test_native_return_interrupt_and_scoped_handle_retention(
    held: tuple[CodeRegistry, PublishedBuild],
) -> None:
    from beatwright.runtime.engine import native_module

    _, build = held
    capture = capture_text(build, "scenes/main.py", "raqm")
    native = native_module()
    domain = native.ResourceDomain(
        1, 1, 1, 1, 1, sampler_bytes=16 * 1024 * 1024, sampler_work=64 * 1024 * 1024
    )
    size = len(capture.planes[0].data)
    observed = []

    def interrupt(frame: FrameType, event: str, method: object) -> None:
        if event == "c_return" and getattr(method, "__name__", None) == "ingest_alpha":
            sys.setprofile(None)
            observed.append(type(method.__self__).__name__)
            raise KeyboardInterrupt("native publication return")

    with native.RasterOwner(domain) as owner:
        prior = bind_coverage(owner, capture, 0)
        try:
            sys.setprofile(interrupt)
            with pytest.raises(KeyboardInterrupt, match="native publication return"):
                bind_coverage(owner, capture, 0)
        finally:
            sys.setprofile(None)
        assert observed == ["_RasterPublication"]
        assert domain.sampler_snapshot() == {"bytes": size, "work": 0}
        retry = bind_coverage(owner, capture, 0)
        plane = capture.planes[0]
        geometry = {
            "x": 0,
            "y": 0,
            "width": plane.width,
            "height": plane.height,
            "stride": plane.width * 4,
        }
        command = {
            "version": 1,
            "op": "request",
            "profile": "straight-encoded-v1",
            "geometry": geometry,
            "layers": [
                {
                    "type": "alpha",
                    "opacity": 255,
                    "clip": None,
                    "alpha": retry.handle,
                    "paint": [255, 255, 255, 255],
                    "translation": [0, 0],
                    "destination": geometry,
                }
            ],
        }
        request = json.loads(owner.command(json.dumps(command).encode()))["handle"]
        del retry
        # The request still owns its source clone after the handle is retired.
        assert domain.sampler_snapshot() == {"bytes": 2 * size, "work": 0}
        owner.command(
            json.dumps(
                {"version": 1, "op": "release", "kind": "request", "handle": request}
            ).encode()
        )
        assert domain.sampler_snapshot() == {"bytes": size, "work": 0}
        owner.command(
            json.dumps(
                {"version": 1, "op": "release", "kind": "alpha", "handle": prior.handle}
            ).encode()
        )
    assert domain.sampler_snapshot() == {"bytes": 0, "work": 0}
