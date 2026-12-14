"""Record-level patches for project and lyric history.

Diff both records in memory and store only the changed fields and records.
"""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy

from beatwright.model import JsonObject

HISTORY_VERSION = 1
HISTORY_LIMIT = 50
HISTORY_BUDGET_BYTES = 8 * 1024 * 1024

_PROJECT_LISTS = ("tracks", "sections")
_PROJECT_DICTS = ("imported_assets", "imported_fonts")
_LYRICS_LISTS = ("phrases",)
_EXCLUDED = frozenset({"history", "revision"})


def state_sha256(project: JsonObject, lyrics: JsonObject) -> str:
    """Hash the editable state that a history patch is allowed to restore."""
    payload = {
        "project": {key: value for key, value in project.items() if key not in _EXCLUDED},
        "lyrics": {key: value for key, value in lyrics.items() if key != "revision"},
    }
    raw = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _same_value(left: object, right: object) -> bool:
    """History hashes distinguish 6 from 6.0, including in nested documents."""
    if type(left) is not type(right):
        return False
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(
            _same_value(v, right[k]) for k, v in left.items()
        )
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(
            _same_value(a, b) for a, b in zip(left, right, strict=True)
        )
    if isinstance(left, float):
        return repr(left) == repr(right)
    return left == right


def _list_diff(before: list[JsonObject], after: list[JsonObject]) -> JsonObject | None:
    """Diff two ID-keyed record lists, preserving their order when it changes."""
    before_ids = [item["id"] for item in before]
    after_ids = [item["id"] for item in after]
    before_by_id = {item["id"]: item for item in before}
    after_by_id = {item["id"]: item for item in after}
    added = [deepcopy(after_by_id[key]) for key in after_ids if key not in before_by_id]
    removed = [key for key in before_ids if key not in after_by_id]
    changed = [
        deepcopy(after_by_id[key])
        for key in after_ids
        if key in before_by_id and not _same_value(after_by_id[key], before_by_id[key])
    ]
    order = deepcopy(after_ids) if after_ids != before_ids else None
    if not (added or removed or changed or order):
        return None
    result: JsonObject = {}
    if added:
        result["add"] = added
    if removed:
        result["remove"] = removed
    if changed:
        result["set"] = changed
    if order is not None:
        result["order"] = order
    return result


def _dict_diff(before: JsonObject, after: JsonObject) -> JsonObject | None:
    """Diff two ID-keyed record mappings."""
    added = {key: deepcopy(after[key]) for key in after if key not in before}
    removed = [key for key in before if key not in after]
    changed = {
        key: deepcopy(after[key])
        for key in after
        if key in before and not _same_value(after[key], before[key])
    }
    if not (added or removed or changed):
        return None
    result: JsonObject = {}
    if added:
        result["add"] = added
    if removed:
        result["remove"] = removed
    if changed:
        result["set"] = changed
    return result


def _collection_diff(
    before: JsonObject, after: JsonObject, lists: tuple[str, ...], dicts: tuple[str, ...]
) -> JsonObject:
    """Build the changed scalar and record portions of one state document."""
    result: JsonObject = {}
    values: JsonObject = {}
    for key, value in after.items():
        if key in _EXCLUDED or key in lists or key in dicts:
            continue
        if key not in before or not _same_value(before[key], value):
            values[key] = deepcopy(value)
    if values:
        result["set"] = values
    removed = [
        key
        for key in before
        if key not in _EXCLUDED and key not in lists and key not in dicts and key not in after
    ]
    if removed:
        result["remove"] = removed
    records: JsonObject = {}
    for name in lists:
        change = _list_diff(before.get(name, []), after.get(name, []))
        if change is not None:
            records[name] = change
    for name in dicts:
        change = _dict_diff(before.get(name, {}), after.get(name, {}))
        if change is not None:
            records[name] = change
    if records:
        result["records"] = records
    return result


def diff_state(
    before_project: JsonObject,
    before_lyrics: JsonObject,
    after_project: JsonObject,
    after_lyrics: JsonObject,
) -> JsonObject:
    """Return the patch that turns one project state into another."""
    project = _collection_diff(before_project, after_project, _PROJECT_LISTS, _PROJECT_DICTS)
    lyrics = _collection_diff(before_lyrics, after_lyrics, _LYRICS_LISTS, ())
    result: JsonObject = {"version": HISTORY_VERSION}
    if project:
        result["project"] = project
    if lyrics:
        result["lyrics"] = lyrics
    return result


def _apply_list(current: list[JsonObject], change: JsonObject) -> list[JsonObject]:
    """Apply one ID-keyed list patch."""
    by_id = {item["id"]: item for item in current}
    for item in change.get("set", []):
        key = item["id"]
        if key not in by_id:
            raise ValueError(f"History patch refers to a missing record {key}")
        by_id[key] = deepcopy(item)
    for key in change.get("remove", []):
        if key not in by_id:
            raise ValueError(f"History patch removes a missing record {key}")
        del by_id[key]
    for item in change.get("add", []):
        key = item["id"]
        if key in by_id:
            raise ValueError(f"History patch adds an existing record {key}")
        by_id[key] = deepcopy(item)
    order = change.get("order")
    if order is None:
        result = []
        for item in current:
            key = item["id"]
            if key in by_id:
                result.append(by_id.pop(key))
        result.extend(by_id.values())
        return result
    if len(order) != len(by_id) or set(order) != set(by_id):
        raise ValueError("History patch order does not match its records")
    return [by_id[key] for key in order]


