"""Prepared coverage transport stays bound to a held compiler generation."""

from __future__ import annotations

import hashlib
import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pytest import MonkeyPatch

from beatwright.compiler.config import configure_scenes
from beatwright.compiler.registry import PublishedBuild
from beatwright.preview.activity import ProjectActivity
from beatwright.preview.app import create_app
from beatwright.project import init_project
from beatwright.project.assets import import_font
from beatwright.runtime.text_binding import CapturedCoverage, capture_text

pytestmark = pytest.mark.skipif(
    not os.getenv("BEATWRIGHT_ENGINE_BUNDLE"), reason="requires native bundle"
)
FONT = Path(__file__).parent / "fixtures/fonts/dejavu/DejaVuSans.ttf"
SOURCE = """from beatwright.author import Canvas, Text, Rect, Scene, Transform, at_ms
from beatwright.model.composition import ENCODED_PROFILE
def build(ctx):
    window = at_ms(0), at_ms(100)
    return Scene('text', Canvas(960, 540), (
        Rect('base', window, 64, 64, '#25598d',
             transform=Transform(position=(80, 160))),
        Text('text', (at_ms(10), at_ms(90)), text='fi', font=ctx.font('latin'),
             font_size=256, direction='ltr', language='en', ink='#dc2864',
             transform=Transform(position=(32, 300))),
        Rect('over', window, 16, 16, '#666666',
             transform=Transform(position=(80, 160))),
    ), compositing_profile=ENCODED_PROFILE)
"""


@pytest.fixture
def text_app(tmp_path: Path) -> Iterator[tuple[FastAPI, PublishedBuild]]:
    init_project(tmp_path, "Prepared text")
    import_font(tmp_path, 0, "latin", FONT)
    (tmp_path / "scenes/main.py").write_text(SOURCE)
    configure_scenes(tmp_path, 1, ("scenes.main",), ("scenes",))
    app = create_app(tmp_path)
    registry = app.state.scene_registry
    registry.refresh()
    assert not registry.errors
    build = registry.acquire()
    yield app, build


def test_coverage_requires_exact_preparation_and_current_generation(
    text_app: tuple[FastAPI, PublishedBuild],
) -> None:
    app, build = text_app
    capture = capture_text(build, "scenes/main.py", "text")
    plane = capture.planes[0]
    params = {
        "build": build.id,
        "width": 960,
        "height": 540,
        "css_width": 960,
        "css_height": 540,
        "dpr": 1,
    }
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)) as client:
        response = client.get("/api/shared-engine/raster-preparation", params=params)
        assert response.status_code == 200, response.text
        prepared = response.json()["preparation"]
        assert prepared["alpha_sources"] == [
            {"sha256": plane.sha256, "width": plane.width, "height": plane.height}
        ]
        query = dict(params, preparation=prepared["identity"], source=plane.sha256)
        response = client.get("/api/shared-engine/raster-coverage", params=query)
        assert response.status_code == 200, response.text
        assert response.content == plane.data
        assert hashlib.sha256(response.content).hexdigest() == plane.sha256
        assert response.headers["content-length"] == str(plane.width * plane.height)
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["content-type"] == "application/octet-stream"
        assert response.headers["etag"] == f'"{plane.sha256}"'
        assert (
            client.get(
                "/api/shared-engine/raster-coverage", params=dict(query, source="0" * 64)
            ).status_code
            == 404
        )
        for changes in ({"preparation": "0" * 64}, {"build": "retired"}):
            assert (
                client.get(
                    "/api/shared-engine/raster-coverage", params=dict(query, **changes)
                ).status_code
                == 409
            )
        assert (
            client.get(
                "/api/shared-engine/raster-coverage", params=dict(query, source="invalid")
            ).status_code
            == 422
        )
        # Admit all rows during preparation, including the initially inactive text.
        # Sampled frames admit sources for active commands only.
        for numerator, side, active in (
            ("10", "left", False),
            ("10", "right", True),
            ("90", "left", True),
            ("90", "right", False),
        ):
            frame = client.get(
                "/api/shared-engine/raster-frame",
                params=dict(
                    params,
                    preparation=prepared["identity"],
                    numerator=numerator,
                    denominator="1",
                    side=side,
                ),
            )
            assert frame.status_code == 200, frame.text
            layers = frame.json()["request"]["layers"]
            assert [item["type"] for item in layers] == (
                ["rectangle", "alpha", "rectangle"] if active else ["rectangle", "rectangle"]
            )


def test_disconnected_coverage_capture_remains_owned_through_shutdown(
    text_app: tuple[FastAPI, PublishedBuild], monkeypatch: MonkeyPatch
) -> None:
    import asyncio
    from threading import Event

    import httpx2 as httpx

    from beatwright.preview.activity import ProjectActivity
    from beatwright.runtime import raster_binding as binding

    app, build = text_app
    started, release, finished = Event(), Event(), Event()
    original = binding.prepared_coverage

    def blocked(*args: object, **kwargs: object) -> CapturedCoverage:
        started.set()
        assert release.wait(10), "coverage test release timed out"
        try:
            return original(*args, **kwargs)
        finally:
            finished.set()

    async def exercise() -> None:
        incoming, outgoing = asyncio.Queue(), asyncio.Queue()
        draining = asyncio.Event()
        original_drain = ProjectActivity.drain

        async def drain(activity: ProjectActivity) -> None:
            draining.set()
            await original_drain(activity)

        monkeypatch.setattr(ProjectActivity, "drain", drain)
        lifespan = asyncio.create_task(app({"type": "lifespan"}, incoming.get, outgoing.put))
        await incoming.put({"type": "lifespan.startup"})
        assert await asyncio.wait_for(outgoing.get(), 5) == {"type": "lifespan.startup.complete"}
        shutdown = False
        request = None
        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 50000)),
                base_url="http://127.0.0.1:8765",
            ) as client:
                params = {
                    "build": build.id,
                    "width": 960,
                    "height": 540,
                    "css_width": 960,
                    "css_height": 540,
                    "dpr": 1,
                }
                response = await client.get("/api/shared-engine/raster-preparation", params=params)
                assert response.status_code == 200, response.text
                prepared = response.json()["preparation"]
                params.update(
                    preparation=prepared["identity"], source=prepared["alpha_sources"][0]["sha256"]
                )
                monkeypatch.setattr(binding, "prepared_coverage", blocked)
                request = asyncio.create_task(
                    client.get("/api/shared-engine/raster-coverage", params=params)
                )
                assert await asyncio.to_thread(started.wait, 5)
                request.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await request
                assert app.state.activity.busy()
                await incoming.put({"type": "lifespan.shutdown"})
                shutdown = True
                await asyncio.wait_for(draining.wait(), 5)
                assert not lifespan.done() and outgoing.empty()
                assert not finished.is_set() and app.state.activity.busy()
        finally:
            release.set()
            if request:
                await asyncio.gather(request, return_exceptions=True)
            if not shutdown:
                await incoming.put({"type": "lifespan.shutdown"})
            assert await asyncio.wait_for(outgoing.get(), 10) == {
                "type": "lifespan.shutdown.complete"
            }
            await asyncio.wait_for(lifespan, 5)
        assert finished.is_set() and not app.state.activity.busy()

    asyncio.run(exercise())
