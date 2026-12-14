"""Production preview binds whole-scene preparation before sampling."""

from __future__ import annotations

import asyncio
import gc
import hashlib
import json
import math
import re
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from fractions import Fraction
from pathlib import Path
from threading import Event, Timer
from weakref import ref

import httpx2 as httpx
import pytest
from fastapi.applications import FastAPI
from fastapi.testclient import TestClient
from pytest import MonkeyPatch

from beatwright.compiler.config import configure_scenes
from beatwright.compiler.registry import PublishedBuild
from beatwright.model import JsonObject
from beatwright.model.temporal.clips import Side
from beatwright.preview import raster_cache as cache_module
from beatwright.preview.activity import ProjectActivity
from beatwright.preview.app import create_app
from beatwright.preview.raster_cache import RasterPreparationCache
from beatwright.project import init_project
from beatwright.runtime.raster_adapter import EXPERIMENTAL_PROFILE, AdapterRefusal
from beatwright.runtime.raster_binding import PreparedRasterScene, SampledRasterSnapshot
from beatwright.runtime.scene import NativeDrawSession

pytestmark = pytest.mark.integration


def project(tmp_path: Path, *, unsupported: bool = False) -> tuple[FastAPI, PublishedBuild]:
    init_project(tmp_path, "Prepared preview")
    path = tmp_path / "project.json"
    data = json.loads(path.read_text())
    data["canvas"] = {"width": 64, "height": 64}
    path.write_text(json.dumps(data))
    opacity = 0.5 if unsupported else 1
    (tmp_path / "scenes/main.py").write_text(
        "from beatwright.author import Canvas, Rect, Scene, Transform, at_ms\n"
        "from beatwright.model.composition import ENCODED_PROFILE\n"
        "def build(ctx):\n"
        "    return Scene('prepared', Canvas(64, 64), (\n"
        "        Rect('red', (at_ms(0), at_ms(100)), 2, 2, '#ff0000',\n"
        "             transform=Transform(position=(4, 4))),\n"
        "        Rect('later', (at_ms(50), at_ms(100)), 2, 2, '#0000ff',\n"
        f"             opacity={opacity}, transform=Transform(position=(4, 4))),\n"
        "    ), compositing_profile=ENCODED_PROFILE)\n"
    )
    configure_scenes(tmp_path, 0, ("scenes.main",), ("scenes",))
    app = create_app(tmp_path)
    registry = app.state.scene_registry
    registry.refresh()
    assert not registry.errors
    return app, registry.acquire()


def grid(build: PublishedBuild) -> JsonObject:
    return {
        "build": build.id,
        "width": 32,
        "height": 16,
        "css_width": 37.25,
        "css_height": 31.5,
        "dpr": 1.5,
    }


