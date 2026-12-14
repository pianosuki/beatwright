"""Versioned project storage and validated lyric operations."""

from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import threading
import unicodedata
import uuid
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager, nullcontext
from copy import deepcopy
from difflib import SequenceMatcher
from itertools import pairwise
from pathlib import Path
from typing import TYPE_CHECKING, Self, TypedDict, cast

from PIL import Image

from beatwright.model import JsonObject
from beatwright.project.canvas import DEFAULT_CANVAS, validate_canvas
from beatwright.project.clock import SNAP_DIVISORS, MusicalClock, TempoChange, rational
from beatwright.project.cue_time import lead_beats, project_clock, word_window
from beatwright.project.history import (
    HISTORY_LIMIT,
    apply_history_state,
    diff_state,
    is_legacy_history,
    normalize_history,
    state_sha256,
    trim_history,
)
from beatwright.project.quantization import (
    move_on_grid,
    quantize_alignment,
    require_tick,
    timing_divisor,
)

if TYPE_CHECKING:
    from beatwright.adapters import ImportedTimeline

SCHEMA_VERSION = 2
EXPLICIT_TIMING_FORMAT = "explicit_timing_json_v1"
ALIGNMENT_FLAGS = frozenset(
    {
        "timing_disagreement",
        "repeat_variation",
        "phrase_disagreement",
        "check_lyrics",
        "inferred_repeat",
        "rhythm_deviation",
    }
)
_locks: dict[Path, threading.RLock] = {}
REPEAT_FIELDS = (
    "text",
    "onset_ms",
    "release_ms",
    "lead_in_ms",
    "lead_out_ms",
    "lead_in_beats",
    "lead_out_beats",
    "fade_in_ms",
    "fade_out_ms",
)

__all__ = [
    "EXPLICIT_TIMING_FORMAT",
    "REPEAT_FIELDS",
    "SCHEMA_VERSION",
    "TRACK_ROLES",
    "ConflictError",
    "EditReceipt",
    "MissingMedia",
    "StaleTimelineError",
    "add_track",
    "add_word",
    "import_lyrics",
    "import_lyrics_bytes",
    "import_lyrics_text",
    "import_timing",
    "init_project",
    "insert_cue",
    "insert_lyric_line",
    "link_repeat",
    "load_project",
    "merge_selection",
    "merge_words",
    "move_track",
    "move_words",
    "new_id",
    "patch_track",
    "patch_word",
    "propagate_repeat",
    "put_output_profile",
    "put_project_settings",
    "put_sections",
    "put_tempo_map",
    "redo",
    "reimport_lyrics_text",
    "relink_audio",
    "relink_background",
    "remove_track",
    "remove_word",
    "remove_words",
    "resolve_reimport",
    "revert_repeat_word",
    "snapshot",
    "split_word",
    "undo",
    "unlink_repeat",
    "validate",
]


class EditReceipt(TypedDict):
    """Revision and validation issues after a project write."""

    revision: int
    issues: list[dict[str, object]]
    history_dropped: int


@contextmanager
def _locked_file(path: Path) -> Iterator[None]:
    """Hold an advisory file lock across threads and CLI processes."""
    with _locks.setdefault(path.resolve(), threading.RLock()), path.open("a+b") as handle:
        if os.name == "nt":
            import msvcrt

            if path.stat().st_size == 0:
                handle.write(b"0")
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)  # type: ignore[attr-defined]
            try:
                yield
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)  # type: ignore[attr-defined]
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


@contextmanager
def _project_lock(directory: Path) -> Iterator[None]:
    """Lock the directory inode across project renames, symlinks and separate TMPDIRs."""
    import fcntl

    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def new_id() -> str:
    """Generate a unique identifier for a new project record."""
    return uuid.uuid4().hex


SPLIT_MODES = ("whitespace", "character")


def _graphemes(text: str) -> list[str]:
    """Split text into space-free grapheme clusters without a segmentation dependency."""
    clusters: list[str] = []
    for char in text:
        joins = (
            unicodedata.combining(char) > 0
            or unicodedata.category(char) in {"Mn", "Mc", "Me"}
            or char == "\u200d"
            or "\ufe00" <= char <= "\ufe0f"
            or "\U0001f3fb" <= char <= "\U0001f3ff"
            or (clusters and clusters[-1].endswith("\u200d"))
        )
        if joins and clusters:
            clusters[-1] += char
        elif not char.isspace():
            clusters.append(char)
    return clusters


def _lyric_tokens(line: str, split_mode: str) -> list[str]:
    """Split one lyric line with the mode recorded on its phrase."""
    if split_mode == "character":
        return _graphemes(line)
    if split_mode != "whitespace":
        raise ValueError("Split mode must be whitespace or character")
    return line.split()


MANAGED_FILES = (
    "project.json",
    "lyrics.json",
    ".transaction.json",
    ".project.backup.json",
    ".lyrics.backup.json",
)
MANAGED_DIRECTORIES = ("sources", "sources/mapset", "assets", "assets/imported")


def _reject_symlinks(directory: Path) -> None:
    """Refuse managed paths that redirect a read or a write outside the project."""
    for name in MANAGED_FILES:
        if (directory / name).is_symlink():
            raise ValueError(f"Project file {name} must not be a symlink")
    for name in MANAGED_DIRECTORIES:
        if (directory / name).is_symlink():
            raise ValueError(f"Project directory {name} must not be a symlink")


def _atomic_copy(source: Path, destination: Path) -> None:
    """Replace a backup without following a symlink at the destination."""
    temporary = destination.with_name(f".{destination.name}.{uuid.uuid4().hex}.tmp")
    temporary.write_bytes(source.read_bytes())
    os.replace(temporary, destination)


def _write_json(path: Path, data: JsonObject, *, compact: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with temp.open("w", encoding="utf-8") as handle:
            if compact:
                json.dump(data, handle, ensure_ascii=False, separators=(",", ":"))
            else:
                json.dump(data, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def _read_json(path: Path) -> JsonObject:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path.name} must contain a JSON object")
    if data.get("schema_version") != SCHEMA_VERSION:
        raise ValueError(f"Unsupported schema version in {path.name}: {data.get('schema_version')}")
    return data


def init_project(
    directory: Path,
    name: str,
    audio: Path | None = None,
    tempo: list[TempoChange] | None = None,
    imported: ImportedTimeline | None = None,
    *,
    scaffold: bool = False,
    template: str = "scene",
) -> JsonObject:
    """Initialize an empty directory, optionally with an imported timeline and scene scaffold."""
    if scaffold and template == "map-rhythm" and imported is None:
        raise ValueError("The map-rhythm template requires a captured beatmap window")
    directory = directory.resolve()
    if directory.exists() and any(directory.iterdir()):
        raise ValueError("Project directory must be empty")
    if imported:
        name = name or imported.title
        audio = imported.audio_path
        tempo = imported.tempo
    elif audio is not None:
        audio = audio.expanduser()
        if not audio.is_file():
            raise ValueError(f"Audio file does not exist at {audio}")
    name = name.strip()
    if not name or len(name) > 120:
        raise ValueError("Project name must be 1-120 characters")
    tempo = tempo or [TempoChange(rational(0), rational(500), 4, 4)]
    MusicalClock(tempo)
    project = {
        "schema_version": SCHEMA_VERSION,
        "revision": 0,
        "id": new_id(),
        "name": name,
        "canvas": dict(DEFAULT_CANVAS),
        "media": {
            "audio_path": str(audio.resolve()) if audio else None,
            "background_path": str(imported.background_path)
            if imported and imported.background_path
            else None,
        },
        "source": imported.metadata if imported else {"adapter": "manual"},
        "imported_assets": {},
        "imported_fonts": {},
        "tempo_map": [change.to_dict() for change in tempo],
        "sections": [],
        "tracks": [],
        "markers_ms": imported.markers_ms if imported else [],
        "settings": {"snap_divisor": 2},
        "history": {"undo": [], "redo": []},
    }
    if scaffold:
        from beatwright.project.scene_build import CodeBuildConfig
        from beatwright.project.templates import _ORBIT_TEMPLATES, scaffold_source, write_scaffold

        config = CodeBuildConfig(("scenes.main",))
        if template in _ORBIT_TEMPLATES:
            from beatwright.project.timeline_build import timeline_build_document

            # Allow more time to compile sampled 3D timelines, which can produce many pages.
            config = CodeBuildConfig(config.entries, timeout_seconds=90)
            project["timeline_build"] = timeline_build_document("scenes.main", config.roots)
        project["scene_build"] = config.document()
        scene_source = scaffold_source(template)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "sources" / "lyrics").mkdir(parents=True)
    (directory / "scenes").mkdir()
    (directory / "scenes/__init__.py").touch()
    (directory / "assets" / "imported").mkdir(parents=True)
    if scaffold:
        write_scaffold(directory, scene_source)
    _write_json(directory / "project.json", project)
    _write_json(
        directory / "lyrics.json",
        {
            "schema_version": SCHEMA_VERSION,
            "revision": 0,
            "phrases": [],
            "reimport_pending": [],
        },
    )
    return project


def _record_hash(path: Path) -> str:
    """Identify the exact record a pending transaction can replace."""
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _pending_transaction(journal: Path) -> tuple[JsonObject, JsonObject] | None:
    """Validate an interrupted two-file replacement before it is applied."""
    if not journal.exists():
        return None
    try:
        pending = json.loads(journal.read_text(encoding="utf-8"))
    except ValueError as error:
        raise ValueError("Interrupted transaction is not valid JSON") from error
    if (
        not isinstance(pending, dict)
        or not isinstance(pending.get("project"), dict)
        or not isinstance(pending.get("lyrics"), dict)
    ):
        raise ValueError("Interrupted transaction has no project and lyrics")
    project, lyrics = pending["project"], pending["lyrics"]
    if project.get("revision") != lyrics.get("revision"):
        raise ValueError("Interrupted transaction has mismatched revisions")
    if (
        project.get("schema_version") != SCHEMA_VERSION
        or lyrics.get("schema_version") != SCHEMA_VERSION
    ):
        raise ValueError("Interrupted transaction has an unsupported schema version")
    digest = pending.get("sha256")
    if digest is not None and digest != state_sha256(project, lyrics):
        raise ValueError("Interrupted transaction does not match its recorded state hash")
    invalid = [issue for issue in validate(project, lyrics) if issue["kind"] != "core_overlap"]
    if invalid:
        raise ValueError(f"Interrupted transaction is invalid: {invalid[0]}")
    # A crash can leave either the original pair, new lyrics only, or both
    # new records. An unrelated journal must never roll back a restored project.
    root = journal.parent
    base = pending.get("base")
    for name, target in (("project", project), ("lyrics", lyrics)):
        path = root / f"{name}.json"
        saved = _read_json(path)
        if name == "project" and saved["id"] != project["id"]:
            raise ValueError("Interrupted transaction belongs to another project")
        if saved["revision"] == target["revision"]:
            if json.dumps(saved, sort_keys=True) != json.dumps(target, sort_keys=True):
                raise ValueError(f"Interrupted transaction conflicts with {path.name}")
        elif saved["revision"] != target["revision"] - 1 or (
            base is not None
            and (not isinstance(base, dict) or base.get(name) != _record_hash(path))
        ):
            raise ValueError(f"Interrupted transaction does not match the current {path.name}")
    return project, lyrics


