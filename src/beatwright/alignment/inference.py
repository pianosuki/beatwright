"""Exchange audio features and lyric estimates with the isolated worker."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
from pathlib import Path

from beatwright.alignment.models import assets, status
from beatwright.alignment.runtime import LOCK, WORKER, Task, digest, exclusive, interpreter, storage
from beatwright.model import JsonObject


def duration(audio: Path, task: Task) -> int:
    """Probe local audio with a bounded read before starting a model."""
    if not audio.is_file() or audio.suffix.lower() not in {
        ".wav",
        ".ogg",
        ".opus",
        ".mp3",
        ".flac",
        ".m4a",
    }:
        raise ValueError("Link a local WAV, Ogg, Opus, MP3, FLAC or M4A recording.")
    if not shutil.which("ffprobe") or not shutil.which("ffmpeg"):
        raise ValueError("Install FFmpeg and ffprobe and make both available on PATH.")
    code, out, _ = task.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-protocol_whitelist",
            "file",
            "-format_whitelist",
            "wav,ogg,mp3,flac,mov,mp4,m4a,3gp,3g2,mj2",
            "-show_entries",
            "format=duration",
            "-of",
            "default=nw=1:nk=1",
            str(audio),
        ],
        WORKER,
        timeout=30,
    )
    try:
        seconds = float(out)
    except ValueError:
        seconds = 0
    if code or not 0.1 <= seconds <= 480:
        raise ValueError("Automatic timing needs a readable recording up to eight minutes long.")
    return round(seconds * 1000)


def _worker(root: Path, task: Task, payload: JsonObject) -> JsonObject:
    code, out, _ = task.run(
        [str(interpreter(root)), "-I", "-B", str(WORKER / "worker.py")],
        root / "models",
        request=json.dumps(payload, ensure_ascii=False).encode(),
        worker_progress=True,
    )
    try:
        result = json.loads(out)
    except ValueError, RecursionError:
        result = None
    if isinstance(result, dict) and isinstance(result.get("error"), str):
        raise ValueError(result["error"][:500])
    if code or not isinstance(result, dict):
        raise ValueError(
            f"The timing worker stopped (exit {code}). Check free memory and run beatwright lyric setup {payload['language']}."
        )
    return result


def _identity(language: str, sha: str) -> str:
    # The text and project tempo can change without decoding the audio again.
    parts = [
        sha,
        digest(LOCK),
        *[a.sha256 for a in assets(language)],
        *[digest(f) for f in sorted(WORKER.glob("*.py"))],
    ]
    return hashlib.sha256("".join(parts).encode()).hexdigest()


def _files(folder: Path, language: str) -> dict[str, str]:
    names = {
        "ja": ("voice.wav", "rom.npy", "mix.npy"),
        "en": ("voice.wav", "bert8.npy"),
        "pt-BR": ("bert8.npy",),
    }[language]
    return {name: digest(folder / name) for name in names}


def _features(root: Path, task: Task, source: JsonObject) -> Path:
    language = source["language"]
    key = _identity(language, source["audio_sha256"])
    cache = root / "features" / key
    if cache.exists():
        task.report("Checking saved audio analysis")
        try:
            receipt = json.loads((cache / "receipt.json").read_bytes())
            if receipt == {"key": key, "files": _files(cache, language)}:
                return cache
        except ValueError, OSError:
            pass
        raise ValueError(f"Damaged audio analysis. Move {cache} aside and try again.")
    if not status(language, verify=True)["ready"]:
        raise ValueError(f"Model verification failed. Run beatwright lyric setup {language}.")
    task.report("Analyzing the recording on this computer")
    cache.parent.mkdir(exist_ok=True, mode=0o700)
    with tempfile.TemporaryDirectory(dir=cache.parent) as tmp:
        folder = Path(tmp) / "features"
        folder.mkdir(mode=0o700)
        _worker(root, task, {**source, "action": "features", "cache": str(folder)})
        if digest(Path(source["audio"])) != source["audio_sha256"]:
            raise ValueError("The recording changed during analysis. Try again.")
        (folder / "receipt.json").write_text(
            json.dumps({"key": key, "files": _files(folder, language)})
        )
        task.check()
        os.rename(folder, cache)
    return cache


def predict(audio: Path, language: str, task: Task, request: JsonObject) -> JsonObject:
    """Return estimates only for the verified recording and installed models."""
    root = storage()
    with exclusive(root):
        task.report("Checking the recording and model files")
        if not status(language)["ready"]:
            raise ValueError(f"Run beatwright lyric setup {language} before timing this recording.")
        sha = digest(audio)
        source = {"audio": str(audio), "audio_sha256": sha, "language": language}
        cache = _features(root, task, source)
        # The search reads the vocabulary and verified features, including
        # cached vocals. It does not reopen the acoustic model.
        for item in assets(language):
            if (
                item.name.endswith("vocab.json")
                and digest(root / "models" / item.name) != item.sha256
            ):
                raise ValueError(
                    f"Model verification failed. Run beatwright lyric setup {language}."
                )
        task.report("Matching the words to the recording")
        result = _worker(root, task, {**request, **source, "cache": str(cache)})
        task.check()
        if (
            result.get("alignment") != {"language": language, "audio_sha256": sha}
            or digest(audio) != sha
        ):
            raise ValueError("The result does not match the recording and language. Try again.")
        return result