def test_preparation_and_exact_frame_are_bound_to_build_grid_and_time(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    binding = cache_module.binding
    prepare = binding.prepare_build
    sample = binding.sample_prepared
    prepared_grids = []
    queries = []

    def prepare_once(*args: object, **kwargs: object) -> PreparedRasterScene:
        prepared_grids.append(kwargs["css_size"])
        return prepare(*args, **kwargs)

    def observe_query(
        prepared: PreparedRasterScene, time: Fraction, *, side: Side | None
    ) -> SampledRasterSnapshot:
        queries.append((Fraction(time), side.value if side else None))
        return sample(prepared, time, side=side)

    monkeypatch.setattr(binding, "prepare_build", prepare_once)
    monkeypatch.setattr(binding, "sample_prepared", observe_query)

    app, build = project(tmp_path)
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)) as client:
        params = grid(build)
        response = client.get("/api/shared-engine/raster-preparation", params=params)
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store"
        assert re.fullmatch(r"prepare;dur=\d+\.\d{3}", response.headers["server-timing"])
        receipt = response.json()
        assert receipt["profile"] == "beatwright.prepared_raster_preview_v1"
        prepared = receipt["preparation"]
        assert (
            hashlib.sha256(receipt["preparation_json"].encode()).hexdigest() == prepared["identity"]
        )
        assert json.loads(receipt["preparation_json"]) == {
            key: value for key, value in prepared.items() if key != "identity"
        }
        assert prepared["build_id"] == build.id
        assert prepared["engine"] == build.engine
        assert prepared["grid"]["backing"] == [32, 16]
        params.update(preparation=prepared["identity"], numerator="25", denominator="3")
        frame = client.get("/api/shared-engine/raster-frame", params=params)
        assert frame.status_code == 200, frame.text
        assert re.fullmatch(
            r"prepare;dur=\d+\.\d{3}, sample;dur=\d+\.\d{3}, project;dur=\d+\.\d{3}",
            frame.headers["server-timing"],
        )
        first = frame.json()
        assert first["build_id"] == build.id
        assert first["preparation"] == prepared["identity"]
        assert first["engine"] == prepared["engine"]
        assert first["request"]["geometry"]["width"] == 32
        assert len(first["request"]["layers"]) == 1
        params.update(numerator="75", denominator="1")
        later = client.get("/api/shared-engine/raster-frame", params=params)
        assert later.status_code == 200, later.text
        assert len(later.json()["request"]["layers"]) == 2
        assert later.json()["snapshot_identity"] != first["snapshot_identity"]
        params.update(numerator="50", side="left")
        left = client.get("/api/shared-engine/raster-frame", params=params)
        assert left.status_code == 200, left.text
        assert len(left.json()["request"]["layers"]) == 1
        assert left.json()["side"] == "left"
        params["side"] = "right"
        right = client.get("/api/shared-engine/raster-frame", params=params)
        assert right.status_code == 200, right.text
        assert len(right.json()["request"]["layers"]) == 2
        assert right.json()["time"] == {"numerator": "50", "denominator": "1"}
        params["preparation"] = "0" * 64
        assert client.get("/api/shared-engine/raster-frame", params=params).status_code == 409
        params["preparation"] = prepared["identity"]
        params["css_width"] = math.nextafter(37.25, math.inf)
        assert client.get("/api/shared-engine/raster-frame", params=params).status_code == 409
        params["numerator"] = "01"
        assert client.get("/api/shared-engine/raster-frame", params=params).status_code == 422
        assert client.post("/api/shared-engine/raster-frame", json={}).status_code == 405

        assert prepared_grids == [(37.25, 31.5), (math.nextafter(37.25, math.inf), 31.5)]
        assert queries == [
            (Fraction(25, 3), None),
            (Fraction(75), None),
            (Fraction(50), "left"),
            (Fraction(50), "right"),
        ]

    # Lifespan shutdown frees the proof. Reopening the app builds it again.
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)) as client:
        from time import monotonic, sleep

        deadline = monotonic() + 5
        while client.get("/api/preview-state").json()["build"]["id"] is None:
            assert monotonic() < deadline
            sleep(0.01)
        assert (
            client.get("/api/shared-engine/raster-preparation", params=grid(build)).status_code
            == 200
        )
    assert len(prepared_grids) == 3


def test_inactive_unsupported_content_refuses_before_native_sample(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    app, build = project(tmp_path, unsupported=True)

    def forbid(*args: object, **kwargs: object) -> None:
        pytest.fail("unsupported whole scene must refuse before native sampling")

    monkeypatch.setattr(NativeDrawSession, "sample", forbid)
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)) as client:
        response = client.get("/api/shared-engine/raster-preparation", params=grid(build))
        assert response.status_code == 422, response.text
        assert response.json()["detail"]["code"] == "raster_unsupported"


