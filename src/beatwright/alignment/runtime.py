"""Manage the isolated CPU worker and interrupt its whole process group."""

from __future__ import annotations

import fcntl
import hashlib
import importlib.util
import os
import re
import signal
import subprocess
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from threading import Event
from typing import Self

HERE = Path(__file__).resolve().parent
LOCK = HERE / "worker.txt"
WORKER = HERE.parent / "_alignment_worker"
if not WORKER.is_dir() and HERE.parent.parent.name == "src":
    WORKER = HERE.parents[2] / "packages" / "alignment-worker"

type Progress = Callable[[str], None]

_STAGES = {
    b"voice": "Separating vocals",
    b"phonemes": "Analyzing the vocal track",
    b"mix": "Analyzing the full mix",
}


def _progress(fd: int, offset: int, report: Progress) -> int:
    # Read complete worker events without moving the child's write position.
    data = os.pread(fd, 8192, offset)
    end = data.rfind(b"\n") + 1
    for line in data[:end].splitlines():
        match = re.fullmatch(rb"progress (voice|phonemes|mix) ([0-9]{1,2}|100)", line)
        if match:
            report(f"{_STAGES[match[1]]} · {int(match[2])}%")
    return offset + end


class Cancelled(ValueError):
    """An alignment stopped before committing any edits."""


def available() -> bool:
    """Whether the optional environment manager is installed."""
    return importlib.util.find_spec("uv") is not None


def storage() -> Path:
    """Keep model weights and private features out of project archives."""
    home = Path(os.environ.get("XDG_DATA_HOME", ""))
    if not home.is_absolute():
        home = Path.home() / ".local" / "share"
    return home / "beatwright" / "alignment"


@lru_cache(maxsize=128)
def _hash(path: Path, identity: tuple[int, ...]) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def digest(path: Path) -> str:
    """Reuse the digest only while the file and its metadata stay unchanged."""
    info = path.stat()
    return _hash(path, (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns))


@dataclass(frozen=True)
class Task:
    """Progress and cancellation shared by setup, decoding and prediction."""

    progress: Progress | None = None
    cancel: Event | None = None

    def check(self: Self) -> None:
        """Stop at a safe boundary."""
        if self.cancel is not None and self.cancel.is_set():
            raise Cancelled("Timing cancelled.")

    def report(self: Self, message: str) -> None:
        """Notify the caller without sending audio, words or paths."""
        self.check()
        if self.progress:
            self.progress(message)

    def run(
        self: Self,
        command: list[str],
        cwd: Path,
        *,
        request: bytes = b"",
        timeout: int = 900,
        worker_progress: bool = False,
    ) -> tuple[int, bytes, str]:
        """Keep model subprocesses independent of the project and its Python environment."""
        self.check()
        env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(("PYTHON", "UV_", "PIP_", "HF_", "TORCH_"))
            and k not in ("VIRTUAL_ENV", "CONDA_PREFIX")
        }
        if "UV_PYTHON_INSTALL_DIR" in os.environ:
            env["UV_PYTHON_INSTALL_DIR"] = os.environ["UV_PYTHON_INSTALL_DIR"]
        env.update(
            HF_HUB_OFFLINE="1",
            TRANSFORMERS_OFFLINE="1",
            HF_HUB_DISABLE_TELEMETRY="1",
            OPENBLAS_NUM_THREADS="1",
            OMP_NUM_THREADS="1",
            UV_NO_PROGRESS="1",
        )
        # Keep diagnostic output away from the CLI's JSON stream.
        with (
            tempfile.TemporaryFile() as log,
            subprocess.Popen(
                command,
                cwd=cwd,
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=log,
                start_new_session=True,
                umask=0o077,
            ) as process,
        ):
            deadline = time.monotonic() + timeout
            offset = 0
            data: bytes | None = request
            try:
                while True:
                    self.check()
                    if worker_progress and self.progress:
                        offset = _progress(log.fileno(), offset, self.report)
                    try:
                        output, _ = process.communicate(data, timeout=0.25)
                        break
                    except subprocess.TimeoutExpired:
                        data = None
                        if time.monotonic() >= deadline:
                            raise ValueError(
                                "Audio processing timed out. Try a shorter recording."
                            ) from None
            finally:
                if process.poll() is None:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait()
            if worker_progress and self.progress:
                _progress(log.fileno(), offset, self.report)
            log.seek(max(0, log.tell() - 1500))
            self.check()
            return process.returncode, output, log.read().decode(errors="replace").strip()


@contextmanager
def exclusive(root: Path) -> Iterator[None]:
    """Prevent two processes from installing or generating the same data at once."""
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    if root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077:
        raise ValueError(f"Use a private alignment directory owned by your account: {root}")
    with (root / "activity.lock").open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError(
                "Another alignment or setup is running. Try again when it finishes."
            ) from None
        yield


def interpreter(root: Path) -> Path:
    """Select a separate environment for each dependency lock."""
    return root / ("python-" + digest(LOCK)[:16]) / "bin" / "python"


def installed(root: Path) -> bool:
    """A cancelled install never has a completion marker."""
    python = interpreter(root)
    marker = python.parents[1] / "ready"
    return python.is_file() and marker.is_file() and marker.read_text() == digest(LOCK)


def install_runtime(root: Path, task: Task, *, offline: bool) -> None:
    """Install the hash-locked wheels with a managed interpreter."""
    if installed(root):
        return
    if not available():
        raise ValueError('Install the alignment extra with pip install "beatwright[alignment]".')
    uv = str(importlib.import_module("uv").find_uv_bin())
    target = interpreter(root).parents[1]
    flags = ["--no-config", *(["--offline"] if offline else [])]
    steps = [
        (
            "Preparing Python 3.12",
            ["venv", "--managed-python", "--python", "3.12", "--allow-existing", str(target)],
        ),
        (
            "Installing CPU audio dependencies",
            [
                "pip",
                "install",
                "--python",
                str(interpreter(root)),
                "--require-hashes",
                "--only-binary",
                ":all:",
                "-r",
                str(LOCK),
            ],
        ),
    ]
    for message, args in steps:
        task.report(message)
        code, _, error = task.run([uv, *flags, *args], root)
        if code:
            raise ValueError(f"{message} failed. {error[-500:]}")
    (target / "ready").write_text(digest(LOCK))