def _apply_dict(current: JsonObject, change: JsonObject) -> JsonObject:
    """Apply one ID-keyed mapping patch."""
    result = dict(current)
    for key in change.get("remove", []):
        if key not in result:
            raise ValueError(f"History patch removes a missing record {key}")
        del result[key]
    for key, value in change.get("set", {}).items():
        if key not in result:
            raise ValueError(f"History patch refers to a missing record {key}")
        result[key] = deepcopy(value)
    for key, value in change.get("add", {}).items():
        if key in result:
            raise ValueError(f"History patch adds an existing record {key}")
        result[key] = deepcopy(value)
    return result


def _apply_collection(
    document: JsonObject,
    patch: JsonObject,
    *,
    lists: tuple[str, ...],
    dicts: tuple[str, ...],
) -> None:
    """Apply the changed scalar and record portions of one state document."""
    for key, value in patch.get("set", {}).items():
        document[key] = deepcopy(value)
    for key in patch.get("remove", []):
        document.pop(key, None)
    for name, change in patch.get("records", {}).items():
        if name in lists:
            document[name] = _apply_list(document.get(name, []), change)
        elif name in dicts:
            document[name] = _apply_dict(document.get(name, {}), change)
        else:
            raise ValueError(f"History patch refers to an unknown record set {name}")


def apply_state_diff(project: JsonObject, lyrics: JsonObject, patch: JsonObject) -> None:
    """Apply one diff to a project state in place."""
    if patch.get("version") != HISTORY_VERSION:
        raise ValueError("Unsupported history patch version")
    _apply_collection(project, patch.get("project", {}), lists=_PROJECT_LISTS, dicts=_PROJECT_DICTS)
    _apply_collection(lyrics, patch.get("lyrics", {}), lists=_LYRICS_LISTS, dicts=())


def _apply_legacy_state(project: JsonObject, lyrics: JsonObject, patch: JsonObject) -> None:
    """Restore project and lyric records from a full-state history entry."""
    source_project = patch["project"]
    source_lyrics = patch["lyrics"]
    for key, value in source_project.items():
        if key not in _EXCLUDED:
            project[key] = deepcopy(value)
    for key in list(project):
        if key not in _EXCLUDED and key not in source_project:
            del project[key]
    for key, value in source_lyrics.items():
        if key != "revision":
            lyrics[key] = deepcopy(value)
    for key in list(lyrics):
        if key != "revision" and key not in source_lyrics:
            del lyrics[key]


def apply_history_state(project: JsonObject, lyrics: JsonObject, patch: JsonObject) -> None:
    """Apply a diff, or a legacy full-state entry, in place."""
    version = patch.get("version")
    if version is None:
        _apply_legacy_state(project, lyrics, patch)
    elif version == HISTORY_VERSION:
        apply_state_diff(project, lyrics, patch)
    else:
        raise ValueError("Unsupported history patch version")


def normalize_history(history: JsonObject) -> bool:
    """Rewrite legacy full-state entries as record diffs and report whether any changed."""
    changed = False
    for entry in [*history["undo"], *history["redo"]]:
        before = entry.get("before")
        after = entry.get("after")
        if not isinstance(before, dict) or not isinstance(after, dict):
            continue
        if before.get("version") == HISTORY_VERSION:
            continue
        if not {"project", "lyrics"} <= set(before) or not {"project", "lyrics"} <= set(after):
            continue
        entry.setdefault("before_sha256", state_sha256(before["project"], before["lyrics"]))
        entry.setdefault("after_sha256", state_sha256(after["project"], after["lyrics"]))
        entry["before"] = diff_state(
            after["project"], after["lyrics"], before["project"], before["lyrics"]
        )
        entry["after"] = diff_state(
            before["project"], before["lyrics"], after["project"], after["lyrics"]
        )
        changed = True
    return changed


def is_legacy_history(history: JsonObject) -> bool:
    """Report whether any entry stores full project and lyric state."""
    for entry in [*history.get("undo", []), *history.get("redo", [])]:
        before = entry.get("before") if isinstance(entry, dict) else None
        if (
            isinstance(before, dict)
            and before.get("version") != HISTORY_VERSION
            and {"project", "lyrics"} <= set(before)
        ):
            return True
    return False


def entry_bytes(entry: JsonObject) -> int:
    """Return the compact serialized size of one history entry."""
    return len(
        json.dumps(entry, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    )


def trim_history(history: JsonObject) -> int:
    """Bound history by entry count and serialized bytes, dropping oldest first.

    Return the number of dropped entries so callers can report the lost undo steps.
    """
    undo: list[JsonObject] = history["undo"]
    redo: list[JsonObject] = history["redo"]
    dropped = 0
    while len(undo) > HISTORY_LIMIT:
        undo.pop(0)
        dropped += 1
    while len(redo) > HISTORY_LIMIT:
        redo.pop(0)
        dropped += 1
    while (
        len(undo) + len(redo) > 1
        and sum(entry_bytes(entry) for entry in (*undo, *redo)) > HISTORY_BUDGET_BYTES
    ):
        if undo:
            undo.pop(0)
        else:
            redo.pop(0)
        dropped += 1
    return dropped
