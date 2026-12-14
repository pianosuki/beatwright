"""Preview and apply new timings between two unchanged parts of a track."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path

from beatwright.model import JsonObject
from beatwright.project import (
    ConflictError,
    _alignment_source,
    _commit,
    _guard_repeat_structure,
    _phrase_by_id,
    _timing_phrases,
    load_project,
)
from beatwright.project.clock import MusicalClock
from beatwright.project.cue_time import project_clock
from beatwright.project.quantization import quantize_alignment, timing_divisor

type AlignPassage = Callable[[list[str], int, int], JsonObject]


@dataclass(frozen=True)
class TimingDraft:
    """A validated replacement for a passage at one project revision."""

    revision: int
    phrase_ids: tuple[str, ...]
    audio: JsonObject
    phrases: list[JsonObject]


def _passage(lyrics: JsonObject, ids: list[str], start: int, end: int) -> list[JsonObject]:
    if not 1 <= len(ids) <= 64 or not 0 <= start < end <= 86_400_000 or end - start > 60_000:
        raise ValueError("Select up to 64 consecutive lines and one minute of audio")
    first = _phrase_by_id(lyrics, ids[0])
    track = first["track_id"]
    if any(item["track_id"] == track for item in lyrics.get("reimport_pending", [])):
        raise ValueError("Resolve pending lyrics on this track before retiming")
    rows = [p for p in lyrics["phrases"] if p["track_id"] == track]
    i = rows.index(first)
    j = i + len(ids)
    selected = rows[i:j]
    if [p["id"] for p in selected] != ids:
        raise ValueError("Choose consecutive lines on one track")
    if any(w["release_ms"] > start for p in rows[:i] for w in p["words"]):
        raise ValueError("Start after the previous word ends or include its line")
    if any(w["onset_ms"] < end for p in rows[j:] for w in p["words"]):
        raise ValueError("Stop before the next word starts or include its line")
    for row in selected:
        _guard_repeat_structure(lyrics, row)
        if row.get("section_id") != first.get("section_id"):
            raise ValueError("Retime one section at a time")
        if not row["words"]:
            raise ValueError("Choose lines that contain words")
        for word in row["words"]:
            if (word.get("evidence") or {}).get("method") != "alignment":
                raise ValueError("Select only automatically timed lines")
    return selected


def _retain_ids(original: list[JsonObject], replacement: list[JsonObject]) -> None:
    """Keep IDs and display settings where text survives the edit."""

    def text(row: JsonObject) -> tuple[str, ...]:
        return tuple(word["text"] for word in row["words"])

    matches = SequenceMatcher(
        None, list(map(text, original)), list(map(text, replacement)), autojunk=False
    )
    for op, a, b, c, d in matches.get_opcodes():
        if op == "equal" or (op == "replace" and b - a == d - c):
            for old, new in zip(original[a:b], replacement[c:d], strict=True):
                new["id"] = old["id"]
    before = [w for row in original for w in row["words"]]
    after = [w for row in replacement for w in row["words"]]
    words = SequenceMatcher(
        None, [w["text"] for w in before], [w["text"] for w in after], autojunk=False
    )
    for a, b, length in words.get_matching_blocks():
        for offset in range(length):
            source, target = before[a + offset], after[b + offset]
            for key in (
                "id",
                "lead_in_ms",
                "lead_out_ms",
                "lead_in_beats",
                "lead_out_beats",
                "fade_in_ms",
                "fade_out_ms",
            ):
                if key in source:
                    target[key] = source[key]


def propose(
    directory: Path,
    revision: int,
    phrase_ids: list[str],
    start_ms: int,
    end_ms: int,
    text: str,
    align: AlignPassage,
    *,
    divisor: int | None = None,
) -> TimingDraft:
    """Run a caller-supplied aligner without writing to the project."""
    project, lyrics = load_project(directory)
    if project["revision"] != revision:
        raise ConflictError("The project changed. Reopen the passage to try again.")
    rows = _passage(lyrics, phrase_ids, start_ms, end_ms)
    grid = timing_divisor(project, divisor)
    clock = project_clock(project)
    lines = [" ".join(line.split()) for line in text.splitlines() if line.strip()]
    if not 1 <= len(lines) <= 64 or len(text) > 5000 or sum(len(s.split()) for s in lines) > 512:
        raise ValueError("Enter up to 64 lines, 512 words and 5000 characters")
    evidence = rows[0]["words"][0]["evidence"]
    audio = {key: evidence[key] for key in ("language", "audio_sha256")}
    if any(w["evidence"].get(k) != v for p in rows for w in p["words"] for k, v in audio.items()):
        raise ValueError("Choose lines from one recording and language")
    alignment = _alignment_source(audio, project, directory, local_only=True)
    track = rows[0]["track_id"]
    if any(w["review_status"] == "reviewed" for row in rows for w in row["words"]):
        phrases = _around_reviewed(
            rows, lines, start_ms, end_ms, align, audio, alignment, clock, grid
        )
    else:
        phrases = _predict(lines, start_ms, end_ms, align, audio, alignment, track, clock, grid)
        for row in phrases:
            row["section_id"] = rows[0].get("section_id")
        _retain_ids(rows, phrases)
    return TimingDraft(revision, tuple(phrase_ids), audio, phrases)


def _predict(
    lines: list[str],
    start_ms: int,
    end_ms: int,
    align: AlignPassage,
    audio: JsonObject,
    alignment: JsonObject,
    track: str,
    clock: MusicalClock,
    grid: int,
) -> list[JsonObject]:
    if end_ms <= start_ms:
        raise ValueError("Leave space between reviewed words for the remaining lyrics")
    result = align(lines.copy(), start_ms, end_ms)
    if (
        type(result) is not dict
        or result.get("alignment") != audio
        or type(result.get("schema_version")) is not int
        or result["schema_version"] != 1
        or not isinstance(result.get("phrases"), list)
    ):
        raise ValueError("The result does not match this recording and language")
    digest = hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest()
    phrases = _timing_phrases(result["phrases"], track, digest, "Retimed lyrics", alignment)
    if [[word["text"] for word in row["words"]] for row in phrases] != [s.split() for s in lines]:
        raise ValueError("The aligner changed the lyrics. Check the spaces between words.")
    if (
        phrases[0]["words"][0]["onset_ms"] < start_ms
        or phrases[-1]["words"][-1]["release_ms"] > end_ms
    ):
        raise ValueError("The result extends outside the selected audio")
    quantize_alignment(
        clock,
        [word for row in phrases for word in row["words"]],
        grid,
        start_ms=start_ms,
        end_ms=end_ms,
    )
    return phrases


def _around_reviewed(
    rows: list[JsonObject],
    lines: list[str],
    start: int,
    end: int,
    align: AlignPassage,
    audio: JsonObject,
    alignment: JsonObject,
    clock: MusicalClock,
    grid: int,
) -> list[JsonObject]:
    """Split the search at reviewed cues, preserving them byte for byte."""
    if [[w["text"] for w in row["words"]] for row in rows] != [line.split() for line in lines]:
        raise ValueError(
            "Keep the text unchanged around reviewed words. Select only the lines that need new wording or uncheck Reviewed first."
        )
    output = deepcopy(rows)
    pending: list[tuple[int, JsonObject]] = []
    track = rows[0]["track_id"]
    changed = False

    def fill(limit: int) -> None:
        if not pending:
            return
        grouped: dict[int, list[str]] = {}
        for index, word in pending:
            grouped.setdefault(index, []).append(word["text"])
        parts = [" ".join(words) for words in grouped.values()]
        timed = _predict(parts, start, limit, align, audio, alignment, track, clock, grid)
        for (_, target), cue in zip(
            pending, (w for row in timed for w in row["words"]), strict=True
        ):
            for key in ("onset_ms", "release_ms", "evidence"):
                target[key] = cue[key]
        pending.clear()

    for index, row in enumerate(output):
        for word in row["words"]:
            if word["review_status"] == "reviewed":
                if word["onset_ms"] < start or word["release_ms"] > end:
                    raise ValueError("Reviewed words must fit in order within the audio range")
                fill(word["onset_ms"])
                start = word["release_ms"]
            else:
                pending.append((index, word))
                changed = True
    fill(end)
    if not changed:
        raise ValueError("Every word is reviewed. Uncheck Reviewed on the words to retime.")
    return output


def apply_draft(directory: Path, revision: int, draft: TimingDraft) -> JsonObject:
    """Replace the previewed lines as one undo step."""
    project, lyrics = load_project(directory)
    if project["revision"] != revision or draft.revision != revision:
        raise ConflictError("The project changed. Preview the passage again.")
    _alignment_source(draft.audio, project, directory, local_only=True)
    ids = set(draft.phrase_ids)
    rows = lyrics["phrases"]
    first = rows.index(_phrase_by_id(lyrics, draft.phrase_ids[0]))
    rows[first:] = [*draft.phrases, *(p for p in rows[first:] if p["id"] not in ids)]
    result = _commit(directory, project, lyrics, revision, "retime_lines")
    return {**result, "word_id": draft.phrases[0]["words"][0]["id"]}
