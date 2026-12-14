"""Serve the local lyric editor and its revisioned project writes."""

from __future__ import annotations

import mimetypes
import secrets
import sys
import threading
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, cast

from fastapi import Body, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse

from beatwright import alignment, web_files
from beatwright.lyrics.automatic import TimingSession
from beatwright.lyrics.state import WORD_FIELDS, lyrics_state, media_file
from beatwright.model import JsonObject
from beatwright.preview.local_access import LocalAccessMiddleware
from beatwright.project import (
    ConflictError,
    add_track,
    add_word,
    import_lyrics_text,
    import_timing_bytes,
    insert_cue,
    insert_lyric_line,
    load_project,
    merge_selection,
    move_track,
    move_words,
    patch_track,
    patch_word,
    redo,
    remove_track,
    remove_words,
    split_word,
    undo,
)
from beatwright.project.clock import SNAP_DIVISORS
from beatwright.project.cue_time import project_clock
from beatwright.project.retiming import AlignPassage, TimingDraft, apply_draft, propose

_CSP = (
    "default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; style-src 'self'; "
    "img-src 'self' data: blob:; media-src 'self' blob:; connect-src 'self'; "
    "object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
)

_WEB = Path(__file__).resolve().parent / "web"
_FILES = web_files.lyrics_files()
_WORD_FIELDS = frozenset(WORD_FIELDS) - {"id"}
_MAX_TIME_MS = 86_400_000
_MAX_TEXT = 1024
_MAX_IMPORT_BYTES = 1024 * 1024
_MAX_SELECTION = 2000


def _field(payload: dict[str, object], name: str) -> object:
    if name not in payload:
        raise ValueError(f"Missing field {name}")
    return payload[name]


def _text(payload: dict[str, object], name: str, *, maximum: int = 4096) -> str:
    value = _field(payload, name)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be non-empty text")
    if len(value) > maximum:
        raise ValueError(f"{name} is too long")
    return value


def _integer(
    payload: dict[str, object],
    name: str,
    *,
    minimum: int = -_MAX_TIME_MS,
    maximum: int = _MAX_TIME_MS,
) -> int:
    value = _field(payload, name)
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"{name} must be an integer in {minimum}..{maximum}")
    return value


def _destination(payload: dict[str, object]) -> str | None:
    return None if _field(payload, "track_id") is None else _text(payload, "track_id", maximum=256)


def _grid(payload: dict[str, object]) -> int | None:
    return _integer(payload, "divisor", minimum=1) if "divisor" in payload else None


def _revision(payload: dict[str, object]) -> int:
    value = _field(payload, "revision")
    if type(value) is not int or value < 0:
        raise ValueError("revision must be a non-negative integer")
    return value


def _string_list(payload: dict[str, object], name: str) -> list[str]:
    value = _field(payload, name)
    if (
        not isinstance(value, list)
        or not value
        or len(value) > _MAX_SELECTION
        or any(not isinstance(item, str) or not item for item in value)
        or len(set(value)) != len(value)
    ):
        raise ValueError(f"{name} must be distinct non-empty IDs")
    return value


TOKEN_COOKIE = "beatwright_editor"


