"""Private PNG capture binds published bytes to a codec-owned source."""

from __future__ import annotations

import hashlib
import io
import json
from dataclasses import FrozenInstanceError, replace
from pathlib import Path
from typing import Self

import pytest
from PIL import Image
from pytest import MonkeyPatch

from beatwright.compiler.config import configure_scenes
from beatwright.compiler.registry import CodeRegistry
from beatwright.model import JsonObject
from beatwright.project import init_project
from beatwright.project.assets import import_image
from beatwright.render.text_density import TextRasterTarget
from beatwright.runtime.engine import CancellationToken, RasterPublication
from beatwright.runtime.image_binding import bind_png, capture_png
from beatwright.runtime.raster_adapter import AdapterRefusal

SOURCE = """from beatwright.author import Canvas, Image, Scene, at_ms
from beatwright.model.composition import ENCODED_PROFILE
def build(ctx):
    return Scene("images", Canvas(64, 64), (
        Image("picture", (at_ms(0), at_ms(100)), 2, 1, ctx.asset("picture")),
    ), compositing_profile=ENCODED_PROFILE)
"""


def test_capture_requires_published_build() -> None:
    with pytest.raises(TypeError, match="PublishedBuild"):
        capture_png({}, "scene", "picture")


def test_published_png_and_codec_identity(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    from beatwright.runtime.engine import native_module

    init_project(tmp_path, "PNG capture")
    project_path = tmp_path / "project.json"
    project = json.loads(project_path.read_text())
    project["canvas"] = {"width": 64, "height": 64}
    project_path.write_text(json.dumps(project))
    path = tmp_path / "picture.png"
    image = Image.new("RGBA", (2, 1))
    image.putdata([(255, 0, 0, 255), (0, 20, 200, 255)])
    image.save(path)
    import_image(tmp_path, 0, "picture", path)
    (tmp_path / "scenes/main.py").write_text(SOURCE)
    configure_scenes(tmp_path, 1, ("scenes.main",), ("scenes",))
    registry = CodeRegistry(tmp_path, raster_target=lambda _: TextRasterTarget.canvas(64, 64))
    registry.refresh()
    assert not registry.errors
    build = registry.acquire()
    try:
        captured = capture_png(build, "scenes/main.py", "picture")
        assert captured == capture_png(build, "scenes/main.py", "picture")
        assert hashlib.sha256(captured.data).hexdigest() == captured.encoded_sha256
        assert (captured.width, captured.height) == (2, 1)
        assert captured.source_ref == "sha256:" + captured.source_sha256
        with Image.open(io.BytesIO(captured.data)) as png:
            pixels = png.convert("RGBA").tobytes()
        with pytest.raises(FrozenInstanceError):
            captured.width = 1
        with pytest.raises(TypeError):
            vars(captured)
        with pytest.raises(AdapterRefusal):
            capture_png(build, "scenes/main.py", "missing")
        session = build._draw_sessions.pop(captured.scene_id)
        try:
            with pytest.raises(AdapterRefusal, match="native session"):
                capture_png(build, "scenes/main.py", "picture")
        finally:
            build._draw_sessions[captured.scene_id] = session
        native = native_module()
        domain = native.ResourceDomain(1, 1, 1, 1, 1, sampler_bytes=65536, sampler_work=100000)
        with native.RasterOwner(domain) as owner:
            bound = bind_png(owner, captured)
            assert bound.capture is captured
            assert bound.rgba_sha256 == hashlib.sha256(pixels).hexdigest()
            assert bound.profile and bound.backend and bound.handle
            with pytest.raises(TypeError):
                vars(bound)
            with pytest.raises(FrozenInstanceError):
                bound.handle = "other"
            with pytest.raises(AdapterRefusal, match="bytes disagree"):
                bind_png(owner, replace(captured, data=captured.data + b"x"))
        assert domain.sampler_snapshot() == {"bytes": 0, "work": 0}
        with native.RasterOwner(domain) as owner:
            with pytest.raises(AdapterRefusal, match="codec identity"):
                bind_png(owner, replace(captured, width=1, height=2))
            assert domain.sampler_snapshot() == {"bytes": 0, "work": 0}
            with pytest.raises(AdapterRefusal, match="engine identity"):
                bind_png(owner, replace(captured, engine_json=b"{}"))

        from beatwright.runtime import image_binding as binding

        with native.RasterOwner(domain) as owner:
            retained_source = bind_png(owner, captured)
            original_loads = binding.json.loads
            for phase in ("parse", "record"):
                for failure in (
                    MemoryError("PNG publication"),
                    KeyboardInterrupt("PNG publication"),
                ):
                    with monkeypatch.context() as patch:
                        if phase == "parse":

                            def parse(
                                data: bytes,
                                *args: object,
                                _failure: BaseException = failure,
                                **kwargs: object,
                            ) -> JsonObject:
                                if type(data) is bytes and b'"rgba_sha256"' in data:
                                    raise _failure
                                return original_loads(data, *args, **kwargs)

                            patch.setattr(binding.json, "loads", parse)
                        else:

                            def record(
                                *args: object, _failure: BaseException = failure, **kwargs: object
                            ) -> None:
                                raise _failure

                            patch.setattr(binding, "BoundPng", record)
                        with pytest.raises(type(failure)) as caught:
                            bind_png(owner, captured)
                        assert caught.value is failure
                    # Retire only the provisional source, preserving the prior
                    # caller-owned source and the original exception object.
                    assert domain.sampler_snapshot() == {"bytes": 8, "work": 0}
                    retry = bind_png(owner, captured)
                    owner.command(
                        json.dumps(
                            {
                                "version": 1,
                                "op": "release",
                                "kind": "source",
                                "handle": retry.handle,
                            }
                        ).encode()
                    )
                    assert domain.sampler_snapshot() == {"bytes": 8, "work": 0}
            owner.command(
                json.dumps(
                    {
                        "version": 1,
                        "op": "release",
                        "kind": "source",
                        "handle": retained_source.handle,
                    }
                ).encode()
            )
            assert domain.sampler_snapshot() == {"bytes": 0, "work": 0}

        # Both actual content-addressed files are independently checked on capture.
        from beatwright.render.images import _content_bytes

        for digest in {captured.source_sha256, captured.encoded_sha256}:
            original = _content_bytes(build.root, digest)
            paths = [
                build.root / ".cache/assets" / f"{digest}.png",
                build.root / "assets/imported" / f"{digest}.png",
            ]
            existing = [p for p in paths if p.is_file()]
            for p in existing:
                p.write_bytes(b"tampered")
            try:
                with pytest.raises((ValueError, FileNotFoundError)):
                    capture_png(build, "scenes/main.py", "picture")
            finally:
                for p in existing:
                    p.write_bytes(original)
        retained = captured.data
    finally:
        for session in build._draw_sessions.values():
            session.close()
        registry.current = None
    assert hashlib.sha256(retained).hexdigest() == captured.encoded_sha256


def test_codec_identity_mismatch_releases_source(monkeypatch: MonkeyPatch) -> None:
    from types import SimpleNamespace

    from beatwright.runtime import engine as shared_engine
    from beatwright.runtime.image_binding import CapturedPng

    data = b"captured bytes"
    digest = hashlib.sha256(data).hexdigest()
    capture = CapturedPng(
        "build",
        b"{}",
        "entry",
        "scene",
        4,
        "manifest",
        "plan",
        "snapshot",
        ("canvas", 64, 64),
        "image",
        "source",
        "source-digest",
        digest,
        2,
        1,
        data,
    )

    class Owner:
        def __init__(self: Self) -> None:
            self.released = []

        def _publication(self: Self) -> RasterPublication:
            owner = self

            class Publication:
                reply = None

                def ingest_png(
                    self: Self, actual: bytes, token: CancellationToken | None = None
                ) -> bytes:
                    self.reply = owner.ingest_png(actual, token=token)
                    return self.reply

                def abort(self: Self) -> None:
                    if self.reply is not None:
                        owner._retire_unpublished_reply(self.reply)
                        self.reply = None

            return Publication()

        def ingest_png(self: Self, actual: bytes, token: CancellationToken | None = None) -> bytes:
            assert actual == data
            return json.dumps(
                {
                    "status": "ok",
                    "handle": "source-handle",
                    "identity": {
                        "encoded_sha256": digest,
                        "rgba_sha256": "a" * 64,
                        "width": 1,
                        "height": 2,
                        "profile": "profile",
                        "backend": "backend",
                    },
                }
            ).encode()

        def _retire_unpublished_reply(self: Self, reply: bytes) -> None:
            self.released.append(json.loads(reply)["handle"])

    monkeypatch.setattr(shared_engine, "native_module", lambda: SimpleNamespace(RasterOwner=Owner))
    monkeypatch.setattr(shared_engine, "engine_identity", lambda: {})
    owner = Owner()
    with pytest.raises(AdapterRefusal, match="codec identity"):
        bind_png(owner, capture)
    assert owner.released == ["source-handle"]


def test_only_compilation_proves_image_source_relationship(tmp_path: Path) -> None:
    from PIL.PngImagePlugin import PngInfo

    from beatwright.compiler.registry import PublishedBuild
    from beatwright.runtime.scene import _canonical

    init_project(tmp_path, "Image provenance")
    project_path = tmp_path / "project.json"
    project = json.loads(project_path.read_text())
    project["canvas"] = {"width": 64, "height": 64}
    project_path.write_text(json.dumps(project))
    for index, (name, color, tagged) in enumerate(
        [
            ("sun", (220, 100, 2), False),
            ("sea", (1, 3, 221), False),
            ("sun_copy", (220, 100, 2), True),
        ]
    ):
        image = Image.new("RGB", (2, 1), color)
        path = tmp_path / f"{name}.png"
        metadata = PngInfo()
        if tagged:
            metadata.add_text("source", "different original encoding")
        image.save(path, pnginfo=metadata)
        import_image(tmp_path, index, name, path)
    (tmp_path / "scenes/main.py").write_text(
        """from beatwright.author import Canvas, Image, Scene, at_ms
from beatwright.model.composition import ENCODED_PROFILE
def build(ctx):
    return Scene("pair", Canvas(64, 64), (
        Image("sun", (at_ms(0), at_ms(100)), 2, 1, ctx.asset("sun")),
        Image("sea", (at_ms(0), at_ms(100)), 2, 1, ctx.asset("sea")),
        Image("sun_copy", (at_ms(0), at_ms(100)), 2, 1, ctx.asset("sun_copy")),
    ), compositing_profile=ENCODED_PROFILE)
"""
    )
    configure_scenes(tmp_path, 3, ("scenes.main",), ("scenes",))
    registry = CodeRegistry(tmp_path, raster_target=lambda _: TextRasterTarget.canvas(64, 64))
    registry.refresh()
    assert not registry.errors
    build = registry.acquire()
    unverified = None
    try:
        sun = capture_png(build, "scenes/main.py", "sun")
        sea = capture_png(build, "scenes/main.py", "sea")
        copy = capture_png(build, "scenes/main.py", "sun_copy")
        assert sun.source_sha256 != copy.source_sha256
        assert sun.encoded_sha256 == copy.encoded_sha256
        assert sun.encoded_sha256 != sea.encoded_sha256
        assert type(build._verified_png_relations) is tuple
        scenes = build.scenes()
        scene = scenes["scenes/main.py"]
        manifest = json.loads(scene["manifest"])
        for rows in (scene["drawables"], manifest["drawables"]):
            by_id = {row["id"]: row for row in rows}
            by_id["sun"]["asset"]["source_ref"] = by_id["sea"]["asset"]["source_ref"]
        scene["manifest"] = _canonical(manifest)
        scene["digest"] = hashlib.sha256(scene["manifest"].encode()).hexdigest()
        unverified = PublishedBuild(build.inputs, scenes, "direct constructor")
        assert unverified._draw_sessions["pair"].scene.raw == _canonical(scene)
        with pytest.raises(AdapterRefusal, match="relationship was not verified"):
            capture_png(unverified, "scenes/main.py", "sun")
        # A genuine scene still needs verification when passed to the constructor.
        with pytest.raises(AdapterRefusal, match="relationship was not verified"):
            capture_png(unverified, "scenes/main.py", "sea")
    finally:
        for item in (build, unverified):
            if item is not None:
                for session in item._draw_sessions.values():
                    session.close()
        registry.current = None
