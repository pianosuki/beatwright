"""Build the compact state for lyric editor reads and writes."""

from __future__ import annotations

import hashlib
import shlex
from pathlib import Path

from beatwright.model import JsonObject
from beatwright.project import ALIGNMENT_FLAGS, snapshot

WORD_FIELDS = (
    "id",
    "text",
    "onset_ms",
    "release_ms",
    "lead_in_ms",
    "lead_out_ms",
    "lead_in_beats",
    "lead_out_beats",
    "fade_in_ms",
    "fade_out_ms",
    "review_status",
)
TRACK_FIELDS = ("id", "name", "color", "role", "language", "visible")


def media_file(project: JsonObject, directory: Path, field: str) -> Path | None:
    """Resolve one project media path that stays inside the project directory."""
    media = project.get("media")
    media = media if isinstance(media, dict) else {}
    value = media.get(field)
    if not isinstance(value, str) or not value:
        return None
    path = Path(value)
    if not path.is_absolute():
        path = directory / path
    try:
        resolved = path.resolve()
        resolved.relative_to(directory.resolve())
    except OSError, ValueError:
        return None
    return resolved if resolved.is_file() else None


def _file_key(path: Path | None) -> str | None:
    """Identify an audio file without reading it."""
    if path is None:
        return None
    stat = path.stat()
    raw = f"{path}:{stat.st_size}:{stat.st_mtime_ns}".encode()
    return hashlib.sha256(raw).hexdigest()


def media_status(project: JsonObject, directory: Path) -> JsonObject:
    """Report which project media files exist and give the audio cache key."""
    audio = media_file(project, directory, "audio_path")
    background = media_file(project, directory, "background_path")
    return {
        "audio": audio is not None,
        "background": background is not None,
        "audio_key": _file_key(audio),
    }


def _editor_word(word: JsonObject) -> JsonObject:
    result = {field: word[field] for field in WORD_FIELDS if field in word}
    evidence = word.get("evidence")
    if isinstance(evidence, dict) and evidence.get("method") == "alignment":
        flags = evidence.get("flags")
        if isinstance(flags, list):
            result["review_flags"] = [
                flag for flag in flags if isinstance(flag, str) and flag in ALIGNMENT_FLAGS
            ]
    return result


def lyrics_state(directory: Path) -> JsonObject:
    """Read one project revision into the editor's compact state."""
    data = snapshot(directory)
    project = data["project"]
    lyrics = data["lyrics"]
    phrases: list[JsonObject] = []
    for phrase in lyrics["phrases"]:
        item: JsonObject = {
            "id": phrase["id"],
            "track_id": phrase["track_id"],
            "section_id": phrase.get("section_id"),
            "source_line": phrase.get("source_line"),
            "source_name": phrase.get("source_name"),
            "split_mode": phrase.get("split_mode", "whitespace"),
            "words": [_editor_word(word) for word in phrase["words"]],
        }
        if "repeat_link" in phrase:
            item["repeat_link"] = phrase["repeat_link"]
        phrases.append(item)
    tracks = [
        {field: track[field] for field in TRACK_FIELDS if field in track}
        for track in project["tracks"]
    ]
    return {
        "project": {
            "id": project["id"],
            "name": project["name"],
            "revision": project["revision"],
            "canvas": project.get("canvas"),
            "settings": project.get("settings", {}),
            "media": media_status(project, directory),
            "tempo_map": project["tempo_map"],
            "sections": project["sections"],
            "tracks": tracks,
            "timeline": data["timeline"],
            "recompile_command": (
                "beatwright timeline compile "
                f"{shlex.quote(str(directory))} --revision {project['revision']}"
            ),
        },
        "lyrics": {
            "phrases": phrases,
            "reimport_pending": lyrics.get("reimport_pending", []),
        },
        "cue_windows": data["cue_windows"],
        "issues": data["issues"],
        "history": {**data["history"], "legacy": data["legacy_history"]},
    }