def create_app(
    directory: Path,
    *,
    token: str | None = None,
    align: AlignPassage | None = None,
    automatic: bool = False,
) -> FastAPI:
    """Serve the lyric editor, requiring a per-run token when one is given."""
    directory = directory.resolve()
    if not (directory / "project.json").is_file():
        raise ValueError(f"Not a Beatwright project: {directory}")
    load_project(directory)

    session = TimingSession(directory)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            session.close()

    app = FastAPI(title="Beatwright Lyrics", openapi_url=None, lifespan=lifespan)
    app.add_middleware(LocalAccessMiddleware)

    @app.middleware("http")
    async def require_token(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        # Browsers share cookies across ports. Keep concurrent projects signed in.
        server = request.scope.get("server")
        cookie = f"{TOKEN_COOKIE}_{server[1]}" if server else TOKEN_COOKIE
        if token is not None:
            supplied = request.query_params.get("token") or request.cookies.get(cookie)
            if supplied != token:
                return JSONResponse(
                    {
                        "code": "forbidden",
                        "message": "Open the address printed by the lyrics command",
                    },
                    status_code=403,
                )
        response = await call_next(request)
        if token is not None and request.query_params.get("token") == token:
            response.set_cookie(cookie, token, httponly=True, samesite="strict", path="/")
        return response

    def editor_state() -> JsonObject:
        result = lyrics_state(directory)
        if automatic:
            result["project"]["auto_timing"] = True
        if align is not None or automatic:
            result["project"]["retiming"] = True
        return result

    def write(operation: Callable[[], JsonObject]) -> Response:
        try:
            result = operation()
        except ConflictError as error:
            current, _ = load_project(directory)
            return JSONResponse(
                {"code": "stale_revision", "message": str(error), "revision": current["revision"]},
                status_code=409,
            )
        except OSError as error:
            print(f"Lyric editor write failed: {error}", file=sys.stderr, flush=True)
            return JSONResponse(
                {"code": "write_failed", "message": "The project could not be written"},
                status_code=500,
            )
        except (ValueError, KeyError, TypeError, RuntimeError) as error:
            return JSONResponse({"code": "invalid_request", "message": str(error)}, status_code=400)
        state = editor_state()
        detail = {key: value for key, value in result.items() if key not in {"revision", "issues"}}
        return JSONResponse(
            {"state": state, "detail": detail},
            headers={"ETag": _etag(state), "Cache-Control": "no-store"},
        )

    def invalid(error: ValueError) -> HTTPException:
        return HTTPException(400, str(error))

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(_WEB / "lyrics.html", headers={"Cache-Control": "no-cache"})

    @app.get("/lyrics/{name:path}")
    def page_asset(name: str) -> Response:
        if name not in _FILES:
            raise HTTPException(404)
        path = _WEB / name
        if not path.is_file():
            path = web_files.SHARED_ROOT / name
        return FileResponse(path, headers={"Cache-Control": "no-cache"})

    @app.get("/api/lyrics-state")
    def state(request: Request) -> Response:
        data = editor_state()
        tag = _etag(data)
        headers = {"ETag": tag, "Cache-Control": "no-cache"}
        if request.headers.get("if-none-match") == tag:
            return Response(status_code=304, headers=headers)
        return JSONResponse(data, headers=headers)

    @app.get("/api/snap")
    def snap(
        time_ms: Annotated[int, Query(ge=-_MAX_TIME_MS, le=_MAX_TIME_MS)],
        divisor: Annotated[int, Query(ge=1, le=16)] = 2,
        mode: Annotated[str, Query(pattern="^(nearest|forward|backward|steps)$")] = "nearest",
        count: Annotated[int, Query(ge=-128, le=128)] = 1,
    ) -> JsonObject:
        if divisor not in SNAP_DIVISORS:
            raise HTTPException(400, "Supported divisors are 1, 2, 3, 4, 6, 8, 12, 16")
        project, _ = load_project(directory)
        clock = project_clock(project)
        try:
            if mode == "nearest":
                snapped = clock.snap(time_ms, divisor)
            elif mode == "forward":
                snapped = clock.step(time_ms, 1, divisor)
            elif mode == "backward":
                snapped = clock.step(time_ms, -1, divisor)
            else:
                snapped = clock.steps(time_ms, count, divisor)
        except ValueError as error:
            raise invalid(error) from error
        return {"time_ms": snapped}

    @app.get("/api/media/audio")
    def audio() -> FileResponse:
        project, _ = load_project(directory)
        path = media_file(project, directory, "audio_path")
        if path is None:
            raise HTTPException(404, "Project audio is unavailable")
        return FileResponse(
            path,
            media_type=mimetypes.guess_type(path)[0],
            headers={"Cache-Control": "no-cache"},
        )

    @app.get("/api/media/background")
    def background() -> FileResponse:
        project, _ = load_project(directory)
        path = media_file(project, directory, "background_path")
        if path is None:
            raise HTTPException(404, "Project background is unavailable")
        return FileResponse(
            path,
            media_type=mimetypes.guess_type(path)[0],
            headers={"Cache-Control": "no-cache"},
        )

    if automatic:

        @app.get("/api/alignment/status")
        def alignment_status(language: str) -> Response:
            try:
                return JSONResponse(
                    alignment.status(language), headers={"Cache-Control": "no-store"}
                )
            except ValueError as error:
                raise invalid(error) from error

        @app.post("/api/alignment/start")
        def alignment_start(payload: Annotated[dict[str, object], Body()]) -> Response:
            try:
                if set(payload) - {"revision", "text", "language", "divisor", "install", "job"}:
                    raise ValueError("Unknown automatic timing option")
                consent = payload.get("install", False)
                if type(consent) is not bool:
                    raise ValueError("Confirm downloads before setup.")
                token = session.start(
                    _revision(payload),
                    _text(payload, "text", maximum=5000),
                    _text(payload, "language", maximum=5),
                    _grid(payload),
                    consent,
                    _text(payload, "job", maximum=32) if "job" in payload else None,
                )
                return JSONResponse({"job": token})
            except ConflictError as error:
                raise HTTPException(409, str(error)) from error
            except ValueError as error:
                raise invalid(error) from error

        @app.get("/api/alignment/jobs/{job}")
        def alignment_poll(job: str) -> Response:
            try:
                return JSONResponse(session.poll(job), headers={"Cache-Control": "no-store"})
            except ValueError as error:
                raise invalid(error) from error

        @app.post("/api/alignment/cancel")
        def alignment_cancel(payload: Annotated[dict[str, object], Body()]) -> Response:
            try:
                session.cancel(_text(payload, "job", maximum=64))
                return JSONResponse({"cancelled": True})
            except ValueError as error:
                raise invalid(error) from error

        @app.post("/api/alignment/apply")
        def alignment_apply(payload: Annotated[dict[str, object], Body()]) -> Response:
            return write(
                lambda: session.apply(
                    _text(payload, "job", maximum=64),
                    _revision(payload),
                    _destination(payload) if "track_id" in payload else None,
                )
            )

    if align is not None or automatic:
        busy = threading.Lock()
        latest: tuple[str, TimingDraft] | None = None

        @app.post("/api/retime/preview")
        def preview_passage(payload: Annotated[dict[str, object], Body()]) -> Response:
            nonlocal latest
            if not busy.acquire(blocking=False):
                raise HTTPException(409, "A passage is already being timed. Try again shortly.")
            try:
                ids = _string_list(payload, "phrase_ids")
                provider = (
                    align
                    if align is not None
                    else alignment.passage(directory, ids[0], alignment.Task())
                )
                draft = propose(
                    directory,
                    _revision(payload),
                    ids,
                    _integer(payload, "start_ms", minimum=0),
                    _integer(payload, "end_ms", minimum=1),
                    _text(payload, "text", maximum=5000),
                    provider,
                    divisor=_grid(payload),
                )
                key = secrets.token_hex(16)
                latest = (key, draft)
                return JSONResponse(
                    {
                        "draft": key,
                        "phrases": [
                            [
                                {k: word[k] for k in ("text", "onset_ms", "release_ms")}
                                for word in row["words"]
                            ]
                            for row in draft.phrases
                        ],
                    },
                    headers={"Cache-Control": "no-store"},
                )
            except ConflictError as error:
                raise HTTPException(409, str(error)) from error
            except (ValueError, RuntimeError) as error:
                raise HTTPException(400, str(error)) from error
            except (OSError, KeyError, TypeError) as error:
                raise HTTPException(
                    400, "Could not time these lines. Check the recording and text."
                ) from error
            finally:
                busy.release()

        @app.post("/api/retime/apply")
        def apply_passage(payload: Annotated[dict[str, object], Body()]) -> Response:
            def accept() -> JsonObject:
                current = latest
                if current is None or current[0] != _text(payload, "draft", maximum=64):
                    raise ValueError("This preview expired. Preview the passage again.")
                return apply_draft(directory, _revision(payload), current[1])

            return write(accept)

    @app.post("/api/import-timing")
    def import_timing(payload: Annotated[dict[str, object], Body()]) -> Response:
        try:
            revision = _revision(payload)
            track_id = _destination(payload)
            raw = _text(payload, "text", maximum=_MAX_IMPORT_BYTES).encode("utf-8")
        except ValueError as error:
            raise invalid(error) from error
        return write(
            lambda: import_timing_bytes(
                directory,
                revision,
                track_id,
                raw,
                source_name="browser timing import",
                divisor=_grid(payload),
                local_only=True,
            )
        )

    @app.post("/api/import-lyrics")
    def import_lyrics(payload: Annotated[dict[str, object], Body()]) -> Response:
        try:
            revision = _revision(payload)
            track_id = _destination(payload)
            text = _text(payload, "text", maximum=_MAX_IMPORT_BYTES)
            if len(text.encode("utf-8")) > _MAX_IMPORT_BYTES:
                raise ValueError("Lyric import exceeds 1 MiB")
            anchor_ms = _integer(payload, "anchor_ms")
            split_mode = payload.get("split_mode", "whitespace")
            if not isinstance(split_mode, str) or split_mode not in {"whitespace", "character"}:
                raise ValueError("Split mode must be whitespace or character")
        except ValueError as error:
            raise invalid(error) from error
        return write(
            lambda: import_lyrics_text(
                directory,
                revision,
                track_id,
                text,
                anchor_ms,
                "browser import",
                split_mode=split_mode,
            )
        )

    @app.patch("/api/words/{word_id}")
    def patch_word_route(word_id: str, payload: Annotated[dict[str, object], Body()]) -> Response:
        try:
            revision = _revision(payload)
            changes = payload.get("changes")
            if not isinstance(changes, dict) or not changes:
                raise ValueError("changes must be a non-empty object")
            unknown = set(changes) - _WORD_FIELDS
            if unknown:
                raise ValueError(f"Unsupported word field {sorted(unknown)[0]}")
            if "text" in changes:
                text = changes["text"]
                if not isinstance(text, str) or not text.strip() or len(text) > _MAX_TEXT:
                    raise ValueError("Word text must be 1-1024 characters")
            for key in ("onset_ms", "release_ms"):
                if key in changes:
                    _integer(changes, key)
            for key in ("lead_in_ms", "lead_out_ms", "fade_in_ms", "fade_out_ms"):
                if key in changes:
                    _integer(changes, key, minimum=0)
            if "review_status" in changes and changes["review_status"] not in {
                "proposed",
                "reviewed",
            }:
                raise ValueError("Unknown review status")
        except ValueError as error:
            raise invalid(error) from error
        return write(lambda: patch_word(directory, revision, word_id, cast("JsonObject", changes)))

    @app.post("/api/words/move")
    def move_route(payload: Annotated[dict[str, object], Body()]) -> Response:
        try:
            revision = _revision(payload)
            word_ids = _string_list(payload, "word_ids")
            delta_ms = _integer(payload, "delta_ms", minimum=-_MAX_TIME_MS)
        except ValueError as error:
            raise invalid(error) from error
        return write(
            lambda: move_words(directory, revision, word_ids, delta_ms, divisor=_grid(payload))
        )

    @app.post("/api/lines")
    def line_route(payload: Annotated[dict[str, object], Body()]) -> Response:
        return write(
            lambda: insert_lyric_line(
                directory,
                _revision(payload),
                _destination(payload),
                _text(payload, "text", maximum=_MAX_TEXT),
                _integer(payload, "start_ms", minimum=0),
                split_mode=_text(payload, "split_mode"),
                divisor=_grid(payload),
            )
        )

    @app.post("/api/words/insert")
    def insert_route(payload: Annotated[dict[str, object], Body()]) -> Response:
        return write(
            lambda: insert_cue(
                directory,
                _revision(payload),
                _text(payload, "word_id", maximum=256),
                _text(payload, "text", maximum=_MAX_TEXT),
                _text(payload, "position"),
                divisor=_grid(payload),
            )
        )

    @app.post("/api/words")
    def add_route(payload: Annotated[dict[str, object], Body()]) -> Response:
        try:
            revision = _revision(payload)
            phrase_id = _text(payload, "phrase_id", maximum=256)
            text = _text(payload, "text", maximum=_MAX_TEXT)
            onset_ms = _integer(payload, "onset_ms")
            release_ms = _integer(payload, "release_ms")
            after_id = payload.get("after_id")
            if after_id is not None and (not isinstance(after_id, str) or not after_id):
                raise ValueError("after_id must be a word ID")
        except ValueError as error:
            raise invalid(error) from error
        return write(
            lambda: add_word(directory, revision, phrase_id, text, onset_ms, release_ms, after_id)
        )

    @app.delete("/api/words/{word_id}")
    def remove_route(word_id: str, revision: Annotated[int, Query(ge=0)]) -> Response:
        return write(lambda: remove_words(directory, revision, [word_id], remove_empty_lines=True))

    @app.post("/api/words/remove")
    def remove_words_route(payload: Annotated[dict[str, object], Body()]) -> Response:
        try:
            revision = _revision(payload)
            word_ids = _string_list(payload, "word_ids")
        except ValueError as error:
            raise invalid(error) from error
        return write(lambda: remove_words(directory, revision, word_ids, remove_empty_lines=True))

    @app.post("/api/words/{word_id}/split")
    def split_route(word_id: str, payload: Annotated[dict[str, object], Body()]) -> Response:
        try:
            revision = _revision(payload)
            split_ms = _integer(payload, "split_ms")
            first_text = _text(payload, "first_text", maximum=_MAX_TEXT)
            second_text = _text(payload, "second_text", maximum=_MAX_TEXT)
        except ValueError as error:
            raise invalid(error) from error
        return write(
            lambda: split_word(directory, revision, word_id, split_ms, first_text, second_text)
        )

    @app.post("/api/words/merge")
    def merge_route(payload: Annotated[dict[str, object], Body()]) -> Response:
        try:
            revision = _revision(payload)
            if "word_ids" in payload:
                if "first_id" in payload or "second_id" in payload:
                    raise ValueError("Supply either word_ids or a pair of cue IDs")
                ids = _string_list(payload, "word_ids")
            else:
                ids = [
                    _text(payload, "first_id", maximum=256),
                    _text(payload, "second_id", maximum=256),
                ]
            text = payload.get("text")
            if text is not None and (not isinstance(text, str) or len(text) > _MAX_TEXT):
                raise ValueError("Merged text must be at most 1024 characters")
            merged = text if isinstance(text, str) else None
        except ValueError as error:
            raise invalid(error) from error
        return write(lambda: merge_selection(directory, revision, ids, merged))

    @app.post("/api/tracks")
    def add_track_route(payload: Annotated[dict[str, object], Body()]) -> Response:
        language = payload.get("language")
        if language is not None and (not isinstance(language, str) or len(language) > 16):
            raise HTTPException(400, "language must be at most 16 characters")
        return write(
            lambda: add_track(
                directory,
                _revision(payload),
                _text(payload, "name", maximum=80),
                language=language,
                role=_text(payload, "role") if "role" in payload else "lead",
            )
        )

    @app.patch("/api/tracks/{track_id}")
    def patch_track_route(track_id: str, payload: Annotated[dict[str, object], Body()]) -> Response:
        changes = payload.get("changes")
        if not isinstance(changes, dict) or not changes:
            raise HTTPException(400, "Supply track changes")
        return write(lambda: patch_track(directory, _revision(payload), track_id, changes))

    @app.post("/api/tracks/{track_id}/move")
    def move_track_route(track_id: str, payload: Annotated[dict[str, object], Body()]) -> Response:
        if "index" in payload and "direction" in payload:
            raise HTTPException(400, "Supply either index or direction")
        return write(
            lambda: move_track(
                directory,
                _revision(payload),
                track_id,
                _integer(payload, "index", minimum=0)
                if "index" in payload
                else _text(payload, "direction"),
            )
        )

    @app.delete("/api/tracks/{track_id}")
    def remove_track_route(
        track_id: str, payload: Annotated[dict[str, object], Body()]
    ) -> Response:
        confirmed = payload.get("remove_phrases", False)
        if type(confirmed) is not bool:
            raise HTTPException(400, "Confirm removal with a boolean")
        return write(lambda: remove_track(directory, _revision(payload), track_id, confirmed))

    @app.post("/api/history/undo")
    def undo_route(payload: Annotated[dict[str, object], Body()]) -> Response:
        try:
            revision = _revision(payload)
        except ValueError as error:
            raise invalid(error) from error
        return write(lambda: undo(directory, revision))

    @app.post("/api/history/redo")
    def redo_route(payload: Annotated[dict[str, object], Body()]) -> Response:
        try:
            revision = _revision(payload)
        except ValueError as error:
            raise invalid(error) from error
        return write(lambda: redo(directory, revision))

    @app.middleware("http")
    async def editor_headers(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = _CSP
        return response

    return app


def _etag(state: JsonObject) -> str:
    project = state["project"]
    if not isinstance(project, dict):
        return '"rev-0"'
    media = project.get("media")
    media = media if isinstance(media, dict) else {}
    audio = media.get("audio_key") or 0
    background = int(bool(media.get("background")))
    timeline = project.get("timeline")
    suffix = "-stale" if isinstance(timeline, dict) and timeline.get("stale") else ""
    return f'"rev-{project["revision"]}-{audio}-{background}{suffix}"'
