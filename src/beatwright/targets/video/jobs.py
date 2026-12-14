"""Durable video jobs shared by Studio and local clients."""

from __future__ import annotations

import json
import os
import re
import threading
import uuid
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Self, cast

from beatwright.model import JsonObject
from beatwright.project import load_project
from beatwright.targets.delivery import validate_output
from beatwright.targets.video.export import ExportCanceled, Progress, VideoProfile, build_video

ACTIVE = {"working", "canceling"}


class ExportBusy(RuntimeError):
    """Another worker holds the project's video export lease."""

    pass


def _now() -> str:
    return datetime.now(UTC).isoformat()


class _Lease:
    def __init__(self: Self, path: Path) -> None:
        self.handle = path.open("a+b")
        try:
            if os.name == "nt":
                import msvcrt

                if path.stat().st_size == 0:
                    self.handle.write(b"0")
                    self.handle.flush()
                self.handle.seek(0)
                msvcrt.locking(self.handle.fileno(), msvcrt.LK_NBLCK, 1)  # type: ignore[attr-defined]
            else:
                import fcntl

                fcntl.flock(self.handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            self.handle.close()
            raise ExportBusy("A video export is already running") from error

    def close(self: Self) -> None:
        self.handle.close()


class VideoJobs:
    """Coordinate one active video export and persist its progress."""

    def __init__(self: Self, directory: Path) -> None:
        self.directory = directory.resolve()
        load_project(self.directory)
        self.root = self.directory / ".jobs" / "video"
        self.mutex = threading.RLock()
        self.thread: threading.Thread | None = None
        self.active_id: str | None = None
        self.done = threading.Event()
        self.done.set()

    def _lease(self: Self) -> _Lease:
        self.root.mkdir(parents=True, exist_ok=True)
        return _Lease(self.root / ".lock")

    def _path(self: Self, job_id: str) -> Path:
        if not re.fullmatch(r"[0-9a-f]{32}", job_id):
            raise FileNotFoundError("Unknown video export job")
        return self.root / f"{job_id}.json"

    def _save(self: Self, record: JsonObject) -> None:
        path = self._path(record["id"])
        temporary = path.with_suffix(".tmp")
        record["updated_at"] = _now()
        with temporary.open("w", encoding="utf-8") as handle:
            json.dump(record, handle, ensure_ascii=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)

    def _recover(self: Self) -> None:
        # Only a lease holder can declare that the previous worker has stopped.
        for path in self.root.glob("*.json"):
            record = json.loads(path.read_text(encoding="utf-8"))
            if record["status"] in ACTIVE:
                record.update(
                    status="interrupted",
                    message="Export interrupted. Retry to reuse checked frames.",
                )
                self._save(record)

    def _recover_idle(self: Self) -> None:
        try:
            lease = self._lease()
        except ExportBusy:
            return
        try:
            self._recover()
        finally:
            lease.close()

    def _read(self: Self, job_id: str) -> JsonObject:
        path = self._path(job_id)
        if not path.is_file():
            raise FileNotFoundError("Unknown video export job")
        record = cast(JsonObject, json.loads(path.read_text(encoding="utf-8")))
        if record["status"] == "working" and path.with_suffix(".cancel").exists():
            record.update(status="canceling", message="Stopping video export…")
        return record

    def inspect(self: Self, job_id: str) -> JsonObject:
        """Read the persisted state of one job."""
        with self.mutex:
            self._recover_idle()
            return self._read(job_id)

    def list(self: Self, limit: int = 100) -> list[JsonObject]:
        """Return the most recent job records up to the requested limit."""
        with self.mutex:
            self._recover_idle()
            records = [self._read(path.stem) for path in self.root.glob("*.json")]
            records.sort(key=lambda record: record["created_at"], reverse=True)
            return records[:limit]

    def cancel(self: Self, job_id: str) -> JsonObject:
        """Request cancellation and return the resulting job state."""
        with self.mutex:
            record = self.inspect(job_id)
            if record["status"] in ACTIVE:
                self._path(job_id).with_suffix(".cancel").touch()
            return self.inspect(job_id)

    def start(
        self: Self,
        output: Path,
        profile: VideoProfile,
        *,
        timeline: tuple[Path, str] | None = None,
        progress: Progress | None = None,
        start_ms: int | None = None,
        end_ms: int | None = None,
        draft: bool = False,
    ) -> JsonObject:
        """Reserve the export lease and start a background worker."""
        with self.mutex:
            project, _ = load_project(self.directory)
            output = output.resolve()
            validate_output(self.directory, output, project, "video")
            lease = self._lease()
            try:
                self._recover()
                job_id = uuid.uuid4().hex
                record = {
                    "schema_version": 1,
                    "id": job_id,
                    "status": "working",
                    "phase": "starting",
                    "current": 0,
                    "total": 0,
                    "message": "Starting video export",
                    "created_at": _now(),
                    "output": str(output),
                    "profile": asdict(profile),
                }
                if timeline is not None:
                    record["timeline"] = {
                        "directory": str(timeline[0].resolve()),
                        "manifest_sha256": timeline[1],
                    }
                self._save(record)
                initial = dict(record)
                cancel_path = self._path(job_id).with_suffix(".cancel")
                done = threading.Event()

                def report(update: JsonObject) -> None:
                    with self.mutex:
                        record.update(update)
                        self._save(record)
                    if progress is not None:
                        progress(update)

                def worker() -> None:
                    try:
                        extra: dict[str, Any] = {
                            "start_ms": start_ms,
                            "end_ms": end_ms,
                            "draft": draft,
                        }
                        if timeline is not None:
                            extra["timeline"] = timeline
                        result = build_video(
                            self.directory,
                            output,
                            profile,
                            report,
                            cancel_path.exists,
                            **extra,
                        )
                        record.update(status="completed", result=result)
                    except ExportCanceled:
                        record.update(status="canceled", message="Export canceled.")
                    except Exception as error:
                        record.update(
                            status="failed", error=str(error), message="Video export failed"
                        )
                    finally:
                        try:
                            with self.mutex:
                                self._save(record)
                        finally:
                            lease.close()
                            done.set()

                self.thread = threading.Thread(target=worker, name=f"video-{job_id}", daemon=True)
                self.active_id = job_id
                self.done = done
                self.thread.start()
                return initial
            except BaseException:
                lease.close()
                raise

    def run(
        self: Self,
        output: Path,
        profile: VideoProfile,
        *,
        timeline: tuple[Path, str] | None = None,
        progress: Progress | None = None,
        start_ms: int | None = None,
        end_ms: int | None = None,
        draft: bool = False,
    ) -> JsonObject:
        """Render in the calling thread and return the completed output receipt."""
        with self.mutex:
            record = self.start(
                output,
                profile,
                timeline=timeline,
                progress=progress,
                start_ms=start_ms,
                end_ms=end_ms,
                draft=draft,
            )
            done = self.done
        try:
            done.wait()
        except KeyboardInterrupt:
            self.cancel(record["id"])
            done.wait()
            raise
        record = self.inspect(record["id"])
        if record["status"] == "completed":
            return cast(JsonObject, record["result"])
        if record["status"] == "canceled":
            raise ExportCanceled("Video export canceled")
        raise RuntimeError(record.get("error", record["message"]))

    def busy(self: Self) -> bool:
        """Report whether an export worker still owns active work."""
        with self.mutex:
            return not self.done.is_set() or bool(self.thread and self.thread.is_alive())

    def shutdown(self: Self) -> None:
        """Request cancellation and wait for active work to finish."""
        with self.mutex:
            done = self.done
            if not done.is_set() and self.active_id:
                self.cancel(self.active_id)
        done.wait()