def _load_unlocked(directory: Path) -> tuple[JsonObject, JsonObject]:
    _reject_symlinks(directory)
    journal = directory / ".transaction.json"
    pending = _pending_transaction(journal)
    if pending is not None:
        project, lyrics = pending
        # In a read-only checkout, use the last complete pair and leave the journal for the next
        # writer to apply under the lock.
        if os.access(directory, os.W_OK):
            _write_json(directory / "lyrics.json", lyrics)
            _write_json(directory / "project.json", project)
            journal.unlink()
    project, lyrics = _read_json(directory / "project.json"), _read_json(directory / "lyrics.json")
    if project["revision"] != lyrics["revision"]:
        raise ValueError(
            "Project files have mismatched revisions. Restore project.json and lyrics.json "
            "from .project.backup.json and .lyrics.backup.json"
        )
    MusicalClock([TempoChange.from_dict(item) for item in project["tempo_map"]])
    invalid = [issue for issue in validate(project, lyrics) if issue["kind"] != "core_overlap"]
    if invalid:
        raise ValueError(f"Project contains invalid data: {invalid[0]}")
    return project, lyrics


def load_project(directory: Path) -> tuple[JsonObject, JsonObject]:
    """Load a matching project and lyrics revision, completing any pending write first."""
    if not directory.is_dir():
        raise FileNotFoundError(errno.ENOENT, "No such directory", str(directory))
    if not (directory / "project.json").is_file():
        raise ValueError(f"Not a Beatwright project: {directory}")
    with _project_lock(directory):
        return _load_unlocked(directory)


def validate(project: JsonObject, lyrics: JsonObject) -> list[dict[str, object]]:
    """Report project and cue issues, including overlapping words on the same track."""
    issues: list[dict[str, object]] = []
    if "scene_build" in project:
        from beatwright.project.scene_build import CodeBuildConfig

        try:
            CodeBuildConfig.parse(project["scene_build"])
        except (ValueError, TypeError) as error:
            issues.append({"kind": "scene_build", "message": str(error)})
    if "timeline_build" in project:
        from beatwright.project.timeline_build import parse_timeline_build

        try:
            roots: tuple[str, ...] = ()
            if "scene_build" in project:
                from beatwright.project.scene_build import CodeBuildConfig

                roots = CodeBuildConfig.parse(project["scene_build"]).roots
            parse_timeline_build(project["timeline_build"], roots)
        except (ValueError, TypeError) as error:
            issues.append({"kind": "timeline_build", "message": str(error)})
    try:
        validate_canvas(project.get("canvas", DEFAULT_CANVAS))
    except ValueError as error:
        issues.append({"kind": "invalid_canvas", "message": str(error)})
    fonts = project.get("imported_fonts", {})
    if not isinstance(fonts, dict):
        issues.append({"kind": "invalid_imported_fonts"})
    else:
        for font_id, record in fonts.items():
            if (
                not isinstance(font_id, str)
                or not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_-]*", font_id)
                or not isinstance(record, dict)
                or record.get("id") != font_id
                or not re.fullmatch(r"[0-9a-f]{64}", str(record.get("hash", "")))
                or record.get("ref") != f"sha256:{record.get('hash')}"
                or record.get("source_sha256") != record.get("hash")
                or record.get("format") not in {"ttf", "otf"}
                or type(record.get("bytes")) is not int
                or not 1 <= record["bytes"] <= 16 * 1024 * 1024
            ):
                issues.append({"kind": "invalid_imported_font", "font_id": font_id})
    imported_assets = project.get("imported_assets", {})
    if not isinstance(imported_assets, dict):
        issues.append({"kind": "invalid_imported_assets"})
    else:
        for asset_id, record in imported_assets.items():
            if (
                not isinstance(asset_id, str)
                or not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_-]*", asset_id)
                or not isinstance(record, dict)
                or record.get("id") != asset_id
                or not re.fullmatch(r"[0-9a-f]{64}", str(record.get("hash", "")))
                or record.get("ref") != f"sha256:{record.get('hash')}"
                or record.get("format") != "png"
                or not re.fullmatch(r"[0-9a-f]{64}", str(record.get("source_sha256", "")))
                or type(record.get("width")) is not int
                or not 1 <= record["width"] <= 4096
                or type(record.get("height")) is not int
                or not 1 <= record["height"] <= 4096
                or type(record.get("bytes")) is not int
                or not 1 <= record["bytes"] <= 16 * 1024 * 1024
            ):
                issues.append({"kind": "invalid_imported_asset", "asset_id": asset_id})
    for collection in (project["sections"], project["tracks"], lyrics["phrases"]):
        values = [item["id"] for item in collection]
        if len(values) != len(set(values)):
            issues.append({"kind": "duplicate_id", "scope": "project"})
    track_ids = {track["id"] for track in project["tracks"]}
    section_ids = {section["id"] for section in project["sections"]}
    ids: set[str] = set()
    by_track: dict[str, list[JsonObject]] = {}
    for phrase in lyrics["phrases"]:
        if phrase["track_id"] not in track_ids:
            issues.append({"kind": "missing_track", "phrase_id": phrase["id"]})
        if phrase.get("section_id") and phrase["section_id"] not in section_ids:
            issues.append({"kind": "missing_section", "phrase_id": phrase["id"]})
        for word in phrase["words"]:
            if word["id"] in ids:
                issues.append({"kind": "duplicate_id", "word_id": word["id"]})
            ids.add(word["id"])
            if not isinstance(word["onset_ms"], int) or not isinstance(word["release_ms"], int):
                issues.append({"kind": "invalid_time", "word_id": word["id"]})
                continue
            if word["release_ms"] <= word["onset_ms"]:
                issues.append({"kind": "invalid_span", "word_id": word["id"]})
            for direction in ("in", "out"):
                ms = word.get(f"lead_{direction}_ms", 0)
                beats = word.get(f"lead_{direction}_beats")
                if type(ms) is not int or ms < 0 or (beats is not None and ms != 0):
                    issues.append({"kind": "invalid_lead", "word_id": word["id"]})
                if beats is not None:
                    try:
                        lead_beats(beats)
                    except ValueError:
                        issues.append({"kind": "invalid_lead", "word_id": word["id"]})
            by_track.setdefault(phrase["track_id"], []).append(word)
    for track_id, words in by_track.items():
        ordered = sorted(words, key=lambda word: word["onset_ms"])
        for a, b in pairwise(ordered):
            if a["release_ms"] > b["onset_ms"]:
                issues.append(
                    {"kind": "core_overlap", "track_id": track_id, "word_ids": [a["id"], b["id"]]}
                )
    phrases_by_id = {phrase["id"]: phrase for phrase in lyrics["phrases"]}
    for phrase in lyrics["phrases"]:
        link = phrase.get("repeat_link")
        if link is None:
            continue
        source = phrases_by_id.get(link.get("source_phrase_id")) if isinstance(link, dict) else None
        if (
            source is None
            or source is phrase
            or source.get("repeat_link")
            or source["track_id"] != phrase["track_id"]
            or len(source["words"]) != len(phrase["words"])
            or not source["words"]
            or type(link.get("anchor_ms")) is not int
        ):
            issues.append({"kind": "invalid_repeat_link", "phrase_id": phrase["id"]})
            continue
        overrides = link.get("overrides", {})
        word_ids = {word["id"] for word in phrase["words"]}
        if not isinstance(overrides, dict) or any(
            word_id not in word_ids
            or not isinstance(fields, list)
            or any(field not in REPEAT_FIELDS for field in fields)
            for word_id, fields in overrides.items()
        ):
            issues.append({"kind": "invalid_repeat_overrides", "phrase_id": phrase["id"]})
    return issues


def _phrase_by_id(lyrics: JsonObject, phrase_id: str) -> JsonObject:
    phrase = next((item for item in lyrics["phrases"] if item["id"] == phrase_id), None)
    if phrase is None:
        raise ValueError("Unknown phrase")
    return cast(JsonObject, phrase)


def _repeat_targets(lyrics: JsonObject, source_id: str) -> list[JsonObject]:
    return [
        phrase
        for phrase in lyrics["phrases"]
        if (phrase.get("repeat_link") or {}).get("source_phrase_id") == source_id
    ]


def _guard_repeat_structure(lyrics: JsonObject, phrase: JsonObject) -> None:
    if phrase.get("repeat_link") or _repeat_targets(lyrics, phrase["id"]):
        raise ValueError("Unlink repeated phrases before changing their word count")


def _add_repeat_overrides(phrase: JsonObject, word_id: str, fields: set[str]) -> None:
    if not phrase.get("repeat_link") or not fields:
        return
    overrides = phrase["repeat_link"].setdefault("overrides", {})
    overrides[word_id] = sorted(set(overrides.get(word_id, [])) | fields)


def _sync_repeat_links(project: JsonObject, lyrics: JsonObject) -> None:
    clock = project_clock(project)
    by_id = {phrase["id"]: phrase for phrase in lyrics["phrases"]}
    for target in lyrics["phrases"]:
        link = target.get("repeat_link")
        if not link:
            continue
        source = by_id.get(link["source_phrase_id"])
        if (
            source is None
            or source.get("repeat_link")
            or source["track_id"] != target["track_id"]
            or len(source["words"]) != len(target["words"])
            or not source["words"]
        ):
            raise ValueError("Linked repeat needs its source and matching word count. Unlink first")
        source_anchor = source["words"][0]["onset_ms"]
        target_anchor = link["anchor_ms"]
        for source_word, target_word in zip(source["words"], target["words"], strict=True):
            overrides = set(link.get("overrides", {}).get(target_word["id"], []))
            for field in REPEAT_FIELDS:
                if field in overrides:
                    continue
                if field in {"onset_ms", "release_ms"}:
                    beats = clock.beats_between(source_anchor, source_word[field])
                    target_word[field] = clock.offset_beats(target_anchor, beats)
                elif field in source_word:
                    target_word[field] = source_word[field]
                else:
                    target_word.pop(field, None)
            if target_word["release_ms"] <= target_word["onset_ms"]:
                raise ValueError("Linked repeat has an invalid word span. Adjust its override")


def link_repeat(
    directory: Path, expected_revision: int, source_phrase_id: str, target_phrase_id: str
) -> JsonObject:
    """Link a later occurrence, retaining its reviewed cue fields as overrides."""
    project, lyrics = load_project(directory)
    source = _phrase_by_id(lyrics, source_phrase_id)
    target = _phrase_by_id(lyrics, target_phrase_id)
    if (
        source is target
        or source.get("repeat_link")
        or target.get("repeat_link")
        or _repeat_targets(lyrics, target_phrase_id)
    ):
        raise ValueError("Repeat needs a distinct unlinked source and target")
    if source["track_id"] != target["track_id"]:
        raise ValueError("Linked repeats must belong to the same track")
    if not source["words"] or len(source["words"]) != len(target["words"]):
        raise ValueError("Linked repeats need matching nonempty word counts")
    if target["words"][0]["onset_ms"] <= source["words"][0]["onset_ms"]:
        raise ValueError("Repeated occurrence must start after its source")
    source_text = [word["text"].casefold() for word in source["words"]]
    target_text = [word["text"].casefold() for word in target["words"]]
    if source_text != target_text:
        raise ValueError("Linked repeats need the same words in the same order")
    overrides = {
        word["id"]: list(REPEAT_FIELDS)
        for word in target["words"]
        if word["review_status"] == "reviewed"
    }
    target["repeat_link"] = {
        "source_phrase_id": source_phrase_id,
        "anchor_ms": target["words"][0]["onset_ms"],
        "overrides": overrides,
    }
    for word in target["words"]:
        if word["review_status"] == "proposed":
            word["evidence"] = {"method": "linked_repeat", "source_phrase_id": source_phrase_id}
    result = _commit(directory, project, lyrics, expected_revision, "link_repeat")
    return {**result, "phrase_id": target_phrase_id, "overrides": len(overrides)}


def unlink_repeat(directory: Path, expected_revision: int, target_phrase_id: str) -> JsonObject:
    """Detach a repeated phrase while keeping its current words and timing."""
    project, lyrics = load_project(directory)
    target = _phrase_by_id(lyrics, target_phrase_id)
    if not target.pop("repeat_link", None):
        raise ValueError("Phrase is not a linked repeat")
    result = _commit(directory, project, lyrics, expected_revision, "unlink_repeat")
    return {**result, "phrase_id": target_phrase_id}


