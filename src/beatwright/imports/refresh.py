"""Check whether edits to an imported phrase can carry over to an updated chart."""

from __future__ import annotations

import json
import zipfile
from collections import defaultdict
from dataclasses import dataclass, fields, replace
from pathlib import Path
from typing import Self

from beatwright.author.rhythm import Attack, Phrase
from beatwright.imports.beatmap import capture_map
from beatwright.imports.capture import Capture, fingerprint, read_rhythm_record
from beatwright.model import JsonObject


@dataclass(frozen=True, slots=True)
class Refresh:
    """A refresh preview with a replacement phrase when there are no conflicts."""

    report: JsonObject
    incoming: Capture
    merged: Phrase | None

    def export(self: Self, output: Path, accept: str) -> None:
        """Write the reviewed pair into a new directory, leaving the inputs intact."""
        if self.merged is None:
            raise ValueError("Resolve the rhythm conflicts before exporting")
        if accept != self.report["review_sha256"]:
            raise ValueError("The rhythm review has changed. Run the preview again.")
        output.mkdir()
        for name, data in (
            ("data/phrase.json", self.merged.to_data()),
            ("sources/rhythm.json", self.incoming.to_data()),
            ("review.json", self.report),
        ):
            path = output / name
            if path.parent != output:
                path.parent.mkdir()
            with path.open("x", encoding="utf-8") as file:
                json.dump(data, file, indent=2)
                file.write("\n")


def _notes(phrase: Phrase) -> dict[int, Attack]:
    return {n.source_id: n for n in (*phrase.carry_in, *phrase.attacks)}


def _anchors(notes: dict[int, Attack]) -> dict[tuple[float, str, int | None], list[Attack]]:
    groups: dict[tuple[float, str, int | None], list[Attack]] = defaultdict(list)
    for note in notes.values():
        groups[note.time_ms, note.kind, note.column].append(note)
    return groups


_EDITABLE = tuple(sorted(f.name for f in fields(Attack) if f.name != "source_id"))


def _fields(original: Attack, other: Attack) -> list[str]:
    return [name for name in _EDITABLE if getattr(original, name) != getattr(other, name)]


def _moves(deleted: list[Attack], added: list[Attack]) -> list[JsonObject]:
    # Hints only. A nearby insertion and deletion could be unrelated.
    def group(notes: list[Attack]) -> dict[tuple[str, int | None], list[Attack]]:
        result: dict[tuple[str, int | None], list[Attack]] = defaultdict(list)
        for note in notes:
            result[note.kind, note.column].append(note)
        return result

    candidates = group(added)
    return [
        {"before": old[0].to_data(), "after": new[0].to_data()}
        for key, old in group(deleted).items()
        if len(old) == 1 and len(new := candidates.get(key, [])) == 1
    ]


