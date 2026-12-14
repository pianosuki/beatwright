from __future__ import annotations

import json
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from pytest import MonkeyPatch

from beatwright.model import JsonObject
from beatwright.project import init_project
from beatwright.targets.video.export import ExportCanceled, Progress, VideoProfile
from beatwright.targets.video.jobs import ExportBusy, VideoJobs

pytestmark = pytest.mark.integration


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    init_project(root, "Jobs")
    return root


@pytest.fixture
def slow_export(monkeypatch: MonkeyPatch) -> Iterator[tuple[threading.Event, threading.Event]]:
    started = threading.Event()
    release = threading.Event()

    def build(
        directory: Path,
        output: Path,
        profile: VideoProfile,
        progress: Progress,
        cancel: Callable[[], bool],
        **options: object,
    ) -> JsonObject:
        progress({"phase": "render", "current": 1, "total": 50, "message": "Rendering"})
        started.set()
        while not release.wait(0.01):
            if cancel():
                raise ExportCanceled()
        return {"output": str(output / "video.mp4")}

    monkeypatch.setattr("beatwright.targets.video.jobs.build_video", build)
    yield started, release
    release.set()


def test_jobs_persist_progress_cancel_across_clients_and_release_lease(
    project: Path, slow_export: tuple[threading.Event, threading.Event]
) -> None:
    started, release = slow_export
    owner = VideoJobs(project)
    other = VideoJobs(project)
    initial = owner.start(project / "build" / "video", VideoProfile())
    try:
        assert started.wait(2)
        saved = other.inspect(initial["id"])
        assert saved["status"] == "working"
        assert saved["current"] == 1
        assert saved["profile"]["fps"] == 30
        with pytest.raises(ExportBusy):
            other.start(project / "build" / "video", VideoProfile())
        assert other.cancel(initial["id"])["status"] in {"canceling", "canceled"}
        assert owner.done.wait(2)
        assert VideoJobs(project).inspect(initial["id"])["status"] == "canceled"
        assert other.cancel(initial["id"])["status"] == "canceled"
        release.set()
        result = other.run(project / "build" / "video", VideoProfile())
        assert result["output"].endswith("video.mp4")
        records = VideoJobs(project).list()
        assert [record["status"] for record in records] == ["completed", "canceled"]
    finally:
        release.set()
        owner.shutdown()
        other.shutdown()


def test_restart_recovers_only_after_external_worker_releases_lease(project: Path) -> None:
    jobs = VideoJobs(project)
    job_id = "a" * 32
    jobs.root.mkdir(parents=True)
    record = {
        "id": job_id,
        "status": "working",
        "created_at": "2026-10-12T00:00:00+00:00",
        "phase": "encode",
        "current": 17,
        "total": 30,
        "message": "Encoding",
    }
    (jobs.root / f"{job_id}.json").write_text(json.dumps(record))
    code = (
        "import sys,time; from pathlib import Path; "
        "from beatwright.targets.video.jobs import _Lease; "
        "lease=_Lease(Path(sys.argv[1])); print('locked',flush=True); time.sleep(30)"
    )
    process = subprocess.Popen(
        [sys.executable, "-c", code, str(jobs.root / ".lock")], stdout=subprocess.PIPE, text=True
    )
    try:
        assert process.stdout.readline().strip() == "locked"
        assert jobs.inspect(job_id)["status"] == "working"
        with pytest.raises(ExportBusy):
            jobs.start(project / "build" / "video", VideoProfile())
    finally:
        process.kill()
        process.wait(timeout=5)
        process.stdout.close()
    recovered = VideoJobs(project).inspect(job_id)
    assert recovered["status"] == "interrupted"
    assert recovered["current"] == 17
    assert json.loads((jobs.root / f"{job_id}.json").read_text())["status"] == "interrupted"


def test_job_failure_is_durable_and_does_not_block_retry(
    project: Path, monkeypatch: MonkeyPatch
) -> None:
    def fail(*args: object, **options: object) -> None:
        raise ValueError("Missing audio")

    monkeypatch.setattr("beatwright.targets.video.jobs.build_video", fail)
    jobs = VideoJobs(project)
    with pytest.raises(RuntimeError, match="Missing audio"):
        jobs.run(project / "build" / "video", VideoProfile())
    record = VideoJobs(project).list()[0]
    assert record["status"] == "failed"
    assert record["error"] == "Missing audio"
    assert jobs.cancel(record["id"])["status"] == "failed"
    for bad_id in ("../project", "z" * 32, "b" * 32):
        with pytest.raises(FileNotFoundError):
            jobs.inspect(bad_id)