def propagate_repeat(directory: Path, expected_revision: int, target_phrase_id: str) -> JsonObject:
    """Explicitly replace every local override with the source pattern."""
    project, lyrics = load_project(directory)
    target = _phrase_by_id(lyrics, target_phrase_id)
    if not target.get("repeat_link"):
        raise ValueError("Phrase is not a linked repeat")
    target["repeat_link"]["overrides"] = {}
    for word in target["words"]:
        word["review_status"] = "proposed"
        word["evidence"] = {
            "method": "linked_repeat",
            "source_phrase_id": target["repeat_link"]["source_phrase_id"],
        }
    result = _commit(directory, project, lyrics, expected_revision, "propagate_repeat")
    return {**result, "phrase_id": target_phrase_id}


def revert_repeat_word(
    directory: Path, expected_revision: int, target_phrase_id: str, word_id: str
) -> JsonObject:
    """Revert one occurrence word to its source pattern without changing peers."""
    project, lyrics = load_project(directory)
    target = _phrase_by_id(lyrics, target_phrase_id)
    if not target.get("repeat_link"):
        raise ValueError("Phrase is not a linked repeat")
    if word_id not in {word["id"] for word in target["words"]}:
        raise ValueError("Word does not belong to this repeated phrase")
    target["repeat_link"]["overrides"].pop(word_id, None)
    word = next(word for word in target["words"] if word["id"] == word_id)
    word["review_status"] = "proposed"
    word["evidence"] = {
        "method": "linked_repeat",
        "source_phrase_id": target["repeat_link"]["source_phrase_id"],
    }
    result = _commit(directory, project, lyrics, expected_revision, "revert_repeat_word")
    return {**result, "phrase_id": target_phrase_id, "word_id": word_id}


TIMELINE_PROJECT_FIELDS = (
    "canvas",
    "tempo_map",
    "tempo_policy",
    "imported_assets",
    "imported_fonts",
    "scene_build",
    "timeline_build",
)
TIMELINE_WORD_FIELDS = (
    "id",
    "text",
    "onset_ms",
    "release_ms",
    "lead_in_ms",
    "lead_out_ms",
    "fade_in_ms",
    "fade_out_ms",
)


CAPTURE_STORE = "assets/imported"


class CapturedSources(TypedDict):
    """The capture signature and manifest for the project's current inputs."""

    signature: str
    manifest: JsonObject