def test_published_generation_invalidates_cached_preparation(tmp_path: Path) -> None:
    app, build = project(tmp_path)
    # Drive publication directly so it cannot race the background watcher.
    with closing(
        TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000))
    ) as client:
        params = grid(build)
        response = client.get("/api/shared-engine/raster-preparation", params=params)
        assert response.status_code == 200, response.text
        identity = response.json()["preparation"]["identity"]
        source = tmp_path / "scenes/main.py"
        source.write_text(source.read_text().replace("#ff0000", "#00ff00"))
        registry = app.state.scene_registry
        registry.refresh(force=True)
        assert not registry.errors
        new_build = registry.acquire()
        assert new_build.id != build.id

        params.update(preparation=identity, numerator="1", denominator="1")
        assert client.get("/api/shared-engine/raster-frame", params=params).status_code == 409
        assert (
            client.get("/api/shared-engine/raster-preparation", params=grid(build)).status_code
            == 409
        )
        # An idle cache can keep proof bytes for the old grid. It must release
        # the retired captured build and its native sessions.
        old_build = ref(build)
        old_sessions = tuple(ref(session) for session in build._draw_sessions.values())
        del build
        gc.collect()
        assert old_build() is None
        assert old_sessions and all(session() is None for session in old_sessions)

        response = client.get("/api/shared-engine/raster-preparation", params=grid(new_build))
        assert response.status_code == 200, response.text
        assert response.json()["preparation"]["identity"] != identity


