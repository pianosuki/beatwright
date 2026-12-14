"""Keep recent timing drafts in memory while running one worker at a time."""

from __future__ import annotations

import re
import secrets
import threading
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Self

import beatwright.alignment as alignment
from beatwright.model import JsonObject
from beatwright.project import ConflictError, load_project


@dataclass
class _Job:
    token: str
    stop: threading.Event = field(default_factory=threading.Event)
    state: str = "running"
    message: str = "Checking the recording"
    draft: alignment.Draft | None = None


class TimingSession:
    """Discard uncommitted results on cancellation or server shutdown."""

    def __init__(self: Self, directory: Path) -> None:
        self.directory = directory
        self._lock = threading.Lock()
        self._jobs: dict[str, _Job] = {}
        self._cancelled: deque[str] = deque(maxlen=32)
        self._thread: threading.Thread | None = None

    def close(self: Self) -> None:
        """Ask the worker to stop and reap its subprocess."""
        with self._lock:
            for job in self._jobs.values():
                job.stop.set()
            thread = self._thread
        if thread:
            thread.join()

    def _get(self: Self, token: str) -> _Job:
        if token not in self._jobs:
            raise ValueError("The timing draft expired. Start again.")
        return self._jobs[token]

    def start(
        self: Self,
        revision: int,
        text: str,
        language: str,
        grid: int | None,
        install: bool,
        token: str | None = None,
    ) -> str:
        """Start one local job. No project writes occur until apply."""
        if load_project(self.directory)[0]["revision"] != revision:
            raise ConflictError("The project changed. Reload the lyrics.")
        if token is not None and not re.fullmatch("[0-9a-f]{32}", token):
            raise ValueError("Use a fresh 32-character hexadecimal job ID.")
        job = _Job(token or secrets.token_hex(16))

        def progress(message: str) -> None:
            with self._lock:
                job.message = message

        def run() -> None:
            draft = None
            try:
                draft = alignment.align(
                    self.directory,
                    revision,
                    text,
                    language,
                    divisor=grid,
                    install=install,
                    local_only=True,
                    task=alignment.Task(progress, job.stop),
                )
                message = "Draft ready."
            except (ValueError, OSError, RuntimeError) as error:
                message = str(error)
            except Exception:
                message = "Could not time this recording. Check the audio and model setup."
            with self._lock:
                if job.stop.is_set():
                    job.state = "cancelled"
                    job.message = "Timing cancelled."
                else:
                    job.message = message
                    job.draft = draft
                    job.state = "ready" if draft else "error"

        with self._lock:
            if job.token in self._jobs or job.token in self._cancelled:
                raise ConflictError("This job ID has already been used. Start again.")
            if any(item.state == "running" for item in self._jobs.values()):
                raise ConflictError("Another timing job is running. Wait for it to finish.")
            # Opening a second tab must not discard the first tab's draft.
            if len(self._jobs) >= 8:
                oldest = next(
                    (key for key, item in self._jobs.items() if not item.draft),
                    next(iter(self._jobs)),
                )
                del self._jobs[oldest]
            self._jobs[job.token] = job
            self._thread = threading.Thread(target=run, name="beatwright-alignment")
            self._thread.start()
        return job.token

    def poll(self: Self, token: str) -> JsonObject:
        """Report progress without returning audio paths or lyric text."""
        with self._lock:
            job = self._jobs.get(token)
            if job is None:
                return {"state": "error", "message": "This draft expired. Start again."}
            return {
                "state": job.state,
                "message": job.message,
                **(job.draft.summary() if job.draft else {}),
            }

    def cancel(self: Self, token: str) -> None:
        """Stop processing or discard a finished draft."""
        with self._lock:
            # A tab can close before its start request reaches the server.
            self._cancelled.append(token)
            job = self._jobs.get(token)
            if job is None:
                return
            job.stop.set()
            job.draft = None
            if job.state != "running":
                job.state = "cancelled"
                job.message = "Timing cancelled."
                return
            thread = self._thread
        # Joining under the lock would block the worker's final progress update.
        if thread:
            thread.join()

    def apply(self: Self, token: str, revision: int, track_id: str | None = None) -> JsonObject:
        """Commit only the reviewed result and reject a stale revision."""
        with self._lock:
            job = self._get(token)
            if job.draft is None or job.state != "ready":
                raise ValueError("No draft is ready to apply.")
            if job.draft.revision != revision:
                raise ConflictError("The project changed. Time the lyrics again.")
            result = job.draft.apply(track_id=track_id, local_only=True)
            del self._jobs[token]
            return result