def timeline_inputs_sha256(project: JsonObject, lyrics: JsonObject) -> str:
    """Hash the records used to compile a timeline.

    The digest excludes revision, history, review marks and track visibility. Edits that restore
    the content leave the digest unchanged.
    """
    stable = {
        "project": {key: project[key] for key in TIMELINE_PROJECT_FIELDS if key in project},
        "phrases": [
            [{key: word.get(key) for key in TIMELINE_WORD_FIELDS} for word in phrase["words"]]
            for phrase in lyrics["phrases"]
        ],
    }
    payload = json.dumps(stable, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def timeline_source_sha256(manifest: Mapping[str, object], roots: Iterable[str]) -> str:
    """Hash the sources used to compile a timeline.

    The hash covers declared source roots and excludes the output capture store, so publication
    preserves source identity. ``timeline_inputs_sha256`` covers records. Media is hashed by
    content, allowing the project to move without making its timeline stale.
    """
    declared = tuple(sorted(set(roots)))

    def under(path: str, parents: tuple[str, ...]) -> bool:
        return any(path == parent or path.startswith(f"{parent}/") for parent in parents)

    payload = {
        "entries": [
            entry
            for entry in cast("list[JsonObject]", manifest["entries"])
            if under(str(entry["path"]), declared)
            and not under(str(entry["path"]), (CAPTURE_STORE,))
        ],
        "external": [
            {key: value for key, value in record.items() if key != "origin"}
            for record in cast("list[JsonObject]", manifest["external"])
        ],
        "media_mapping": manifest["media_mapping"],
        "versions": manifest["versions"],
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _current_source_sha256(project: JsonObject, sources: CapturedSources) -> str | None:
    """Recompute the source identity a registered timeline would have to match."""
    from beatwright.project.scene_build import CodeBuildConfig

    try:
        roots = CodeBuildConfig.parse(project.get("scene_build")).roots
    except ValueError, TypeError:
        return None
    return timeline_source_sha256(sources["manifest"], roots)


def timeline_status(
    project: JsonObject,
    lyrics: JsonObject,
    sources: CapturedSources | None = None,
    *,
    sources_checked: bool = False,
    directory: Path | None = None,
) -> JsonObject | None:
    """Report the registered timeline and whether its content still matches.

    Args:
        project: The project record holding the compiled timeline registration.
        lyrics: The lyric records the timeline was compiled against.
        sources: The project's current inputs, when the caller captured them.
        directory: Check the installed manifest against the registered digest here.
        sources_checked: The caller attempted a source capture. If declared Python
            dependencies cannot be verified, report the registration as stale.
    """
    compiled = project.get("compiled_timeline")
    if not isinstance(compiled, dict):
        return None
    sha256 = compiled.get("sha256")
    if not isinstance(sha256, str) or re.fullmatch(r"[0-9a-f]{64}", sha256) is None:
        return None
    recorded = compiled.get("revision")
    revision = recorded if type(recorded) is int else None
    inputs = compiled.get("inputs_sha256")
    if isinstance(inputs, str):
        stale = timeline_inputs_sha256(project, lyrics) != inputs
    else:
        # Without a content identity, use the recorded revision to check staleness.
        stale = revision is None or project["revision"] > revision
    if sources is not None:
        source = compiled.get("source_sha256")
        stale = (
            stale
            or not isinstance(source, str)
            or _current_source_sha256(project, sources) != source
        )
    elif sources_checked:
        settings = project.get("scene_build")
        stale = stale or (isinstance(settings, dict) and bool(settings.get("python_dependencies")))
    if directory is not None and not stale:
        # Undo can restore an earlier registration after a newer compilation
        # has replaced its files. Matching scene inputs alone are insufficient.
        from beatwright.project.timeline_build import configured_timeline

        try:
            artifact = configured_timeline(directory, project=project)
            if artifact is not None:
                manifest = artifact.directory / "manifest.json"
                stale = (
                    manifest.is_symlink()
                    or not manifest.is_file()
                    or manifest.stat().st_size > 4 * 1024**2
                    or _record_hash(manifest) != sha256
                )
            else:
                stale = True
        except OSError, ValueError:
            stale = True
    return {"sha256": sha256, "revision": revision, "stale": stale}


def _moved_entries(recorded: JsonObject, current: Mapping[str, object]) -> list[str]:
    """Name the capture entries a delivery's recorded snapshot no longer shares."""
    try:
        old = {
            entry["path"]: (entry["kind"], entry["sha256"])
            for entry in recorded["input_snapshot"]["manifest"]["entries"]
        }
        new = {
            entry["path"]: (entry["kind"], entry["sha256"])
            for entry in cast("list[JsonObject]", current["entries"])
        }
    except KeyError, TypeError:
        return []
    return sorted(path for path in set(old) | set(new) if old.get(path) != new.get(path))


def delivery_status(
    directory: Path, project: JsonObject, sources: CapturedSources | None = None
) -> JsonObject | None:
    """Report the last osu! delivery and whether it is stale.

    Args:
        directory: The project directory holding the delivery.
        project: The project record the delivery was built from.
        sources: Current inputs, if captured. Compare the delivery snapshot entry
            by entry and list changed paths in ``changed``. When omitted, compare
            the project records alone.
    """
    manifest_path = directory / "build" / "osu" / "manifest.json"
    if not manifest_path.is_file():
        return None
    result: JsonObject = {"path": "build/osu"}
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return {**result, "stale": True}
    if not isinstance(manifest, dict):
        return {**result, "stale": True}
    if sources is not None:
        changed = _moved_entries(manifest, sources["manifest"])
        stale = bool(changed) or manifest.get("source_signature") != sources["signature"]
        return {**result, "stale": stale, "changed": changed}
    try:
        entries = {
            entry["path"]: entry["sha256"]
            for entry in manifest["input_snapshot"]["manifest"]["entries"]
        }
    except KeyError, TypeError:
        return {**result, "stale": True}
    stale = False
    for name in ("project.json", "lyrics.json"):
        recorded = entries.get(name)
        if recorded is None:
            continue
        current = hashlib.sha256((directory / name).read_bytes()).hexdigest()
        if recorded != current:
            stale = True
    return {**result, "stale": stale}


def media_path(value: str, directory: Path) -> Path:
    """Resolve relative media references against the project directory."""
    path = Path(value)
    return path if path.is_absolute() else directory / path


def _project_media_path(directory: Path, path: Path) -> str:
    """Record media that lives inside the project as a project-relative path.

    A moved project and its undo history then carry no machine paths.
    """
    resolved = path.expanduser().resolve()
    try:
        return str(resolved.relative_to(directory.resolve()))
    except ValueError:
        return str(resolved)


def directory_issues(directory: Path, project: JsonObject) -> list[dict[str, object]]:
    """Report missing project media and scene modules that do not parse."""
    issues: list[dict[str, object]] = []
    for key in ("audio_path", "background_path"):
        value = project["media"].get(key)
        if isinstance(value, str) and value and not media_path(value, directory).is_file():
            issues.append({"kind": "missing_media", "path": value})
    roots: tuple[str, ...] = ("scenes", "data")
    if "scene_build" in project:
        from beatwright.project.scene_build import CodeBuildConfig

        try:
            roots = CodeBuildConfig.parse(project["scene_build"]).roots
        except ValueError, TypeError:
            roots = ()
    for root in roots:
        base = directory / root
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.py")):
            try:
                compile(path.read_text(encoding="utf-8"), str(path), "exec")
            except (OSError, SyntaxError, UnicodeDecodeError) as error:
                line = error.lineno if isinstance(error, SyntaxError) else None
                message = (
                    f"{type(error).__name__}: {error.msg}"
                    if isinstance(error, SyntaxError)
                    else str(error)
                )
                issues.append(
                    {
                        "kind": "scene_syntax",
                        "scene_file": path.relative_to(directory).as_posix(),
                        "line": line,
                        "message": message,
                    }
                )
    return issues


def project_issues(directory: Path) -> list[dict[str, object]]:
    """Return all validation issues for records, missing media and scene syntax."""
    project, _ = load_project(directory)
    return [*snapshot(directory)["issues"], *directory_issues(directory, project)]


def snapshot(
    directory: Path,
    *,
    sources: CapturedSources | None = None,
    sources_checked: bool = False,
) -> JsonObject:
    """Read the project, lyrics, cue display windows, and validation issues together.

    Args:
        directory: The project directory to read.
        sources: Current inputs, if captured. Use them to check whether the
            registered timeline and last delivery still match the project's
            sources and records.
        sources_checked: The caller attempted to capture the current sources.
    """
    project, lyrics = load_project(directory)
    clock = project_clock(project)
    cue_windows = {}
    for phrase in lyrics["phrases"]:
        for word in phrase["words"]:
            entry, exit_ms = word_window(word, clock)
            cue_windows[word["id"]] = {"entry_ms": entry, "exit_ms": exit_ms}
    history = project.pop("history")
    result = {
        "project": project,
        "lyrics": lyrics,
        "cue_windows": cue_windows,
        "issues": validate(project, lyrics),
        "history": {
            "undo_count": len(history["undo"]),
            "redo_count": len(history["redo"]),
            "limit": HISTORY_LIMIT,
        },
        "legacy_history": is_legacy_history(history),
        "timeline": timeline_status(
            project, lyrics, sources, sources_checked=sources_checked, directory=directory
        ),
        "delivery": delivery_status(directory, project, sources),
    }
    return result


def _timeline_files(current: Path, registration: object) -> set[str] | None:
    """Only remove files named by the registered publication after a successful swap."""
    if current.is_symlink() or not current.is_dir():
        raise ValueError("Move the existing timeline path aside before compiling")
    names = {item.name for item in current.iterdir()}
    if not names:
        return set()
    manifest = current / "manifest.json"
    if manifest.is_symlink() or not manifest.is_file() or manifest.stat().st_size > 4 * 1024**2:
        raise ValueError("Move the existing timeline directory aside before compiling")
    raw = manifest.read_bytes()
    data = json.loads(raw)
    if not isinstance(data, dict) or not isinstance(data.get("pages"), list):
        raise ValueError(
            "Unrecognized timeline manifest. Move the directory aside before compiling"
        )
    allowed = {"manifest.json"}
    if data.get("kind") == "connected_paths":
        pages = [*data["pages"], data.get("panorama")]
        allowed.update(
            f"{page['sha256']}.bwp" for page in pages if isinstance(page, dict) and "sha256" in page
        )
    else:
        allowed.update(("artwork-manifest.json", "page-inputs.json", ".verified.json"))
        allowed.update(
            f"{page['gzip_sha256']}.json.gz"
            for page in data["pages"]
            if isinstance(page, dict) and "gzip_sha256" in page
        )
    for name in names:
        path = current / name
        if name not in allowed or path.is_symlink() or not path.is_file():
            raise ValueError(f"Move {path} out of the timeline directory before compiling")
    # Preserve a different generation after undo, or a damaged manifest,
    # rather than deleting an unregistered directory.
    if (
        not isinstance(registration, dict)
        or registration.get("directory") != "timeline"
        or hashlib.sha256(raw).hexdigest() != registration.get("sha256")
    ):
        return None
    return names


@contextmanager
def _install_timeline(directory: Path, staged: Path | None, registration: object) -> Iterator[None]:
    """Keep the previous directory until its replacement has a committed journal."""
    if staged is None:
        yield
        return
    current = directory / "timeline"
    prior = directory / f".previous-timeline-{uuid.uuid4().hex}"
    installed = False
    disposable = None
    if current.exists() or current.is_symlink():
        disposable = _timeline_files(current, registration)
        current.rename(prior)
    try:
        staged.rename(current)
        installed = True
        yield
    except BaseException:
        # Once the journal exists, the next load completes the new revision.
        if not (directory / ".transaction.json").exists():
            if installed:
                current.rename(staged)
            if prior.exists():
                prior.rename(current)
        raise
    if disposable is not None:
        try:
            for name in disposable:
                (prior / name).unlink(missing_ok=True)
            prior.rmdir()
        except OSError:
            # The journal is committed. Leave unexpected files in the backup.
            pass


def _commit(
    directory: Path,
    project: JsonObject,
    lyrics: JsonObject,
    expected_revision: int,
    kind: str = "edit",
    record_history: bool = True,
    *,
    staged_timeline: Path | None = None,
    timeline_sources: Callable[[], CapturedSources] | None = None,
    staged_art: AbstractContextManager[None] | None = None,
) -> EditReceipt:
    if type(expected_revision) is not int or expected_revision < 0:
        raise ValueError("expected_revision must be a nonnegative integer")
    _sync_repeat_links(project, lyrics)
    with _project_lock(directory):
        current, current_lyrics = _load_unlocked(directory)
        if current["revision"] != expected_revision:
            raise ConflictError(
                f"Expected revision {expected_revision}, current revision {current['revision']}"
            )
        if staged_timeline is not None:
            # Python source can change without advancing the project revision.
            if timeline_sources is None:
                raise ValueError("Missing source check for staged timeline")
            actual = _current_source_sha256(current, timeline_sources())
            if actual != project["compiled_timeline"]["source_sha256"]:
                raise StaleTimelineError("Source files changed during compilation. Compile again.")
        issues = validate(project, lyrics)
        invalid = [issue for issue in issues if issue["kind"] != "core_overlap"]
        if invalid:
            raise ValueError(f"Invalid edit: {invalid[0]}")
        if record_history:
            current_history = cast(JsonObject, current["history"])
            normalize_history(current_history)
            history = deepcopy(current_history)
            history["undo"].append(
                {
                    "kind": kind,
                    "revision": expected_revision + 1,
                    "before": diff_state(project, lyrics, current, current_lyrics),
                    "after": diff_state(current, current_lyrics, project, lyrics),
                    "before_sha256": state_sha256(current, current_lyrics),
                    "after_sha256": state_sha256(project, lyrics),
                }
            )
            history["redo"] = []
            dropped = trim_history(history)
            project["history"] = history
        else:
            history_value = project.get("history")
            dropped = 0
            if isinstance(history_value, dict):
                history = cast(JsonObject, history_value)
                normalize_history(history)
                dropped = trim_history(history)
        revision = expected_revision + 1
        project["revision"] = lyrics["revision"] = revision
        # A committed journal lets the next reader complete an interrupted
        # two-file replacement without guessing which file is authoritative.
        _atomic_copy(directory / "project.json", directory / ".project.backup.json")
        _atomic_copy(directory / "lyrics.json", directory / ".lyrics.backup.json")
        journal = directory / ".transaction.json"
        with (
            _install_timeline(directory, staged_timeline, current.get("compiled_timeline")),
            staged_art if staged_art is not None else nullcontext(),
        ):
            _write_json(
                journal,
                {
                    "project": project,
                    "lyrics": lyrics,
                    "sha256": state_sha256(project, lyrics),
                    "base": {
                        "project": _record_hash(directory / ".project.backup.json"),
                        "lyrics": _record_hash(directory / ".lyrics.backup.json"),
                    },
                },
                compact=True,
            )
        _write_json(directory / "lyrics.json", lyrics)
        _write_json(directory / "project.json", project)
        journal.unlink()
        return {"revision": revision, "issues": issues, "history_dropped": dropped}


class ConflictError(ValueError):
    """The project changed after the caller read the expected revision."""


class StaleTimelineError(ValueError):
    """The registered compiled timeline no longer matches the project."""


class MissingMedia(ValueError):
    """A declared media path does not exist on disk."""

    def __init__(self: Self, role: str, path: Path) -> None:
        self.role, self.path = role, path
        super().__init__(f"Project {role} is missing: {path}")


TRACK_ROLES = {"lead", "harmony", "duet", "choir", "other"}


def _track_fields(changes: JsonObject) -> JsonObject:
    allowed = {"name", "color", "role", "language", "visible"}
    unknown = set(changes) - allowed
    if unknown:
        raise ValueError(f"Unknown track field {sorted(unknown)[0]}")
    result = dict(changes)
    if "name" in result:
        name = result["name"]
        if not isinstance(name, str) or not 0 < len(name.strip()) <= 80:
            raise ValueError("Track name must be 1-80 characters")
        result["name"] = name.strip()
    if "color" in result and (
        not isinstance(result["color"], str)
        or not re.fullmatch(r"#[0-9a-fA-F]{6}", result["color"])
    ):
        raise ValueError("Track color must be a six-digit hex color")
    if "role" in result and (
        not isinstance(result["role"], str) or result["role"] not in TRACK_ROLES
    ):
        raise ValueError("Track role must be lead, harmony, duet, choir, or other")
    if "language" in result:
        language = result["language"]
        if language == "":
            result["language"] = None
        elif language is not None and (
            not isinstance(language, str)
            or not re.fullmatch(r"[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8}){0,3}", language)
        ):
            raise ValueError("Track language must be a short language tag, such as en or pt-BR")
    if "visible" in result and type(result["visible"]) is not bool:
        raise ValueError("Track visibility must be true or false")
    return result


def add_track(
    directory: Path,
    expected_revision: int,
    name: str,
    color: str = "#77bfff",
    role: str = "lead",
    language: str | None = None,
    visible: bool = True,
) -> JsonObject:
    """Append a lyric track and return its assigned ID with the new revision."""
    project, lyrics = load_project(directory)
    fields = _track_fields(
        {
            "name": name,
            "color": color,
            "role": role,
            "language": language,
            "visible": visible,
        }
    )
    track = {"id": new_id(), **fields}
    project["tracks"].append(track)
    result = _commit(directory, project, lyrics, expected_revision, "add_track")
    return {**result, "track": track}


def patch_track(
    directory: Path, expected_revision: int, track_id: str, changes: JsonObject
) -> JsonObject:
    """Update writable track metadata while retaining cue membership."""
    project, lyrics = load_project(directory)
    track = next((item for item in project["tracks"] if item["id"] == track_id), None)
    if track is None:
        raise ValueError("Unknown track")
    track.update(_track_fields(changes))
    result = _commit(directory, project, lyrics, expected_revision, "patch_track")
    return {**result, "track": track}


def relink_source(directory: Path, expected_revision: int, source_path: Path) -> JsonObject:
    """Point an imported project at its stored source difficulty."""
    project, lyrics = load_project(directory)
    source = project.get("source")
    if not isinstance(source, dict) or source.get("adapter") != "osu":
        raise ValueError("Only an imported osu! project has a source difficulty")
    source["source_path"] = _project_media_path(directory, source_path)
    result = _commit(directory, project, lyrics, expected_revision, "relink_source")
    return {**result, "source_path": source["source_path"]}


def relink_audio(directory: Path, expected_revision: int, audio: Path) -> JsonObject:
    """Point the project at an existing local audio file."""
    audio = audio.expanduser().resolve()
    if not audio.is_file():
        raise ValueError("Choose an existing audio file")
    project, lyrics = load_project(directory)
    stored = _project_media_path(directory, audio)
    project["media"]["audio_path"] = stored
    result = _commit(directory, project, lyrics, expected_revision, "relink_audio")
    return {**result, "audio_path": stored}


def relink_background(directory: Path, expected_revision: int, background: Path) -> JsonObject:
    """Point the project at artwork after confirming that it decodes."""
    background = background.expanduser().resolve()
    if not background.is_file():
        raise ValueError("Choose an existing background image")
    try:
        with Image.open(background) as image:
            if image.format not in {"PNG", "JPEG", "WEBP", "BMP"}:
                raise ValueError("Background must be a PNG, JPEG, WebP, or BMP image")
            image.verify()
    except OSError as error:
        raise ValueError("Background image cannot be read") from error
    project, lyrics = load_project(directory)
    stored = _project_media_path(directory, background)
    project["media"]["background_path"] = stored
    result = _commit(directory, project, lyrics, expected_revision, "relink_background")
    return {**result, "background_path": stored}


def put_project_settings(
    directory: Path, expected_revision: int, changes: JsonObject
) -> JsonObject:
    """Update the project name, snap grid, or logical canvas."""
    if (
        not isinstance(changes, dict)
        or not changes
        or set(changes) - {"name", "snap_divisor", "canvas"}
    ):
        raise ValueError("Settings may change only project name, timing grid and canvas")
    project, lyrics = load_project(directory)
    if "name" in changes:
        name = changes["name"]
        if not isinstance(name, str) or not 0 < len(name.strip()) <= 120:
            raise ValueError("Project name must be 1-120 characters")
        project["name"] = name.strip()
    if "snap_divisor" in changes:
        divisor = changes["snap_divisor"]
        if type(divisor) is not int or divisor not in SNAP_DIVISORS:
            raise ValueError("Default snap subdivision must be 1, 2, 3, 4, 6, 8, 12, or 16")
        project.setdefault("settings", {})["snap_divisor"] = divisor
    if "canvas" in changes:
        project["canvas"] = validate_canvas(changes["canvas"])
    result = _commit(directory, project, lyrics, expected_revision, "project_settings")
    return {
        **result,
        "name": project["name"],
        "snap_divisor": project["settings"]["snap_divisor"],
    }


def move_track(
    directory: Path, expected_revision: int, track_id: str, direction: str | int
) -> JsonObject:
    """Move a lyric track up, down or to a zero-based position in one edit."""
    if type(direction) is not int and direction not in ("up", "down"):
        raise ValueError("Track direction must be up or down")
    project, lyrics = load_project(directory)
    index = next((i for i, track in enumerate(project["tracks"]) if track["id"] == track_id), None)
    if index is None:
        raise ValueError("Unknown track")
    destination = (
        direction if isinstance(direction, int) else index + (-1 if direction == "up" else 1)
    )
    if not 0 <= destination < len(project["tracks"]):
        raise ValueError("Track is already at the edge")
    if index == destination:
        raise ValueError("Track is already in that position")
    project["tracks"].insert(destination, project["tracks"].pop(index))
    result = _commit(directory, project, lyrics, expected_revision, "move_track")
    return {**result, "track_ids": [track["id"] for track in project["tracks"]]}


def remove_track(
    directory: Path, expected_revision: int, track_id: str, remove_phrases: bool = False
) -> JsonObject:
    """Remove a track, requiring explicit permission to remove its phrases."""
    project, lyrics = load_project(directory)
    if track_id not in {track["id"] for track in project["tracks"]}:
        raise ValueError("Unknown track")
    removed = [phrase for phrase in lyrics["phrases"] if phrase["track_id"] == track_id]
    if removed and not remove_phrases:
        raise ValueError(
            f"Track contains {len(removed)} phrases. To continue, confirm their removal"
        )
    project["tracks"] = [track for track in project["tracks"] if track["id"] != track_id]
    lyrics["phrases"] = [phrase for phrase in lyrics["phrases"] if phrase["track_id"] != track_id]
    lyrics["reimport_pending"] = [
        item for item in lyrics["reimport_pending"] if item["track_id"] != track_id
    ]
    result = _commit(directory, project, lyrics, expected_revision, "remove_track")
    return {**result, "removed_phrase_count": len(removed)}


def import_lyrics(
    directory: Path, expected_revision: int, track_id: str, source: Path, anchor_ms: int = 0
) -> JsonObject:
    """Import a local text file and propose cue times on the project grid."""
    limit = 1024 * 1024
    with source.open("rb") as handle:
        raw = handle.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("Lyric file exceeds 1 MiB")
    return import_lyrics_bytes(
        directory,
        expected_revision,
        track_id,
        raw,
        anchor_ms,
        str(source.resolve()),
    )


def _import_track(project: JsonObject, name: str, language: str | None = None) -> str:
    """Create the destination in the import's revision, so Undo removes both."""
    names = {track["name"] for track in project["tracks"]}
    label = name
    suffix = 2
    while label in names:
        label = f"{name} {suffix}"
        suffix += 1
    track_id = new_id()
    project["tracks"].append(
        {
            "id": track_id,
            "name": label,
            "language": language,
            "role": "lead",
            "color": "#77bfff",
            "visible": True,
        }
    )
    return track_id


def import_lyrics_text(
    directory: Path,
    expected_revision: int,
    track_id: str | None,
    text: str,
    anchor_ms: int = 0,
    source_name: str = "browser import",
    *,
    split_mode: str = "whitespace",
) -> JsonObject:
    """Import phrase-per-line text and propose cue times from the given anchor."""
    return import_lyrics_bytes(
        directory,
        expected_revision,
        track_id,
        text.encode("utf-8"),
        anchor_ms,
        source_name,
        split_mode=split_mode,
    )


def _store_source(directory: Path, track_id: str, raw: bytes) -> str:
    """Write one content-addressed lyric source atomically and return its digest."""
    digest = hashlib.sha256(raw).hexdigest()
    destination = directory / "sources" / "lyrics" / f"{track_id}-{digest[:12]}.txt"
    destination.parent.mkdir(parents=True, exist_ok=True)
    if not destination.exists():
        temporary = destination.with_name(f".{destination.name}.{new_id()}.tmp")
        try:
            temporary.write_bytes(raw)
            os.replace(temporary, destination)
        finally:
            temporary.unlink(missing_ok=True)
    return digest


def import_lyrics_bytes(
    directory: Path,
    expected_revision: int,
    track_id: str | None,
    raw: bytes,
    anchor_ms: int = 0,
    source_name: str = "",
    *,
    split_mode: str = "whitespace",
) -> JsonObject:
    """Preserve the source bytes and append proposed cues on the project grid."""
    if split_mode not in SPLIT_MODES:
        raise ValueError("Split mode must be whitespace or character")
    project, lyrics = load_project(directory)
    if track_id is None:
        track_id = _import_track(project, "Lyrics")
    elif track_id not in {track["id"] for track in project["tracks"]}:
        raise ValueError("Unknown track")
    text = raw.decode("utf-8-sig")
    lines = [
        (index, line.strip()) for index, line in enumerate(text.splitlines(), 1) if line.strip()
    ]
    if not lines:
        raise ValueError("No nonempty lyric lines")
    source_hash = _store_source(directory, track_id, raw)
    clock = MusicalClock([TempoChange.from_dict(item) for item in project["tempo_map"]])
    cursor = int(anchor_ms)
    phrases = []
    for line_number, line in lines:
        tokens = _lyric_tokens(line, split_mode)
        words = []
        for token in tokens:
            onset = clock.snap(cursor, 2)
            pulse = clock.change_at(onset).pulse_ms
            release = max(onset + 1, clock.snap(onset + pulse / 2, 2))
            words.append(
                {
                    "id": new_id(),
                    "text": token,
                    "onset_ms": onset,
                    "release_ms": release,
                    "lead_in_ms": 0,
                    "lead_out_ms": 0,
                    "fade_in_ms": 0,
                    "fade_out_ms": 0,
                    "review_status": "proposed",
                    "evidence": {"method": "grid_proposal"},
                }
            )
            cursor = max(release, clock.snap(onset + pulse, 2))
        phrases.append(
            {
                "id": new_id(),
                "track_id": track_id,
                "section_id": None,
                "source_line": line_number,
                "source_hash": source_hash,
                "source_name": source_name,
                "split_mode": split_mode,
                "words": words,
            }
        )
        cursor += int(clock.change_at(cursor).pulse_ms)
    lyrics["phrases"].extend(phrases)
    result = _commit(directory, project, lyrics, expected_revision, "import_lyrics")
    return {**result, "phrase_ids": [phrase["id"] for phrase in phrases]}


def import_timing(
    directory: Path, expected_revision: int, track_id: str, source: Path
) -> JsonObject:
    """Import lyric timings. Automatic cues snap to the project grid."""
    limit = 1024 * 1024
    with source.open("rb") as handle:
        raw = handle.read(limit + 1)
    return import_timing_bytes(
        directory, expected_revision, track_id, raw, source_name=str(source.resolve())
    )


def _alignment_source(
    value: object, project: JsonObject, directory: Path, *, local_only: bool
) -> JsonObject:
    if not isinstance(value, dict) or set(value) != {"language", "audio_sha256"}:
        raise ValueError("Alignment needs a language and audio_sha256")
    if value["language"] not in ("en", "ja", "pt-BR"):
        raise ValueError("Alignment language must be en, ja or pt-BR")
    digest = value["audio_sha256"]
    if not isinstance(digest, str) or not re.fullmatch("[a-f0-9]{64}", digest):
        raise ValueError("Invalid alignment audio_sha256")
    audio = project["media"].get("audio_path")
    if not audio:
        raise ValueError("Link the recording used for alignment first")
    path = media_path(audio, directory).resolve()
    if local_only and not path.is_relative_to(directory.resolve()):
        raise ValueError("The editor needs the recording inside the project directory")
    if not path.is_file():
        raise ValueError("The recording used for alignment is missing")
    with path.open("rb") as handle:
        if hashlib.file_digest(handle, "sha256").hexdigest() != digest:
            raise ValueError("These timings belong to a different recording")
    return {"method": "alignment", **value}


def import_timing_bytes(
    directory: Path,
    expected_revision: int,
    track_id: str | None,
    raw: bytes,
    *,
    source_name: str,
    local_only: bool = False,
    divisor: int | None = None,
) -> JsonObject:
    """Validate all cues before appending a timing file in one undoable revision."""
    if len(raw) > 1024 * 1024:
        raise ValueError("Timing file exceeds 1 MiB")

    def unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
        document: dict[str, object] = {}
        for key, value in pairs:
            if key in document:
                raise ValueError(f"Duplicate timing field {key}")
            document[key] = value
        return document

    try:
        data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique_fields)
    except RecursionError as error:
        raise ValueError("Timing file exceeds the JSON nesting limit") from error
    if (
        type(data) is not dict
        or set(data) - {"alignment"} != {"schema_version", "phrases"}
        or type(data["schema_version"]) is not int
        or data["schema_version"] != 1
        or type(data["phrases"]) is not list
        or not data["phrases"]
    ):
        raise ValueError("Timing file requires schema_version 1 and nonempty phrases")
    project, lyrics = load_project(directory)
    if project["revision"] != expected_revision:
        raise ConflictError(
            f"Expected revision {expected_revision}, current revision {project['revision']}"
        )
    if track_id is not None and track_id not in {track["id"] for track in project["tracks"]}:
        raise ValueError("Unknown track")
    source_hash = hashlib.sha256(raw).hexdigest()
    if any(
        phrase["track_id"] == track_id and phrase.get("source_hash") == source_hash
        for phrase in lyrics["phrases"]
    ):
        raise ValueError("Timing file is already imported on this track")

    alignment = None
    if "alignment" in data:
        if any(phrase["track_id"] == track_id for phrase in lyrics["phrases"]):
            raise ValueError("Choose an empty track for automatic timings")
        alignment = _alignment_source(data["alignment"], project, directory, local_only=local_only)
    if track_id is None:
        track_id = _import_track(
            project,
            "Automatic timing" if alignment else "Timed lyrics",
            alignment["language"] if alignment else None,
        )
    elif alignment:
        destination = next(track for track in project["tracks"] if track["id"] == track_id)
        if not destination["language"]:
            destination["language"] = alignment["language"]
    phrases = _timing_phrases(data["phrases"], track_id, source_hash, source_name, alignment)
    if alignment is not None:
        quantize_alignment(
            project_clock(project),
            [word for row in phrases for word in row["words"]],
            timing_divisor(project, divisor),
        )
    lyrics["phrases"].extend(phrases)
    result = _commit(directory, project, lyrics, expected_revision, "import_timing")
    return {**result, "phrase_ids": [phrase["id"] for phrase in phrases]}


def _timing_phrases(
    rows: list[object],
    track_id: str,
    source_hash: str,
    source_name: str,
    alignment: JsonObject | None,
) -> list[JsonObject]:
    fields = {"text", "onset_ms", "release_ms"}
    if alignment is not None:
        fields.add("flags")
    previous_end = 0
    phrases = []
    word_count = 0
    for index, cues in enumerate(rows, 1):
        if type(cues) is not list or not cues:
            raise ValueError(f"Timing phrase {index} requires a nonempty list of cues")
        word_count += len(cues)
        if word_count > 4096:
            raise ValueError("Timing file exceeds 4096 cues")
        words = []
        for cue in cues:
            if type(cue) is not dict or set(cue) != fields:
                raise ValueError(f"Timing phrase {index} has invalid cue fields")
            word = _new_word(cue["text"], cue["onset_ms"], cue["release_ms"])
            word["text"].encode("utf-8")
            if max(abs(word["onset_ms"]), abs(word["release_ms"])) >= 2**53:
                raise ValueError("Timing anchors must be exact browser-safe integers")
            word["review_status"] = "proposed"
            word["evidence"] = {"method": "explicit_timing_import"}
            if alignment is not None:
                if word["onset_ms"] < previous_end:
                    raise ValueError("Automatic timings must be nonnegative and cannot overlap")
                previous_end = word["release_ms"]
                flags = cue["flags"]
                if (
                    not isinstance(flags, list)
                    or any(
                        not isinstance(flag, str) or flag not in ALIGNMENT_FLAGS for flag in flags
                    )
                    or len(flags) != len(set(flags))
                ):
                    raise ValueError(f"Timing phrase {index} has invalid review flags")
                word["evidence"] = {**alignment, "flags": flags}
            words.append(word)
        phrases.append(
            {
                "id": new_id(),
                "track_id": track_id,
                "section_id": None,
                "source_line": index,
                "source_hash": source_hash,
                "source_name": source_name,
                "source_format": EXPLICIT_TIMING_FORMAT,
                "words": words,
            }
        )
    return phrases


def patch_word(
    directory: Path, expected_revision: int, word_id: str, changes: JsonObject
) -> JsonObject:
    """Update one word's text, cue timing, display envelope, or review status."""
    allowed = {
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
    }
    if not changes or set(changes) - allowed:
        raise ValueError("Unsupported or empty word patch")
    project, lyrics = load_project(directory)
    phrase, _, word = _find_word(lyrics, word_id)
    updated = {**word, **changes}
    for direction in ("in", "out"):
        beat_key = f"lead_{direction}_beats"
        ms_key = f"lead_{direction}_ms"
        if beat_key in changes:
            if changes[beat_key] is None:
                updated.pop(beat_key, None)
            else:
                if ms_key in changes and changes[ms_key] != 0:
                    raise ValueError(f"{ms_key} must be zero when using beats")
                updated[beat_key] = str(lead_beats(changes[beat_key]))
                updated[ms_key] = 0
        elif ms_key in changes:
            updated.pop(beat_key, None)
    if not isinstance(updated["text"], str) or not updated["text"].strip():
        raise ValueError("Word text cannot be empty")
    for field in allowed - {"text", "review_status", "lead_in_beats", "lead_out_beats"}:
        if type(updated[field]) is not int:
            raise ValueError(f"{field} must be an integer")
    for edge in ("onset_ms", "release_ms"):
        if edge in changes and updated[edge] != word[edge]:
            require_tick(project_clock(project), word, updated[edge])
    if updated["release_ms"] <= updated["onset_ms"]:
        raise ValueError("Release must follow onset")
    if any(updated[key] < 0 for key in ("lead_in_ms", "lead_out_ms", "fade_in_ms", "fade_out_ms")):
        raise ValueError("Lead and fade durations cannot be negative")
    if updated["review_status"] not in ("proposed", "reviewed"):
        raise ValueError("Unknown review status")
    review_changed = any(
        key in changes and updated[key] != word[key] for key in ("text", "onset_ms", "release_ms")
    )
    override_fields = {field for field in REPEAT_FIELDS if updated.get(field) != word.get(field)}
    if review_changed or (
        changes.get("review_status") == "reviewed" and word["review_status"] != "reviewed"
    ):
        override_fields = set(REPEAT_FIELDS)
    word.clear()
    word.update(updated)
    _add_repeat_overrides(phrase, word_id, override_fields)
    if review_changed:
        word["review_status"] = "reviewed"
    return cast(JsonObject, _commit(directory, project, lyrics, expected_revision, "patch_word"))


def move_words(
    directory: Path,
    expected_revision: int,
    word_ids: list[str],
    delta_ms: int,
    *,
    divisor: int | None = None,
) -> JsonObject:
    """Move selected cue cores together in one revision and undo step."""
    if not word_ids or len(word_ids) != len(set(word_ids)):
        raise ValueError("Move needs distinct word IDs")
    if type(delta_ms) is not int:
        raise ValueError("Move offset must be integer milliseconds")
    project, lyrics = load_project(directory)
    selected = {
        word["id"]: word
        for phrase in lyrics["phrases"]
        for word in phrase["words"]
        if word["id"] in word_ids
    }
    if len(selected) != len(word_ids):
        raise ValueError("Unknown word in selection")
    if project["revision"] != expected_revision:
        raise ConflictError(
            f"Expected revision {expected_revision}, current revision {project['revision']}"
        )
    clock = project_clock(project)
    grid = timing_divisor(project, divisor)
    changed: set[str] = set()
    for word in selected.values():
        before = (word["onset_ms"], word["release_ms"])
        if not delta_ms:
            continue
        if (word.get("evidence") or {}).get("method") == "alignment":
            move_on_grid(clock, word, delta_ms, grid)
        else:
            word["onset_ms"] += delta_ms
            word["release_ms"] += delta_ms
        if before != (word["onset_ms"], word["release_ms"]):
            changed.add(word["id"])
    moved_ids = [key for key in word_ids if key in changed]
    if not moved_ids:
        return {
            "revision": expected_revision,
            "issues": validate(project, lyrics),
            "history_dropped": 0,
            "word_ids": [],
            "moved_count": 0,
            "delta_ms": delta_ms,
        }
    whole_linked_ids: set[str] = set()
    for phrase in lyrics["phrases"]:
        if not phrase.get("repeat_link"):
            continue
        moved = [word for word in phrase["words"] if word["id"] in changed]
        if not moved:
            continue
        if len(moved) == len(phrase["words"]):
            phrase["repeat_link"]["anchor_ms"] += delta_ms
            whole_linked_ids.update(word["id"] for word in moved)
        else:
            for word in moved:
                _add_repeat_overrides(phrase, word["id"], set(REPEAT_FIELDS))
    for key in changed - whole_linked_ids:
        selected[key]["review_status"] = "reviewed"
    result = _commit(directory, project, lyrics, expected_revision, "move_words")
    return {**result, "word_ids": moved_ids, "moved_count": len(moved_ids), "delta_ms": delta_ms}


def put_sections(directory: Path, expected_revision: int, sections: list[JsonObject]) -> JsonObject:
    """Replace the primary sections with nonoverlapping time ranges."""
    project, lyrics = load_project(directory)
    if any(
        not item.get("label")
        or type(item.get("start_ms")) is not int
        or type(item.get("end_ms")) is not int
        or item["end_ms"] <= item["start_ms"]
        for item in sections
    ):
        raise ValueError("Each section needs a label and increasing integer times")
    normalized = [
        {
            "id": item.get("id") or new_id(),
            "label": item["label"],
            "start_ms": item["start_ms"],
            "end_ms": item["end_ms"],
        }
        for item in sections
    ]
    if len({item["id"] for item in normalized}) != len(normalized):
        raise ValueError("Duplicate section ID")
    normalized.sort(key=lambda item: item["start_ms"])
    if any(a["end_ms"] > b["start_ms"] for a, b in pairwise(normalized)):
        raise ValueError("Primary sections cannot overlap")
    if any(
        phrase.get("section_id") and phrase["section_id"] not in {s["id"] for s in normalized}
        for phrase in lyrics["phrases"]
    ):
        raise ValueError("A removed section is still referenced by lyrics")
    project["sections"] = normalized
    return cast(JsonObject, _commit(directory, project, lyrics, expected_revision, "put_sections"))


def put_tempo_map(
    directory: Path, expected_revision: int, changes: list[TempoChange], rationale: str
) -> JsonObject:
    """Replace tempo anchors and record the reason when replacing imported timing."""
    project, lyrics = load_project(directory)
    if project["source"].get("adapter") != "manual" and not rationale.strip():
        raise ValueError("Changing an imported tempo map requires a rationale")
    clock = MusicalClock(changes)
    project["tempo_map"] = [change.to_dict() for change in clock.changes]
    project["tempo_policy"] = {"source": "manual", "rationale": rationale.strip()}
    return cast(JsonObject, _commit(directory, project, lyrics, expected_revision, "put_tempo_map"))


def put_output_profile(
    directory: Path, expected_revision: int, target: str, profile: JsonObject
) -> JsonObject:
    """Persist delivery settings for one target without target rules in core data."""
    if not re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", target):
        raise ValueError("Output target needs a short stable ID")
    if not isinstance(profile, dict):
        raise ValueError("Output profile must be an object")
    encoded = json.dumps(profile, sort_keys=True, allow_nan=False)
    if len(encoded.encode("utf-8")) > 8192:
        raise ValueError("Output profile is too large")
    project, lyrics = load_project(directory)
    current = project.setdefault("settings", {}).setdefault("output_profiles", {}).get(target)
    if current == profile:
        if project["revision"] != expected_revision:
            raise ConflictError(
                f"Expected revision {expected_revision}, current revision {project['revision']}"
            )
        receipt: EditReceipt = {
            "revision": project["revision"],
            "issues": validate(project, lyrics),
            "history_dropped": 0,
        }
        return {**receipt, "unchanged": True}
    project["settings"]["output_profiles"][target] = deepcopy(profile)
    return cast(
        JsonObject, _commit(directory, project, lyrics, expected_revision, f"put_{target}_profile")
    )


def _find_word(lyrics: JsonObject, word_id: str) -> tuple[JsonObject, int, JsonObject]:
    for phrase in lyrics["phrases"]:
        for index, word in enumerate(phrase["words"]):
            if word["id"] == word_id:
                return phrase, index, word
    raise ValueError(f"Unknown word {word_id}")


def _new_word(text: str, onset_ms: int, release_ms: int) -> JsonObject:
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Word text cannot be empty")
    if type(onset_ms) is not int or type(release_ms) is not int or release_ms <= onset_ms:
        raise ValueError("Word needs increasing integer onset and release")
    return {
        "id": new_id(),
        "text": text.strip(),
        "onset_ms": onset_ms,
        "release_ms": release_ms,
        "lead_in_ms": 0,
        "lead_out_ms": 0,
        "fade_in_ms": 0,
        "fade_out_ms": 0,
        "review_status": "reviewed",
        "evidence": {"method": "manual"},
    }


def _edge_tick(clock: MusicalClock, edge: int, direction: int, divisor: int) -> int:
    """Round an existing boundary outwards when it falls between grid points."""
    return edge if clock.snap(edge, divisor) == edge else clock.step(edge, direction, divisor)


def insert_lyric_line(
    directory: Path,
    expected_revision: int,
    track_id: str | None,
    text: str,
    start_ms: int,
    *,
    split_mode: str = "whitespace",
    divisor: int | None = None,
) -> JsonObject:
    """Place one line in a gap, allocating one active grid interval per cue."""
    project, lyrics = load_project(directory)
    grid = timing_divisor(project, divisor)
    clock = project_clock(project)
    if len(text.splitlines()) != 1 or not text.strip():
        raise ValueError("Enter one line of lyrics")
    tokens = _lyric_tokens(text, split_mode)
    if not 1 <= len(tokens) <= 256:
        raise ValueError("A line needs 1 to 256 cues")
    if track_id is None:
        track_id = _import_track(project, "Lyrics")
    elif not any(t["id"] == track_id and t["visible"] for t in project["tracks"]):
        raise ValueError("Choose a visible track")
    start = clock.snap(start_ms, grid)
    if start < 0:
        start = clock.step(-1, 1, grid)
    cursor = start
    words = []
    for token in tokens:
        end = clock.step(cursor, 1, grid)
        words.append(_new_word(token, cursor, end))
        cursor = end
    position = len(lyrics["phrases"])
    for i, other in enumerate(lyrics["phrases"]):
        if other["track_id"] != track_id or not other["words"]:
            continue
        first = min(word["onset_ms"] for word in other["words"])
        last = max(word["release_ms"] for word in other["words"])
        if first < cursor and last > start:
            raise ValueError(
                "This overlaps another line. Choose a free start, a finer grid or a different track."
            )
        if first >= cursor:
            position = min(position, i)
    phrase = {
        "id": new_id(),
        "track_id": track_id,
        "section_id": None,
        "source_line": None,
        "source_hash": None,
        "source_name": None,
        "split_mode": split_mode,
        "words": words,
    }
    lyrics["phrases"].insert(position, phrase)
    result = _commit(directory, project, lyrics, expected_revision, "insert_lyric_line")
    return {**result, "phrase_id": phrase["id"], "word_id": words[0]["id"]}


def insert_cue(
    directory: Path,
    expected_revision: int,
    word_id: str,
    text: str,
    position: str,
    *,
    divisor: int | None = None,
) -> JsonObject:
    """Add one grid interval beside a cue or explicitly take it from that cue."""
    project, lyrics = load_project(directory)
    phrase, index, anchor = _find_word(lyrics, word_id)
    _guard_repeat_structure(lyrics, phrase)
    if position not in {"before", "after", "start", "end"}:
        raise ValueError("Choose where to insert the cue")
    if len(text.splitlines()) != 1:
        raise ValueError("Enter a single cue")
    grid = timing_divisor(project, divisor)
    clock = project_clock(project)
    before = position in {"before", "start"}
    edge = anchor["onset_ms" if before else "release_ms"]
    if position in {"start", "end"}:
        if clock.snap(edge, grid) != edge:
            raise ValueError("Choose a grid that includes the selected boundary")
        split = clock.step(edge, 1 if before else -1, grid)
        if not anchor["onset_ms"] < split < anchor["release_ms"]:
            raise ValueError("Choose a finer grid to divide this cue")
        start, end = sorted((edge, split))
        anchor["onset_ms" if before else "release_ms"] = split
    elif before:
        end = _edge_tick(clock, edge, -1, grid)
        start = clock.step(end, -1, grid)
    else:
        start = _edge_tick(clock, edge, 1, grid)
        end = clock.step(start, 1, grid)
    if start < 0 or any(
        other["onset_ms"] < end and other["release_ms"] > start
        for line in lyrics["phrases"]
        if line["track_id"] == phrase["track_id"]
        for other in line["words"]
    ):
        raise ValueError(
            "No free grid interval here. Try a finer grid or use part of the selected cue."
        )
    word = _new_word(text, start, end)
    phrase["words"].insert(index if before else index + 1, word)
    result = _commit(directory, project, lyrics, expected_revision, "insert_cue")
    return {**result, "word_id": word["id"]}


def add_word(
    directory: Path,
    expected_revision: int,
    phrase_id: str,
    text: str,
    onset_ms: int,
    release_ms: int,
    after_id: str | None = None,
) -> JsonObject:
    """Insert a timed word in the selected phrase."""
    project, lyrics = load_project(directory)
    phrase = next((p for p in lyrics["phrases"] if p["id"] == phrase_id), None)
    if phrase is None:
        raise ValueError("Unknown phrase")
    _guard_repeat_structure(lyrics, phrase)
    word = _new_word(text, onset_ms, release_ms)
    if after_id is None:
        index = len(phrase["words"])
    else:
        index = next((i + 1 for i, w in enumerate(phrase["words"]) if w["id"] == after_id), -1)
        if index < 0:
            raise ValueError("after_id must belong to the phrase")
    phrase["words"].insert(index, word)
    result = _commit(directory, project, lyrics, expected_revision, "add_word")
    return {**result, "word": word}


def remove_word(directory: Path, expected_revision: int, word_id: str) -> JsonObject:
    """Delete a word from its phrase in one revision."""
    project, lyrics = load_project(directory)
    phrase, index, _ = _find_word(lyrics, word_id)
    _guard_repeat_structure(lyrics, phrase)
    phrase["words"].pop(index)
    return cast(JsonObject, _commit(directory, project, lyrics, expected_revision, "remove_word"))


def remove_words(
    directory: Path,
    expected_revision: int,
    word_ids: list[str],
    *,
    remove_empty_lines: bool = False,
) -> JsonObject:
    """Delete a selection of words in one revision and one undo step."""
    if not word_ids or len(word_ids) != len(set(word_ids)):
        raise ValueError("Remove needs distinct word IDs")
    project, lyrics = load_project(directory)
    targets = set(word_ids)
    found: set[str] = set()
    emptied: set[str] = set()
    for phrase in lyrics["phrases"]:
        removed = [word for word in phrase["words"] if word["id"] in targets]
        if not removed:
            continue
        _guard_repeat_structure(lyrics, phrase)
        found.update(word["id"] for word in removed)
        phrase["words"] = [word for word in phrase["words"] if word["id"] not in targets]
        if remove_empty_lines and not phrase["words"]:
            emptied.add(phrase["id"])
    if found != targets:
        raise ValueError("Unknown word in selection")
    if emptied:
        lyrics["phrases"] = [line for line in lyrics["phrases"] if line["id"] not in emptied]
        lyrics["reimport_pending"] = [
            item for item in lyrics["reimport_pending"] if item["phrase_id"] not in emptied
        ]
    result = _commit(directory, project, lyrics, expected_revision, "remove_words")
    return {**result, "word_ids": word_ids}


def split_word(
    directory: Path,
    expected_revision: int,
    word_id: str,
    split_ms: int,
    first_text: str,
    second_text: str,
) -> JsonObject:
    """Split a cue inside its time span, keeping the first word's ID."""
    project, lyrics = load_project(directory)
    phrase, index, word = _find_word(lyrics, word_id)
    _guard_repeat_structure(lyrics, phrase)
    if type(split_ms) is not int or not word["onset_ms"] < split_ms < word["release_ms"]:
        raise ValueError("Split must fall inside the word core span")
    require_tick(project_clock(project), word, split_ms)
    second = _new_word(second_text, split_ms, word["release_ms"])
    if (word.get("evidence") or {}).get("method") == "alignment":
        second["evidence"] = deepcopy(word["evidence"])
        second["review_status"] = "reviewed"
    second["lead_out_ms"] = word["lead_out_ms"]
    if "lead_out_beats" in word:
        second["lead_out_beats"] = word["lead_out_beats"]
    second["fade_out_ms"] = word["fade_out_ms"]
    word["text"] = first_text.strip()
    if not word["text"]:
        raise ValueError("First split text cannot be empty")
    word["release_ms"] = split_ms
    word["lead_out_ms"] = word["fade_out_ms"] = 0
    word.pop("lead_out_beats", None)
    word["review_status"] = "reviewed"
    phrase["words"].insert(index + 1, second)
    result = _commit(directory, project, lyrics, expected_revision, "split_word")
    return {**result, "first_id": word_id, "second_id": second["id"]}


def merge_words(
    directory: Path, expected_revision: int, first_id: str, second_id: str, text: str | None = None
) -> JsonObject:
    """Join two adjacent cues in a phrase and retain the first word's ID."""
    return merge_selection(directory, expected_revision, [first_id, second_id], text)


def merge_selection(
    directory: Path, expected_revision: int, word_ids: list[str], text: str | None = None
) -> JsonObject:
    """Merge consecutive cues in lyric order, keeping the two outside boundaries."""
    if len(word_ids) < 2 or len(set(word_ids)) != len(word_ids):
        raise ValueError("Select at least two distinct cues")
    project, lyrics = load_project(directory)
    phrase, index, first = _find_word(lyrics, word_ids[0])
    _guard_repeat_structure(lyrics, phrase)
    end = index + len(word_ids)
    words = phrase["words"][index:end]
    if [w["id"] for w in words] != word_ids:
        raise ValueError("Merge requires adjacent words in the same phrase")
    last = words[-1]
    separator = "" if phrase.get("split_mode") == "character" else " "
    merged_text = text.strip() if text is not None else separator.join(w["text"] for w in words)
    if len(merged_text) > 1024:
        raise ValueError("Merged text must be at most 1024 characters")
    if not merged_text:
        raise ValueError("Merged text cannot be empty")
    if last["release_ms"] <= first["onset_ms"]:
        raise ValueError("Merged release must follow onset")
    first["text"] = merged_text
    first["release_ms"] = last["release_ms"]
    first["lead_out_ms"] = last["lead_out_ms"]
    if "lead_out_beats" in last:
        first["lead_out_beats"] = last["lead_out_beats"]
    else:
        first.pop("lead_out_beats", None)
    first["fade_out_ms"] = last["fade_out_ms"]
    first["review_status"] = "reviewed"
    del phrase["words"][index + 1 : end]
    result = _commit(directory, project, lyrics, expected_revision, "merge_words")
    return {**result, "word_id": first["id"]}


def undo(directory: Path, expected_revision: int) -> JsonObject:
    """Restore the previous edit as a new project revision."""
    project, lyrics = load_project(directory)
    history_value = project.get("history")
    if not isinstance(history_value, dict):
        raise ValueError("Project history is unavailable")
    history = cast(JsonObject, history_value)
    normalize_history(history)
    if not history["undo"]:
        raise ValueError("Nothing to undo")
    history = deepcopy(history)
    record = history["undo"].pop()
    # Undo and redo advance the revision. Check the state hash to make sure the
    # patch applies to the current content.
    expected = record.get("after_sha256")
    if expected is not None and expected != state_sha256(project, lyrics):
        raise ConflictError("Project state does not match the history entry")
    apply_history_state(project, lyrics, record["before"])
    history["redo"].append(record)
    project["history"] = history
    result = _commit(directory, project, lyrics, expected_revision, "undo", False)
    return {**result, "undone": record["kind"]}


def redo(directory: Path, expected_revision: int) -> JsonObject:
    """Replay the most recently undone edit as a new project revision."""
    project, lyrics = load_project(directory)
    history_value = project.get("history")
    if not isinstance(history_value, dict):
        raise ValueError("Project history is unavailable")
    history = cast(JsonObject, history_value)
    normalize_history(history)
    if not history["redo"]:
        raise ValueError("Nothing to redo")
    history = deepcopy(history)
    record = history["redo"].pop()
    expected = record.get("before_sha256")
    if expected is not None and expected != state_sha256(project, lyrics):
        raise ConflictError("Project state does not match the history entry")
    apply_history_state(project, lyrics, record["after"])
    history["undo"].append(record)
    project["history"] = history
    result = _commit(directory, project, lyrics, expected_revision, "redo", False)
    return {**result, "redone": record["kind"]}


def _proposed_word(text: str, onset_ms: int, release_ms: int) -> JsonObject:
    word = _new_word(text, onset_ms, release_ms)
    word["review_status"] = "proposed"
    word["evidence"] = {"method": "reimport_grid_proposal"}
    return word


def _retokenize(
    phrase: JsonObject, old_tokens: list[str], tokens: list[str], clock: MusicalClock
) -> tuple[list[JsonObject], bool]:
    old = phrase["words"]
    if len(old_tokens) != len(old):
        return old, True
    if old_tokens == tokens:
        return old, False
    old_counts, new_counts = Counter(old_tokens), Counter(tokens)
    matches = {}
    ambiguous = False
    for action, a, b, c, d in SequenceMatcher(
        None, old_tokens, tokens, autojunk=False
    ).get_opcodes():
        if action == "equal":
            for old_index, new_index in zip(range(a, b), range(c, d), strict=True):
                token = tokens[new_index]
                if old_counts[token] == new_counts[token] == 1:
                    matches[new_index] = old[old_index]
                else:
                    ambiguous = True
    retained = {word["id"] for word in matches.values()}
    if any(word["review_status"] == "reviewed" and word["id"] not in retained for word in old):
        ambiguous = True
    if ambiguous:
        return old, True
    onset = old[0]["onset_ms"] if old else 0
    release = old[-1]["release_ms"] if old else onset + 500 * len(tokens)
    duration = max(len(tokens), release - onset)
    result = []
    for index, token in enumerate(tokens):
        if index in matches:
            result.append(matches[index])
            continue
        proposed_onset = onset + round(duration * index / len(tokens))
        proposed_release = onset + round(duration * (index + 1) / len(tokens))
        snapped_onset = clock.snap(proposed_onset, 2)
        snapped_release = clock.snap(proposed_release, 2)
        if snapped_release <= snapped_onset:
            snapped_release = snapped_onset + 1
        result.append(_proposed_word(token, snapped_onset, snapped_release))
    return result, False


def _preserve_reimport_repeat_overrides(old_phrases: list[JsonObject], lyrics: JsonObject) -> None:
    current = {phrase["id"]: phrase for phrase in lyrics["phrases"]}
    for old_phrase in old_phrases:
        old_link = old_phrase.get("repeat_link")
        if not old_link:
            continue
        phrase = current.get(old_phrase["id"])
        if phrase is None or len(phrase["words"]) != len(old_phrase["words"]):
            raise ValueError("Unlink repeated phrases before changing their word count")
        overrides = {}
        for old_word, word in zip(old_phrase["words"], phrase["words"], strict=True):
            fields = set(old_link["overrides"].get(old_word["id"], []))
            fields.update(
                field for field in REPEAT_FIELDS if old_word.get(field) != word.get(field)
            )
            if fields:
                overrides[word["id"]] = sorted(fields)
        phrase["repeat_link"]["overrides"] = overrides


def _retokenize_linked(phrase: JsonObject, tokens: list[str]) -> tuple[list[JsonObject], bool]:
    """Keep linked cue IDs when a line changes without changing word count."""
    old = phrase["words"]
    if len(tokens) != len(old):
        return old, True
    if any(
        word["text"] != token and word["review_status"] == "reviewed"
        for word, token in zip(old, tokens, strict=True)
    ):
        return old, True
    words = deepcopy(old)
    for word, token in zip(words, tokens, strict=True):
        if word["text"] != token:
            word["text"] = token
            word["review_status"] = "proposed"
            word["evidence"] = {"method": "linked_reimport", "reason": "Changed source wording"}
    return words, False


def reimport_lyrics_text(
    directory: Path,
    expected_revision: int,
    track_id: str,
    text: str,
    source_name: str,
) -> JsonObject:
    """Reconcile a changed phrase-per-line source, retaining only clear matches."""
    project, lyrics = load_project(directory)
    if track_id not in {track["id"] for track in project["tracks"]}:
        raise ValueError("Unknown track")
    old_phrases = [
        p
        for p in lyrics["phrases"]
        if p["track_id"] == track_id and p["source_name"] == source_name
    ]
    if not old_phrases:
        raise ValueError("No prior import for this track and source name")
    if any(phrase.get("source_format") == EXPLICIT_TIMING_FORMAT for phrase in old_phrases):
        raise ValueError("Use patch-word to edit explicit timing cues")
    default_mode = str(old_phrases[0].get("split_mode", "whitespace"))
    if default_mode not in SPLIT_MODES:
        raise ValueError("Phrase records an unknown split mode")
    lines = [
        (number, line.strip()) for number, line in enumerate(text.splitlines(), 1) if line.strip()
    ]
    if not lines:
        raise ValueError("No nonempty lyric lines")
    raw = text.encode("utf-8")
    source_hash = _store_source(directory, track_id, raw)
    clock = MusicalClock([TempoChange.from_dict(item) for item in project["tempo_map"]])
    old_lines = []
    for phrase in old_phrases:
        retained = directory / "sources" / "lyrics" / f"{track_id}-{phrase['source_hash'][:12]}.txt"
        original_lines = (
            retained.read_text(encoding="utf-8-sig").splitlines() if retained.exists() else []
        )
        line_index = phrase["source_line"] - 1
        old_lines.append(
            original_lines[line_index].strip()
            if 0 <= line_index < len(original_lines)
            else " ".join(word["text"] for word in phrase["words"])
        )
    old_counts = Counter(old_lines)
    new_counts = Counter(line for _, line in lines)
    matched_old = set()
    matched_new = set()
    assignments = {}
    for new_index, (_, line) in enumerate(lines):
        if old_counts[line] == new_counts[line] == 1:
            old_index = old_lines.index(line)
            assignments[new_index] = old_index
            matched_old.add(old_index)
            matched_new.add(new_index)
    remaining_old = [i for i in range(len(old_phrases)) if i not in matched_old]
    remaining_new = [i for i in range(len(lines)) if i not in matched_new]
    for new_index, old_index in zip(remaining_new, remaining_old, strict=False):
        assignments[new_index] = old_index
        matched_old.add(old_index)
    pending = []
    replacements = []
    cursor = min((p["words"][0]["onset_ms"] for p in old_phrases if p["words"]), default=0)
    for new_index, (line_number, line) in enumerate(lines):
        if new_index in assignments:
            matched = old_phrases[assignments[new_index]]
            assert matched is not None
            phrase = deepcopy(matched)
            split_mode = str(phrase.get("split_mode", default_mode))
            if split_mode not in SPLIT_MODES:
                raise ValueError("Phrase records an unknown split mode")
            tokens = _lyric_tokens(line, split_mode)
            if phrase.get("repeat_link") or _repeat_targets(lyrics, phrase["id"]):
                words, ambiguous = _retokenize_linked(phrase, tokens)
            else:
                words, ambiguous = _retokenize(
                    phrase,
                    _lyric_tokens(old_lines[assignments[new_index]], split_mode),
                    tokens,
                    clock,
                )
            if ambiguous or old_counts[line] > 1 or new_counts[line] > 1:
                kept = any(
                    resolution["decision"] == "keep"
                    and resolution["source_hash"] == source_hash
                    and resolution["candidate_text"] == line
                    for resolution in phrase.get("reimport_resolutions", [])
                )
                if not kept:
                    pending.append(
                        {
                            "track_id": track_id,
                            "phrase_id": phrase["id"],
                            "source_line": line_number,
                            "source_hash": source_hash,
                            "candidate_text": line,
                            "reason": "ambiguous token or reviewed change",
                        }
                    )
            else:
                phrase["words"] = words
                phrase["source_line"] = line_number
                phrase["source_hash"] = source_hash
            replacements.append(phrase)
            if phrase["words"]:
                cursor = max(cursor, phrase["words"][-1]["release_ms"] + 1)
        else:
            split_mode = default_mode
            tokens = _lyric_tokens(line, split_mode)
            words = []
            for token in tokens:
                onset = clock.snap(cursor, 2)
                release = max(onset + 1, clock.step(onset, 1, 2))
                words.append(_proposed_word(token, onset, release))
                cursor = release
            replacements.append(
                {
                    "id": new_id(),
                    "track_id": track_id,
                    "section_id": None,
                    "source_line": line_number,
                    "source_hash": source_hash,
                    "source_name": source_name,
                    "split_mode": split_mode,
                    "words": words,
                }
            )
    for old_index, phrase in enumerate(old_phrases):
        if old_index not in matched_old and any(
            word["review_status"] == "reviewed" for word in phrase["words"]
        ):
            replacements.append(phrase)
            kept = any(
                resolution["decision"] == "keep"
                and resolution["source_hash"] == source_hash
                and resolution["candidate_text"] == ""
                for resolution in phrase.get("reimport_resolutions", [])
            )
            if not kept:
                pending.append(
                    {
                        "track_id": track_id,
                        "phrase_id": phrase["id"],
                        "source_line": None,
                        "source_hash": source_hash,
                        "candidate_text": "",
                        "reason": "reviewed phrase absent from source",
                    }
                )
    lyrics["phrases"] = [
        p
        for p in lyrics["phrases"]
        if not (p["track_id"] == track_id and p["source_name"] == source_name)
    ] + replacements
    _preserve_reimport_repeat_overrides(old_phrases, lyrics)
    source_ids = {phrase["id"] for phrase in old_phrases}
    lyrics["reimport_pending"] = [
        item
        for item in lyrics.get("reimport_pending", [])
        if item.get("phrase_id") not in source_ids
    ] + pending
    result = _commit(directory, project, lyrics, expected_revision, "reimport_lyrics")
    return {**result, "pending": pending, "phrase_ids": [p["id"] for p in replacements]}


def resolve_reimport(
    directory: Path, expected_revision: int, phrase_id: str, decision: str
) -> JsonObject:
    """Explicitly settle one ambiguous source change without silent cue replacement."""
    if decision not in {"keep", "apply"}:
        raise ValueError("Reimport decision must be keep or apply")
    project, lyrics = load_project(directory)
    pending = next(
        (item for item in lyrics["reimport_pending"] if item["phrase_id"] == phrase_id), None
    )
    if pending is None:
        raise ValueError("No pending source change for that phrase")
    phrase = next((item for item in lyrics["phrases"] if item["id"] == phrase_id), None)
    if phrase is None or phrase["track_id"] != pending["track_id"]:
        raise ValueError("Pending source change no longer matches the phrase")
    if decision == "apply":
        candidate = pending["candidate_text"]
        if not candidate:
            _guard_repeat_structure(lyrics, phrase)
            lyrics["phrases"] = [item for item in lyrics["phrases"] if item["id"] != phrase_id]
        else:
            split_mode = str(phrase.get("split_mode", "whitespace"))
            if split_mode not in SPLIT_MODES:
                raise ValueError("Phrase records an unknown split mode")
            tokens = _lyric_tokens(candidate, split_mode)
            old = phrase["words"]
            if len(tokens) == len(old):
                words = deepcopy(old)
                for word, token in zip(words, tokens, strict=True):
                    if word["text"] != token:
                        word["text"] = token
                        _add_repeat_overrides(phrase, word["id"], {"text"})
                        word["review_status"] = "proposed"
                        word["evidence"] = {
                            "method": "explicit_reimport",
                            "source_hash": pending["source_hash"],
                            "reason": "Wording changed; retained prior timing for review",
                        }
            else:
                _guard_repeat_structure(lyrics, phrase)
                words = _apply_reimport_word_count(old, tokens, pending["source_hash"])
            phrase["words"] = words
            phrase["source_line"] = pending["source_line"]
            phrase["source_hash"] = pending["source_hash"]
            phrase.setdefault("reimport_resolutions", []).append(
                {"decision": "apply", "source_hash": pending["source_hash"]}
            )
    else:
        phrase.setdefault("reimport_resolutions", []).append(
            {
                "decision": "keep",
                "source_hash": pending["source_hash"],
                "candidate_text": pending["candidate_text"],
            }
        )
    lyrics["reimport_pending"] = [
        item for item in lyrics["reimport_pending"] if item["phrase_id"] != phrase_id
    ]
    result = _commit(directory, project, lyrics, expected_revision, "resolve_reimport")
    return {**result, "phrase_id": phrase_id, "decision": decision}


def _apply_reimport_word_count(
    old: list[JsonObject], tokens: list[str], source_hash: str
) -> list[JsonObject]:
    """Keep exact matched cues and propose timing only for words inserted or replaced explicitly."""
    old_text = [word["text"] for word in old]
    result = []
    for action, a, b, c, d in SequenceMatcher(None, old_text, tokens, autojunk=False).get_opcodes():
        if action == "equal":
            result.extend(deepcopy(old[a:b]))
            continue
        count = d - c
        if count == 0:
            continue
        if b > a:
            start, end = old[a]["onset_ms"], old[b - 1]["release_ms"]
        else:
            start = (
                old[a - 1]["release_ms"] if a else (old[0]["onset_ms"] - 500 * count if old else 0)
            )
            end = old[a]["onset_ms"] if a < len(old) else start + 500 * count
        end = max(end, start + count)
        for offset, token in enumerate(tokens[c:d]):
            onset = start + round((end - start) * offset / count)
            release = max(onset + 1, start + round((end - start) * (offset + 1) / count))
            word = _proposed_word(token, onset, release)
            word["evidence"] = {
                "method": "explicit_reimport",
                "source_hash": source_hash,
                "reason": "Word count changed; proposed timing needs review",
            }
            result.append(word)
    return result
