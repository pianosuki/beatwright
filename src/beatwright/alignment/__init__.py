"""Prepare local lyric models, draft a new track and save it after review."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Self

from beatwright.alignment.inference import duration, predict
from beatwright.alignment.models import assets, prepare, status
from beatwright.alignment.runtime import Cancelled, Task, available
from beatwright.model import JsonObject
from beatwright.project import (
    ConflictError,
    MissingMedia,
    _timing_phrases,
    import_timing_bytes,
    load_project,
    media_path,
)
from beatwright.project.cue_time import project_clock
from beatwright.project.quantization import quantize_alignment, timing_divisor
from beatwright.project.retiming import AlignPassage

__all__ = ["Cancelled", "Draft", "Task", "align", "available", "prepare", "status"]


@dataclass(frozen=True)
class Draft:
    """One immutable timing file tied to an audio digest and project revision."""

    directory: Path
    revision: int
    divisor: int
    document: bytes

    def summary(self: Self) -> JsonObject:
        """Count cues and flagged words without printing lyrics."""
        data = json.loads(self.document)
        words = [w for row in data["phrases"] for w in row]
        return {
            "language": data["alignment"]["language"],
            "divisor": self.divisor,
            "lines": len(data["phrases"]),
            "words": len(words),
            "flags": sum(bool(w["flags"]) for w in words),
        }

    def apply(self: Self, *, track_id: str | None = None, local_only: bool = False) -> JsonObject:
        """Fill an empty track or create a new one, checking revision and audio again."""
        result = import_timing_bytes(
            self.directory,
            self.revision,
            track_id,
            self.document,
            source_name="Automatic timing",
            divisor=self.divisor,
            local_only=local_only,
        )
        return {**self.summary(), **result}


def recording(directory: Path, project: JsonObject, *, local_only: bool) -> Path:
    """Resolve the project's recording with the editor's local-file restriction."""
    source = project["media"].get("audio_path")
    if not source:
        raise ValueError("Link a recording before timing lyrics.")
    audio = media_path(source, directory).resolve()
    if local_only and not audio.is_relative_to(directory.resolve()):
        raise ValueError("The editor needs the recording inside the project directory.")
    if not audio.is_file():
        raise MissingMedia("audio", audio)
    return audio


def align(
    directory: Path,
    revision: int,
    text: str,
    language: str,
    *,
    divisor: int | None = None,
    install: bool = False,
    recover: bool = False,
    task: Task | None = None,
    local_only: bool = False,
) -> Draft:
    """Draft a quantized lead track without changing the project.

    Set install to allow downloads. By default all models must already be available.
    """
    assets(language)
    text = text.removeprefix("\ufeff").strip()
    if not text or len(text) > 5000 or "\0" in text:
        raise ValueError("Enter a lyric sheet of up to 5,000 characters.")
    if recover and language == "ja":
        raise ValueError("Use the Outro Loop heading for Japanese repeats.")
    directory = directory.resolve()
    project, _ = load_project(directory)
    if project["revision"] != revision:
        raise ConflictError("The project changed. Reload before timing lyrics.")
    task = task or Task()
    task.report("Checking the tempo and recording")
    grid = timing_divisor(project, divisor)
    audio = recording(directory, project, local_only=local_only)
    length = duration(audio, task)
    if install:
        prepare(language, task=task)
    raw = predict(
        audio,
        language,
        task,
        {
            "action": "predict",
            "text": text,
            "duration_ms": length,
            "recover": recover,
            "sustains": language == "en",
        },
    )
    task.report("Snapping starts and ends to the beat grid")
    if (
        raw.get("schema_version") != 1
        or not isinstance(raw.get("phrases"), list)
        or not raw["phrases"]
    ):
        raise ValueError("No timed words. Check the lyric sheet.")
    rows = raw["phrases"]
    _timing_phrases(rows, "draft", "", "Automatic timing", raw["alignment"])
    words = [word for row in rows for word in row]
    if words[-1]["release_ms"] > length:
        raise ValueError("The final word extends past the recording.")
    quantize_alignment(project_clock(project), words, grid, end_ms=length)
    task.check()
    return Draft(directory, revision, grid, json.dumps(raw, ensure_ascii=False).encode())


def passage(directory: Path, phrase_id: str, task: Task) -> AlignPassage:
    """Load the language from the selected track, never from a browser path."""
    from beatwright.project import _phrase_by_id

    project, lyrics = load_project(directory)
    row = _phrase_by_id(lyrics, phrase_id)
    if not row["words"]:
        raise ValueError("Choose a line containing words.")
    language = (row["words"][0].get("evidence") or {}).get("language")
    if not isinstance(language, str):
        raise ValueError("Choose automatically timed lyrics.")
    audio = recording(directory, project, local_only=True)

    def run(lines: list[str], start: int, end: int) -> JsonObject:
        return predict(
            audio,
            language,
            task,
            {"action": "passage", "lines": lines, "start_ms": start, "end_ms": end},
        )

    return run
