"""Serve a local, read-only preview session."""

from __future__ import annotations

import asyncio
import hashlib
import json
import mimetypes
import re
import sys
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock
from time import perf_counter
from typing import Annotated

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response
from starlette.background import BackgroundTask

from beatwright import web_files
from beatwright.compiler.config import configured_timeline
from beatwright.compiler.inputs import capture_audio
from beatwright.compiler.registry import CodeRegistry, PublishedBuild
from beatwright.model import JsonObject
from beatwright.model.encoding import encoded
from beatwright.preview.activity import ProjectActivity
from beatwright.preview.local_access import LocalAccessMiddleware
from beatwright.preview.playback import _PlaybackPreview, read_playback
from beatwright.preview.raster_cache import RasterPreparationCache
from beatwright.preview.timeline import _TimelinePreview
from beatwright.project import load_project
from beatwright.project.assets import asset_path
from beatwright.project.canvas import canvas_size
from beatwright.render.timeline_visibility import visible_timeline_frame
from beatwright.runtime.engine import EngineIdentity, engine_bundle, engine_identity
from beatwright.runtime.path_paint import PathCancellation
from beatwright.runtime.path_timeline import KIND, PathSession, read_manifest
from beatwright.runtime.raster_binding import PreparedRasterScene
from beatwright.runtime.timeline import TimelineSession, timeline_content_digest, verify_timeline


def diagnostic_text(state: JsonObject) -> str:
    """Format a state update's build diagnostics for the terminal."""
    errors = state.get("errors")
    if not isinstance(errors, dict):
        return ""
    lines: list[str] = []
    for item in errors.values():
        if not isinstance(item, dict):
            continue
        location = item.get("scene_file") or "project"
        line = item.get("line")
        where = f"{location}:{line}" if line is not None else str(location)
        lines.append(f"{where}: {item.get('message')}")
    return "\n".join(lines)


_PLAYBACK_BATCH_BYTES = 8 * 1024 * 1024
_MISSING = object()
_CSP = (
    "default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; style-src 'self'; "
    "img-src 'self' data: blob:; media-src 'self' blob:; connect-src 'self'; "
    "worker-src 'self' blob:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
)
_WEB = Path(__file__).resolve().parent / "web"
_SHARED_SCRIPTS = frozenset(web_files.SHARED_SCRIPTS)
_FILES = web_files.preview_files()


def _select_fields(state: JsonObject, fields: str | None) -> JsonObject:
    """Limit each poll response to the dotted paths the page requested."""
    if not fields:
        return state
    selected: JsonObject = {}
    for raw in fields.split(","):
        name = raw.strip()
        if not name:
            continue
        parts = name.split(".")
        value: object = state
        for part in parts:
            if not isinstance(value, dict) or part not in value:
                value = _MISSING
                break
            value = value[part]
        if value is _MISSING:
            continue
        target = selected
        for part in parts[:-1]:
            child = target.get(part)
            if not isinstance(child, dict):
                child = {}
                target[part] = child
            target = child
        target[parts[-1]] = value
    return selected