def compare_captures(base: Capture, edited: Phrase, incoming: Capture) -> Refresh:
    """Carry edits only between uniquely anchored events in the same song window."""
    original, latest = base.phrase, incoming.phrase
    if (base.adapter_version, base.source_format) != (
        incoming.adapter_version,
        incoming.source_format,
    ):
        raise ValueError(
            "The rhythm adapter version or source format changed. Review a fresh capture."
        )
    if any(
        (p.ruleset, p.start_ms, p.end_ms) != (original.ruleset, original.start_ms, original.end_ms)
        for p in (edited, latest)
    ):
        raise ValueError("Capture rulesets and windows must match")
    if edited.source_sha256 != original.source_sha256 or edited.columns != original.columns:
        raise ValueError(
            "The original capture does not match the edited phrase's source or columns"
        )
    old, local, new = map(_notes, (original, edited, latest))
    by_old, by_new = _anchors(old), _anchors(new)
    same = original == latest
    matches: dict[int, int] = {}
    deleted: list[Attack] = []
    conflicts: list[JsonObject] = []
    changes: list[JsonObject] = []
    edits: list[JsonObject] = []
    merged = dict(new)
    if original.columns != latest.columns:
        conflicts.append(
            {"reason": "column_layout_changed", "before": original.columns, "after": latest.columns}
        )
    if not same and [i for i in old if i in local] != [i for i in local if i in old]:
        conflicts.append({"reason": "local_reordering"})
    if edited.subdivisions != original.subdivisions and not same:
        conflicts.append({"reason": "edited_subdivisions"})
    for added_id in sorted(local.keys() - old.keys()):
        conflicts.append({"reason": "local_insertion", "edited": local[added_id].to_data()})
    for note in old.values():
        key = (note.time_ms, note.kind, note.column)
        candidates = by_new.get(key, [])
        after = (
            new[note.source_id]
            if same
            else (candidates[0] if len(candidates) == len(by_old[key]) == 1 else None)
        )
        edit = local.get(note.source_id)
        modified = edit != note
        if modified:
            edits.append({"before": note.to_data(), "edited": edit.to_data() if edit else None})
        if after is None:
            deleted.append(note)
            if modified and (edit is not None or candidates):
                conflicts.append(
                    {
                        "reason": "ambiguous_anchor" if candidates else "missing_anchor",
                        "before": note.to_data(),
                    }
                )
            continue
        matches[note.source_id] = after.source_id
        changed = _fields(note, after) if note != after else []
        if changed:
            changes.append({"before": note.to_data(), "after": after.to_data(), "fields": changed})
        if not modified:
            continue
        if edit is None:
            if changed:
                conflicts.append(
                    {"reason": "deleted_locally_changed_on_map", "before": note.to_data()}
                )
            else:
                del merged[after.source_id]
            continue
        fields = _fields(note, edit)
        overlap = [f for f in fields if f in changed and getattr(edit, f) != getattr(after, f)]
        if overlap:
            conflicts.append({"reason": "both_edited", "before": note.to_data(), "fields": overlap})
            continue
        try:
            merged[after.source_id] = replace(after, **{f: getattr(edit, f) for f in fields})
        except ValueError as error:
            conflicts.append(
                {"reason": "invalid_attack", "before": note.to_data(), "message": str(error)}
            )
    matched = set(matches.values())
    added = [n for i, n in new.items() if i not in matched]
    if added:
        for vanished in deleted:
            if vanished.source_id not in local:
                conflicts.append(
                    {"reason": "possible_move_after_local_deletion", "before": vanished.to_data()}
                )
    result = edited if same and not conflicts else None
    if not conflicts and not same:
        try:
            # Keep the incoming chord order. Let phrase validation flag edits
            # that now fall outside the window.
            result = replace(
                latest,
                attacks=tuple(
                    sorted(
                        (merged[n.source_id] for n in latest.attacks if n.source_id in merged),
                        key=lambda n: n.time_ms,
                    )
                ),
                carry_in=tuple(
                    sorted(
                        (merged[n.source_id] for n in latest.carry_in if n.source_id in merged),
                        key=lambda n: n.time_ms,
                    )
                ),
            )
        except ValueError as error:
            conflicts.append({"reason": "invalid_phrase", "message": str(error)})
    report: JsonObject = {
        "ruleset": original.ruleset,
        "start_ms": original.start_ms,
        "end_ms": original.end_ms,
        "previous_sha256": original.source_sha256,
        "incoming_sha256": latest.source_sha256,
        "member": incoming.member,
        "inserted": [n.to_data() for n in added],
        "removed": [n.to_data() for n in deleted],
        "changed": changes,
        "possible_moves": _moves(deleted, added),
        "renumbered": sum(i != j for i, j in matches.items()),
        "edits": edits,
        "subdivisions": {
            "before": len(original.subdivisions),
            "after": len(latest.subdivisions),
            "changed": original.subdivisions != latest.subdivisions,
        },
        "conflicts": conflicts,
        "clean": result is not None,
    }
    report["review_sha256"] = fingerprint(
        {
            "base": base.to_data()["capture_sha256"],
            "edited": fingerprint(edited.to_data()),
            "incoming": incoming.to_data()["capture_sha256"],
            "result": fingerprint(result.to_data()) if result else None,
            "report": report,
        }
    )
    return Refresh(report, incoming, result)


def refresh_rhythm(
    directory: Path,
    source: Path,
    *,
    difficulty: str | None = None,
    base_path: Path | None = None,
    output: Path | None = None,
    accept: str | None = None,
) -> JsonObject:
    """Preview a native chart update or export a reviewed pair outside the project."""
    directory = directory.expanduser().resolve()
    if (output is None) != (accept is None):
        raise ValueError("Use --output and --accept together after reviewing the preview")
    raw = read_rhythm_record(directory / "data/phrase.json")
    edited = Phrase.from_data(raw)
    if raw != edited.to_data():
        raise ValueError("Refresh needs the complete v1 phrase without extra fields")
    path = directory / "sources/rhythm.json"
    if path.exists():
        if base_path is not None:
            raise ValueError("Use --base only for projects without sources/rhythm.json")
        base = Capture.from_data(read_rhythm_record(path))
    elif base_path is not None:
        if zipfile.is_zipfile(base_path):
            raise ValueError("--base requires the original uncompressed .osu difficulty")
        base = capture_map(base_path, edited.start_ms, edited.end_ms, ruleset=edited.ruleset)
    else:
        raise ValueError("Missing sources/rhythm.json. Supply the original .osu file with --base.")
    if difficulty is None and zipfile.is_zipfile(source.expanduser()):
        difficulty = base.member
        if difficulty is None:
            raise ValueError("Select the archive member with --difficulty")
    incoming = capture_map(
        source, edited.start_ms, edited.end_ms, difficulty=difficulty, ruleset=edited.ruleset
    )
    review = compare_captures(base, edited, incoming)
    if output is not None and accept is not None:
        if output.expanduser().is_symlink():
            raise ValueError("Choose a new directory for the review")
        target = output.expanduser().resolve()
        if target.is_relative_to(directory):
            raise ValueError("Export the review to a new directory outside the project")
        review.export(target, accept)
        return {**review.report, "output": str(target)}
    return review.report