def test_cache_serializes_misses_and_bounds_retained_proof(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    _, build = project(tmp_path)
    cache = cache_module.RasterPreparationCache(max_entries=2)
    started = Event()
    release = Event()
    calls = []
    prepare = cache_module.binding.prepare_build

    def observe_prepare(*args: object, **kwargs: object) -> PreparedRasterScene:
        calls.append(kwargs["backing_size"])
        started.set()
        assert release.wait(timeout=5)
        return prepare(*args, **kwargs)

    def get(backing: tuple[int, int]) -> PreparedRasterScene:
        return cache.get(
            lambda: build, backing=backing, css=(37.25, 31.5), dpr=1.5, profile=EXPERIMENTAL_PROFILE
        )

    monkeypatch.setattr(cache_module.binding, "prepare_build", observe_prepare)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(get, (32, 16))
        try:
            assert started.wait(timeout=5)
            second = pool.submit(get, (32, 16))
        finally:
            release.set()
        assert first.result().identity == second.result().identity
    assert calls == [(32, 16)]

    get((33, 16))
    get((32, 16))
    get((34, 16))
    get((33, 16))
    assert calls == [(32, 16), (33, 16), (34, 16), (33, 16)]

    # The byte limit allows one prepared grid even if the entry limit allows more.
    single_size = cache._entries[next(reversed(cache._entries))].size
    cache = cache_module.RasterPreparationCache(max_entries=4, max_bytes=single_size)
    get((33, 16))
    get((34, 16))
    assert len(cache._entries) == 1
    assert cache._bytes == single_size
    get((33, 16))
    assert calls[-3:] == [(33, 16), (34, 16), (33, 16)]

    cache = cache_module.RasterPreparationCache(max_bytes=single_size - 1)
    get((33, 16))
    get((33, 16))
    assert calls[-2:] == [(33, 16), (33, 16)]
    assert cache._bytes == 0

    cache = cache_module.RasterPreparationCache()
    get((32, 16))
    monkeypatch.setattr(cache_module, "engine_identity", lambda: {})
    with pytest.raises(AdapterRefusal, match="engine identity is stale"):
        get((32, 16))
    assert cache._bytes == 0


def test_cache_counts_membership_set_and_validates_grid(tmp_path: Path) -> None:
    from sys import getsizeof

    assert cache_module._proof_bytes(frozenset(("row-1", "row-2"))) == (
        getsizeof(frozenset(("row-1", "row-2"))) + getsizeof("row-1") + getsizeof("row-2")
    )
    _, build = project(tmp_path)
    cache = cache_module.RasterPreparationCache()
    with pytest.raises(AdapterRefusal, match="invalid backing grid"):
        cache.get(
            lambda: build,
            backing=(32, 16),
            css=(37.25, math.nan),
            dpr=1.5,
            profile=EXPERIMENTAL_PROFILE,
        )
    assert cache._bytes == 0


@pytest.mark.parametrize("endpoint", ["raster-preparation", "raster-frame"])
def test_cancelled_raster_request_is_joined_before_cache_clear(
    tmp_path: Path, monkeypatch: MonkeyPatch, endpoint: str
) -> None:
    app, build = project(tmp_path)
    params = grid(build)
    started = Event()
    finished = Event()
    release = Event()
    expired = Event()
    cleared = []
    prepare_path = "/api/shared-engine/raster-preparation"
    cache_class = cache_module.RasterPreparationCache
    clear = cache_class.clear
    drain = ProjectActivity.drain

    def track_clear(cache: RasterPreparationCache) -> None:
        assert not app.state.activity.busy()
        cleared.append((finished.is_set(), len(cache._entries), cache._bytes))
        clear(cache)
        assert not cache._entries and cache._bytes == 0

    def release_on_timeout() -> None:
        expired.set()
        release.set()

    def pause(
        original: Callable[..., JsonObject | PreparedRasterScene],
    ) -> Callable[..., JsonObject | PreparedRasterScene]:
        def blocked(*args: object, **kwargs: object) -> JsonObject | PreparedRasterScene:
            started.set()
            assert release.wait(timeout=12) and not expired.is_set()
            result = original(*args, **kwargs)
            finished.set()
            return result

        return blocked

    async def exercise() -> None:
        drain_entered = asyncio.Event()
        incoming = asyncio.Queue()
        outgoing = asyncio.Queue()

        async def track_drain(activity: ProjectActivity) -> None:
            drain_entered.set()
            await drain(activity)

        monkeypatch.setattr(cache_class, "clear", track_clear)
        monkeypatch.setattr(ProjectActivity, "drain", track_drain)
        lifespan = asyncio.create_task(app({"type": "lifespan"}, incoming.get, outgoing.put))
        await incoming.put({"type": "lifespan.startup"})
        assert await asyncio.wait_for(outgoing.get(), timeout=5) == {
            "type": "lifespan.startup.complete"
        }
        transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 50000))
        shutdown_started = False
        try:
            async with httpx.AsyncClient(
                transport=transport, base_url="http://127.0.0.1:8765"
            ) as client:
                if endpoint == "raster-frame":
                    response = await client.get(prepare_path, params=params)
                    assert response.status_code == 200, response.text
                    params.update(
                        preparation=response.json()["preparation"]["identity"],
                        numerator="25",
                        denominator="1",
                    )
                    monkeypatch.setattr(
                        NativeDrawSession, "sample", pause(NativeDrawSession.sample)
                    )
                else:
                    # Pause before the worker can acquire the cache lock or insert the proof.
                    monkeypatch.setattr(cache_class, "get", pause(cache_class.get))

                request = asyncio.create_task(
                    client.get(f"/api/shared-engine/{endpoint}", params=params)
                )
                try:
                    assert await asyncio.to_thread(started.wait, 5)
                    request.cancel()
                    done, _ = await asyncio.wait({request}, timeout=5)
                    assert request in done and request.cancelled()
                    assert app.state.activity.busy()

                    await incoming.put({"type": "lifespan.shutdown"})
                    shutdown_started = True
                    await asyncio.wait_for(drain_entered.wait(), timeout=5)
                    assert not lifespan.done()
                    assert outgoing.empty()
                    assert not cleared
                    assert app.state.activity.busy()
                finally:
                    release.set()
                    await asyncio.gather(request, return_exceptions=True)
        finally:
            if not shutdown_started:
                await incoming.put({"type": "lifespan.shutdown"})
            assert await asyncio.wait_for(outgoing.get(), timeout=5) == {
                "type": "lifespan.shutdown.complete"
            }
            await asyncio.wait_for(lifespan, timeout=5)

        assert len(cleared) == 1
        completed, count, charged = cleared[0]
        assert completed and count == 1 and charged > 0
        assert not app.state.activity.busy()

    watchdog = Timer(10, release_on_timeout)
    watchdog.start()
    try:
        asyncio.run(exercise())
        assert not expired.is_set()
    finally:
        watchdog.cancel()
        watchdog.join()