def create_app(
    directory: Path,
    *,
    timeline: Path | None = None,
    timeline_sha256: str | None = None,
    require_configured: bool = False,
) -> FastAPI:
    """Serve a read-only preview of a Python project or a compiled timeline."""
    directory = directory.resolve()
    load_project(directory)
    if (timeline is None) != (timeline_sha256 is None):
        raise ValueError("Compiled preview requires both the timeline and its SHA-256")
    if timeline_sha256 is not None and re.fullmatch(r"[0-9a-f]{64}", timeline_sha256) is None:
        raise ValueError("Compiled preview requires a lowercase SHA-256")
    registry = CodeRegistry(directory) if timeline is None else None
    activity = ProjectActivity()
    raster_cache = RasterPreparationCache()
    playback_directory = directory / "playback"
    playback_present = (playback_directory / "manifest.json").is_file()
    content_sha256: str | None = None
    paths = False
    if timeline is not None:
        timeline_manifest = timeline / "manifest.json"
        if timeline_manifest.is_file():
            _, manifest = read_manifest(timeline)
            paths = manifest.get("kind") == KIND
            if paths:
                playback_present = False
            else:
                content_sha256 = timeline_content_digest(manifest)
    playback_ready: _PlaybackPreview | None = None
    playback_error: str | None = None
    timeline_ready = None
    timeline_error = None
    timeline_stop = Event()
    timeline_frame_slot = Lock()
    frame_cache_size = 120

    async def prepare_playback() -> None:
        nonlocal playback_ready, playback_error

        def prepare() -> _PlaybackPreview:
            assert timeline is not None and timeline_sha256 is not None
            project, _ = load_project(directory)
            if require_configured and configured_timeline(directory, project=project) != (
                timeline.resolve(),
                timeline_sha256,
            ):
                raise ValueError("Configured timeline changed before capture. Reopen the preview")
            expected = {timeline_sha256} | (
                {content_sha256} if content_sha256 is not None else set()
            )
            manifest, manifest_sha256 = read_playback(playback_directory, expected)
            lease = TemporaryDirectory(prefix="beatwright-playback-")
            try:
                audio_path, audio_sha256 = capture_audio(project, directory, Path(lease.name))
                if timeline_stop.is_set():
                    raise ValueError("Playback preparation cancelled")
                build_id = hashlib.sha256(
                    encoded(
                        {
                            "profile": "compiled_playback_preview_v1",
                            "timeline_sha256": timeline_sha256,
                            "playback_sha256": manifest_sha256,
                            "project_id": project["id"],
                            "project_revision": project["revision"],
                            "audio_sha256": audio_sha256,
                            "engine": engine_identity(),
                        }
                    )
                ).hexdigest()
                project.pop("history", None)
                return _PlaybackPreview(
                    playback_directory,
                    project,
                    manifest,
                    manifest_sha256,
                    build_id,
                    audio_path,
                    audio_sha256,
                    lease,
                )
            except BaseException:
                lease.cleanup()
                raise

        try:
            playback_ready = await activity.threaded(prepare)
        except (OSError, ValueError, KeyError, TypeError, RuntimeError) as error:
            playback_error = str(error)

    async def prepare_timeline() -> None:
        nonlocal timeline_ready, timeline_error

        def prepare() -> _TimelinePreview:
            assert timeline is not None and timeline_sha256 is not None
            project, _ = load_project(directory)
            if require_configured and configured_timeline(directory, project=project) != (
                timeline.resolve(),
                timeline_sha256,
            ):
                raise ValueError("Configured timeline changed before capture. Reopen the preview")
            if not paths:
                verify_timeline(
                    timeline,
                    directory,
                    expected_sha256=timeline_sha256,
                    expected_canvas=canvas_size(project),
                    stop=timeline_stop.is_set,
                    reuse=True,
                )
            lease = TemporaryDirectory(prefix="beatwright-timeline-")
            try:
                audio_path, audio_sha256 = capture_audio(project, directory, Path(lease.name))
                if timeline_stop.is_set():
                    raise ValueError("Timeline preparation cancelled")
                build_id = hashlib.sha256(
                    encoded(
                        {
                            "profile": "compiled_timeline_preview_v1",
                            "manifest_sha256": timeline_sha256,
                            "project_id": project["id"],
                            "project_revision": project["revision"],
                            "audio_sha256": audio_sha256,
                            "engine": engine_identity(),
                        }
                    )
                ).hexdigest()
                project.pop("history", None)
                session = (
                    PathSession(
                        timeline,
                        expected_sha256=timeline_sha256,
                        expected_canvas=canvas_size(project),
                        stop=timeline_stop.is_set,
                    )
                    if paths
                    else TimelineSession(
                        timeline, expected_sha256=timeline_sha256, idle_bytes=40 << 20
                    )
                )
                try:
                    if session.canvas != canvas_size(project):
                        raise ValueError("Timeline canvas differs from project canvas")
                    return _TimelinePreview(
                        session, project, build_id, audio_path, audio_sha256, lease
                    )
                except BaseException:
                    session.close()
                    raise
            except BaseException:
                lease.cleanup()
                raise

        try:
            timeline_ready = await activity.threaded(prepare)
        except (OSError, ValueError, KeyError, TypeError, RuntimeError) as error:
            timeline_error = str(error)

    scene_error: dict[str, str | None] = {"message": None}

    async def watch_scenes() -> None:
        assert registry is not None
        refresh = partial(registry.refresh, include_timeline=False)
        last_error = ""
        while True:
            try:
                updates = await activity.threaded(refresh)
                if updates:
                    scene_error["message"] = None
            except (OSError, ValueError, KeyError, TypeError, RuntimeError) as error:
                scene_error["message"] = str(error)
                updates = []
            for update in updates:
                text = diagnostic_text(update)
                if text and text != last_error:
                    print(text, file=sys.stderr, flush=True)
                last_error = text
            await asyncio.sleep(0.12 if updates else 0.5)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        nonlocal playback_ready, playback_error, timeline_ready, timeline_error
        timeline_stop.clear()
        playback_error = None
        timeline_error = None
        if timeline is not None:
            task = asyncio.create_task(
                prepare_playback() if playback_present else prepare_timeline()
            )
        else:
            task = asyncio.create_task(watch_scenes())
        try:
            yield
        finally:
            timeline_stop.set()
            if registry is not None:
                task.cancel()
            with suppress(asyncio.CancelledError):
                await task
            await activity.drain()
            if playback_ready is not None:
                playback_ready.close()
                playback_ready = None
            if timeline_ready is not None:
                timeline_ready.close()
                timeline_ready = None
            raster_cache.clear()
            if registry is not None:
                registry.release_current()

    app = FastAPI(title="Beatwright Preview", lifespan=lifespan, openapi_url=None)
    app.add_middleware(LocalAccessMiddleware)
    app.state.scene_registry = registry
    app.state.activity = activity

    def run[T, *Args](fn: Callable[[*Args], T], *args: *Args) -> T:
        with activity.working():
            try:
                return fn(*args)
            except (OSError, ValueError, KeyError, TypeError, RuntimeError) as error:
                raise HTTPException(400, str(error)) from error

    @app.middleware("http")
    async def preview_headers(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        response = await call_next(request)
        response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
        response.headers["Cross-Origin-Embedder-Policy"] = "require-corp"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = _CSP
        return response

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(_WEB / "preview.html", headers={"Cache-Control": "no-cache"})

    @app.get("/preview/{name:path}")
    def web_file(name: str) -> Response:
        if name not in _FILES:
            raise HTTPException(404)
        if name in _SHARED_SCRIPTS:
            return Response(
                dict(run(engine_bundle).scripts)[name],
                media_type="text/javascript",
                headers={"Cache-Control": "no-cache"},
            )
        path = _WEB / name
        if not path.is_file():
            path = web_files.SHARED_ROOT / name
        return FileResponse(path, headers={"Cache-Control": "no-cache"})

    def timeline_resource(generation: str | None) -> _TimelinePreview:
        if generation is None or timeline_ready is None or generation != timeline_ready.build_id:
            raise HTTPException(409, "Choose the verified timeline from /api/preview-state")
        return timeline_ready

    def resource_root(generation: str | None) -> tuple[Path, PublishedBuild | _TimelinePreview]:
        if registry is None:
            return directory, timeline_resource(generation)
        if not generation:
            raise HTTPException(409, "Choose a build from /api/preview-state")
        try:
            build = registry.acquire(generation)
        except ValueError as error:
            raise HTTPException(409, str(error)) from error
        return build.root, build

    def held_file(
        path: str | Path,
        _frame: PublishedBuild | _PlaybackPreview | _TimelinePreview,
        *,
        media_type: str | None = None,
    ) -> FileResponse:
        return FileResponse(
            path,
            media_type=media_type,
            background=BackgroundTask(lambda held: None, _frame),
        )

    @app.get("/api/preview-state", response_model=None)
    def preview_state(request: Request) -> Response:
        state = _select_fields(_preview_state(), request.query_params.get("fields"))
        body = json.dumps(state, separators=(",", ":")).encode()
        etag = '"' + hashlib.sha256(body).hexdigest()[:32] + '"'
        headers = {"ETag": etag, "Cache-Control": "no-cache"}
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers=headers)
        return Response(body, media_type="application/json", headers=headers)

    def _preview_state() -> JsonObject:
        if timeline is not None and playback_present:
            ready = playback_ready
            return {
                "project": ready.project if ready is not None else None,
                "scenes": [],
                "errors": {"playback": {"message": playback_error}} if playback_error else {},
                "build": {
                    "kind": "playback",
                    "id": ready.build_id if ready is not None else None,
                    "current": ready is not None,
                    "building": ready is None and playback_error is None,
                },
                "playback": {
                    "manifest": "/api/playback/manifest",
                    "manifest_sha256": ready.manifest_sha256,
                    "duration_ms": ready.manifest["duration_ms"],
                    "canvas": ready.manifest["canvas"],
                    "fps": ready.manifest["fps"],
                    "audio_sha256": ready.audio_sha256,
                }
                if ready is not None
                else None,
            }
        if timeline is not None:
            exact = timeline_ready
            return {
                "project": exact.project if exact is not None else None,
                "scenes": [],
                "errors": {"timeline": {"message": timeline_error}} if timeline_error else {},
                "build": {
                    "kind": "timeline",
                    "id": exact.build_id if exact is not None else None,
                    "current": exact is not None,
                    "building": exact is None and timeline_error is None,
                },
                "timeline": {
                    **(
                        {"kind": KIND, "fps": exact.session.fps}
                        if isinstance(exact.session, PathSession)
                        else {}
                    ),
                    "duration_ms": exact.session.duration_ms,
                    "canvas": list(exact.session.canvas),
                    "manifest_sha256": exact.session.manifest_sha256,
                    "audio_sha256": exact.audio_sha256,
                }
                if exact is not None
                else None,
            }
        if registry is None:
            raise HTTPException(409, "Preview state is unavailable without a build")
        state = registry.state()
        message = scene_error["message"]
        if message is not None and not state["errors"]:
            state["errors"] = {
                "project": {
                    "scene_file": "project.json",
                    "line": None,
                    "message": message,
                }
            }
        return state

    @app.get("/api/playback/manifest", response_model=None)
    def playback_manifest() -> Response:
        if playback_ready is None:
            raise HTTPException(409, "No verified playback track")
        return Response(
            json.dumps(playback_ready.manifest, separators=(",", ":")),
            media_type="application/json",
            headers={"Cache-Control": "no-cache"},
        )

    @app.get("/api/playback/{file}")
    def playback_page(file: str) -> Response:
        if playback_ready is None:
            raise HTTPException(409, "No verified playback track")
        page = next(
            (row for row in playback_ready.manifest["pages"] if row["file"] == file),
            None,
        )
        if page is None:
            raise HTTPException(404, "Unknown playback page")
        payload = (playback_ready.directory / file).read_bytes()
        if len(payload) != page["bytes"] or hashlib.sha256(payload).hexdigest() != page["sha256"]:
            raise HTTPException(404, "Playback page changed after the build")
        return Response(
            payload,
            media_type="application/octet-stream",
            headers={"Cache-Control": "no-cache"},
            background=BackgroundTask(lambda held: None, playback_ready),
        )

    @app.get("/api/timeline-frame", response_model=None)
    async def timeline_frame(
        request: Request,
        build: str,
        numerator: Annotated[str, Query(pattern="^(0|-?[1-9][0-9]{0,1233})$")],
        denominator: Annotated[str, Query(pattern="^[1-9][0-9]{0,1233}$")],
    ) -> dict[str, object] | Response:
        from beatwright.runtime.scene import _exact

        if timeline is None:
            raise HTTPException(404, "No compiled timeline")
        ready = timeline_resource(build)
        owner = ready.session
        time = run(_exact, f"{numerator}/{denominator}", "Timeline frame time")
        if not 0 <= time <= owner.duration_ms:
            raise HTTPException(422, "Timeline frame time is outside the compiled timeline")
        if not timeline_frame_slot.acquire(blocking=False):
            raise HTTPException(429, "Timeline frame is busy", headers={"Retry-After": "1"})
        stop = Event()
        path_cancel = PathCancellation() if isinstance(owner, PathSession) else None

        async def watch_disconnect() -> None:
            while not stop.is_set():
                if timeline_stop.is_set() or await request.is_disconnected():
                    stop.set()
                    if path_cancel is not None:
                        path_cancel.cancel()
                    return
                await asyncio.sleep(0.05)

        def sample() -> dict[str, object] | Response:
            try:
                if isinstance(owner, PathSession):
                    from concurrent.futures import CancelledError

                    try:
                        mode, sample_ms, data = owner.preview(time, path_cancel)
                    except CancelledError as error:
                        raise ValueError("Path preview canceled") from error
                    return Response(
                        data,
                        media_type="application/octet-stream",
                        headers={
                            "Cache-Control": "no-store",
                            "X-Beatwright-Format": mode,
                            "X-Beatwright-Sample": sample_ms,
                            "X-Beatwright-Build": build,
                            "X-Beatwright-Time": f"{numerator}/{denominator}",
                        },
                    )
                frame = ready.frames.get(time)
                if frame is None:
                    frame = owner.sample(time, stop=stop.is_set)
                    width, height = owner.canvas
                    frame = visible_timeline_frame(frame, width, height)
                    ready.frames[time] = frame
                    if len(ready.frames) > frame_cache_size:
                        ready.frames.popitem(last=False)
                else:
                    ready.frames.move_to_end(time)
                return {**frame, "build": build, "numerator": numerator, "denominator": denominator}
            finally:
                timeline_frame_slot.release()

        watcher = asyncio.create_task(watch_disconnect())
        try:
            return await activity.threaded(run, sample)
        finally:
            stop.set()
            if path_cancel is not None:
                path_cancel.cancel()
            watcher.cancel()
            with suppress(asyncio.CancelledError):
                await watcher

    @app.get("/api/shared-engine/identity", response_model=None)
    def shared_engine_identity() -> EngineIdentity:
        return run(engine_identity)

    @app.get("/api/shared-engine/wasm")
    def shared_engine_wasm() -> Response:
        bundle = run(engine_bundle)
        return Response(
            bundle.wasm,
            media_type="application/wasm",
            headers={"Cache-Control": "private, no-cache", "ETag": f'"{bundle.wasm_sha256}"'},
        )

    @app.get("/api/shared-engine/scene/{scene_digest}", response_model=None)
    def shared_engine_scene(scene_digest: str, build: str | None = None) -> JsonObject:
        if registry is None:
            raise HTTPException(409, "Shared-engine scenes require a captured code build")
        _, frame = resource_root(build)
        if not isinstance(frame, PublishedBuild):
            raise HTTPException(409, "Shared-engine scenes require a code build")
        for scene in frame.scenes().values():
            if (
                scene.get("digest") == scene_digest
                and scene.get("format") == "beatwright.draw_scene"
            ):
                return scene
        raise HTTPException(404, "Unknown shared-engine scene")

    def raster_preparation(
        build: str, width: int, height: int, css_width: float, css_height: float, dpr: float
    ) -> PreparedRasterScene:
        from beatwright.runtime.raster_adapter import EXPERIMENTAL_PROFILE, AdapterRefusal

        if registry is None:
            raise HTTPException(409, "Raster preparation requires a Python scene build")

        def published() -> PublishedBuild:
            _, frame = resource_root(build)
            if not isinstance(frame, PublishedBuild):
                raise HTTPException(409, "Raster preparation requires a code build")
            return frame

        try:
            return raster_cache.get(
                published,
                backing=(width, height),
                css=(css_width, css_height),
                dpr=dpr,
                profile=EXPERIMENTAL_PROFILE,
            )
        except AdapterRefusal as error:
            raise HTTPException(
                422, {"code": "raster_unsupported", "message": str(error)}
            ) from error

    @app.get("/api/shared-engine/raster-preparation")
    async def shared_raster_preparation(
        build: str,
        width: Annotated[int, Query(ge=1, le=4096)],
        height: Annotated[int, Query(ge=1, le=4096)],
        css_width: Annotated[float, Query(gt=0, le=16384)],
        css_height: Annotated[float, Query(gt=0, le=16384)],
        dpr: Annotated[float, Query(gt=0, le=16)],
    ) -> Response:
        from beatwright.runtime.raster_binding import preparation_wire

        def observe() -> Response:
            started = perf_counter()
            prepared = raster_preparation(build, width, height, css_width, css_height, dpr)
            prepare_ms = (perf_counter() - started) * 1000
            payload = {
                "profile": "beatwright.prepared_raster_preview_v1",
                "preparation": preparation_wire(prepared),
                "preparation_json": prepared.receipt_json.decode("utf-8"),
            }
            timing = f"prepare;dur={prepare_ms:.3f}"

            return Response(
                json.dumps(payload, allow_nan=False),
                media_type="application/json",
                headers={"Cache-Control": "no-store", "Server-Timing": timing},
            )

        return await activity.threaded(run, observe)

    @app.get("/api/shared-engine/raster-coverage")
    async def shared_raster_coverage(
        build: str,
        preparation: Annotated[str, Query(pattern="^[0-9a-f]{64}$")],
        source: Annotated[str, Query(pattern="^[0-9a-f]{64}$")],
        width: Annotated[int, Query(ge=1, le=4096)],
        height: Annotated[int, Query(ge=1, le=4096)],
        css_width: Annotated[float, Query(gt=0, le=16384)],
        css_height: Annotated[float, Query(gt=0, le=16384)],
        dpr: Annotated[float, Query(gt=0, le=16)],
    ) -> Response:
        from beatwright.runtime.raster_adapter import AdapterRefusal
        from beatwright.runtime.raster_binding import preparation_wire, prepared_coverage

        def observe() -> Response:
            prepared = raster_preparation(build, width, height, css_width, css_height, dpr)
            if prepared.identity != preparation:
                raise HTTPException(409, "Raster preparation identity changed")
            sources = preparation_wire(prepared).get("alpha_sources", ())
            if not any(item["sha256"] == source for item in sources):
                raise HTTPException(404, "Unknown prepared coverage source")
            try:
                coverage = prepared_coverage(prepared, source)
            except AdapterRefusal as error:
                raise HTTPException(
                    422, {"code": "raster_unsupported", "message": str(error)}
                ) from error
            # Keep the generation alive until this response finishes sending its coverage.
            return Response(
                coverage.data,
                media_type="application/octet-stream",
                headers={"Cache-Control": "no-store", "ETag": f'"{coverage.sha256}"'},
                background=BackgroundTask(lambda held: None, prepared),
            )

        return await activity.threaded(run, observe)

    @app.get("/api/shared-engine/raster-frame")
    async def shared_raster_frame(
        build: str,
        preparation: Annotated[str, Query(pattern="^[0-9a-f]{64}$")],
        width: Annotated[int, Query(ge=1, le=4096)],
        height: Annotated[int, Query(ge=1, le=4096)],
        css_width: Annotated[float, Query(gt=0, le=16384)],
        css_height: Annotated[float, Query(gt=0, le=16384)],
        dpr: Annotated[float, Query(gt=0, le=16)],
        # A 4096-bit integer has at most 1234 decimal digits. The exact parser
        # below checks the reduced rational, preserving existing unreduced pairs.
        numerator: Annotated[str, Query(pattern="^(0|-?[1-9][0-9]{0,1233})$")],
        denominator: Annotated[str, Query(pattern="^[1-9][0-9]{0,1233}$")],
        side: Annotated[str | None, Query(pattern="^(left|right)$")] = None,
    ) -> Response:
        from beatwright.runtime.raster_binding import request_command, sample_prepared

        def observe() -> Response:
            from beatwright.model.temporal import Side
            from beatwright.runtime.scene import DrawSceneError, _exact

            try:
                exact_time = _exact(f"{numerator}/{denominator}", "Raster frame time")
            except DrawSceneError as error:
                raise HTTPException(
                    422, {"code": "raster_query_invalid", "message": str(error)}
                ) from error
            started = perf_counter()
            prepared = raster_preparation(build, width, height, css_width, css_height, dpr)
            after_prepare = perf_counter()
            if prepared.identity != preparation:
                raise HTTPException(409, "Raster preparation identity changed")
            snapshot = sample_prepared(prepared, exact_time, side=Side(side) if side else None)
            after_sample = perf_counter()
            command = json.loads(request_command(snapshot))
            project_ms = (perf_counter() - after_sample) * 1000
            prepare_ms = (after_prepare - started) * 1000
            sample_ms = (after_sample - after_prepare) * 1000
            payload = {
                "profile": "beatwright.prepared_raster_preview_v1",
                "preparation": prepared.identity,
                "build_id": snapshot.build_id,
                "engine": json.loads(snapshot.engine_json),
                "snapshot_identity": snapshot.identity,
                "time": {"numerator": numerator, "denominator": denominator},
                "side": side,
                "request": command,
            }
            timing = f"prepare;dur={prepare_ms:.3f}, sample;dur={sample_ms:.3f}, project;dur={project_ms:.3f}"

            return Response(
                json.dumps(payload, allow_nan=False),
                media_type="application/json",
                headers={"Cache-Control": "no-store", "Server-Timing": timing},
            )

        return await activity.threaded(run, observe)

    def playback_image(digest: str) -> bytes:
        path = run(asset_path, directory, digest)
        with path.open("rb") as source:
            payload = source.read(32 * 1024 * 1024 + 1)
        if len(payload) > 32 * 1024 * 1024 or hashlib.sha256(payload).hexdigest() != digest:
            raise HTTPException(404, "Playback asset changed after verification")
        return payload

    @app.get("/api/playback/images/{digests}")
    def playback_images(digests: str) -> Response:
        """Serve up to 16 PNGs in request order within the batch byte limit."""
        if playback_ready is None:
            raise HTTPException(409, "No verified playback track")
        if not re.fullmatch(r"[0-9a-f]{64}(?:,[0-9a-f]{64}){0,15}", digests):
            raise HTTPException(400, "Expected 1 to 16 playback image hashes")
        images: list[bytes] = []
        total = 0
        for digest in digests.split(","):
            payload = playback_image(digest)
            total += len(payload)
            if total > _PLAYBACK_BATCH_BYTES:
                raise HTTPException(413, "Request these playback images individually")
            images.append(payload)
        return Response(
            b"".join(images),
            media_type="application/octet-stream",
            headers={
                "Cache-Control": "no-store",
                "X-Image-Sizes": ",".join(str(len(image)) for image in images),
            },
        )

    @app.get("/api/assets/{digest}")
    def asset(digest: str, generation: str | None = Query(None, alias="build")) -> Response:
        if playback_ready is not None:
            return Response(playback_image(digest), media_type="image/png")
        local, frame = resource_root(generation)
        path = run(asset_path, local, digest)
        if registry is not None:
            return held_file(path, frame)
        with path.open("rb") as source:
            payload = source.read(32 * 1024 * 1024 + 1)
        if len(payload) > 32 * 1024 * 1024 or hashlib.sha256(payload).hexdigest() != digest:
            raise HTTPException(404, "Timeline asset changed after verification")
        return Response(payload, media_type=mimetypes.guess_type(path)[0])

    @app.get("/api/media/audio")
    def audio(generation: str | None = Query(None, alias="build")) -> FileResponse:
        _frame: PublishedBuild | _PlaybackPreview | _TimelinePreview
        if playback_ready is not None:
            _frame = playback_ready
            path = _frame.audio
        elif timeline is not None:
            _frame = timeline_resource(generation)
            path = _frame.audio
        else:
            _, _frame = resource_root(generation)
            media = _frame.project.get("media")
            path = media.get("audio_path") if isinstance(media, dict) else None
        if not path or not Path(path).is_file():
            raise HTTPException(404, "Project audio is unavailable")
        return held_file(path, _frame)

    return app
