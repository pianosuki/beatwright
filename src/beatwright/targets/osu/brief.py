"""Read a bounded, versioned brief for a pair of sprite exports."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

    from beatwright.model import JsonObject

METRICS = (
    "raw_bytes",
    "projected_raw_bytes",
    "archive_bytes",
    "storyboard_bytes",
    "commands",
    "sprites",
    "peak_sprites",
    "peak_live_commands",
    "peak_command_starts",
)


@dataclass(frozen=True, slots=True)
class Cue:
    """An observed phrase, optionally protected by a changed-pixel limit."""

    name: str
    times: tuple[int, ...]
    threshold: int
    maximum: int | None


@dataclass(frozen=True, slots=True)
class Limit:
    """One author-supplied limit and its provenance."""

    maximum: float
    hard: bool
    source: str


@dataclass(frozen=True, slots=True)
class Brief:
    """A single comparison. Its baseline includes the whole staged set."""

    reference: str
    change: str
    width: int
    times: tuple[int, ...]
    cues: tuple[Cue, ...]
    limits: dict[str, Limit]
    playback_limits: dict[str, dict[str, Limit]]
    clients: tuple[str, ...]


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate field {key!r}")
        result[key] = value
    return result


def _invalid_number(text: str) -> object:
    raise ValueError(f"Invalid JSON number {text}")


def read_document(path: Path, maximum: int) -> object:
    """Reject links, duplicate fields and oversized JSON inputs."""
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Use a regular JSON file for {path}")
    with path.open("rb") as stream:
        payload = stream.read(maximum + 1)
    if len(payload) > maximum:
        raise ValueError(f"JSON input exceeds {maximum} bytes")
    try:
        document: object = json.loads(
            payload.decode("utf-8"), object_pairs_hook=_unique, parse_constant=_invalid_number
        )
    except RecursionError as exc:
        raise ValueError("JSON input is too deeply nested") from exc
    return document


def _text(value: object, label: str, length: int = 128) -> str:
    if (
        not isinstance(value, str)
        or not value.strip()
        or value.strip() != value
        or not value.isprintable()
        or len(value) > length
    ):
        raise ValueError(
            f"Use a printable {label} of 1 to {length} characters without outer spaces"
        )
    return value


def _integer(value: object, label: str, maximum: int = 2**31 - 1) -> int:
    if type(value) is not int or not 0 <= value <= maximum:
        raise ValueError(f"Use an integer from 0 to {maximum} for {label}")
    return value


def _object(value: object, allowed: set[str], label: str) -> JsonObject:
    if not isinstance(value, dict):
        raise ValueError(f"Expected a JSON object for {label}")
    if unknown := set(value) - allowed:
        raise ValueError(f"Unknown {label} fields {sorted(unknown)}")
    return value


def _times(row: JsonObject) -> tuple[int, ...]:
    if ("times_ms" in row) == ("window_ms" in row):
        raise ValueError("Give each cue either times_ms or window_ms")
    if "times_ms" in row:
        values = row["times_ms"]
        if not isinstance(values, list) or not 1 <= len(values) <= 64:
            raise ValueError("Use 1 to 64 entries in times_ms")
        times = tuple(_integer(t, "times_ms") for t in values)
        if tuple(sorted(set(times))) != times:
            raise ValueError("Use strictly increasing times_ms")
        return times
    window = row["window_ms"]
    if not isinstance(window, list) or len(window) != 3:
        raise ValueError("Use [first, last, step] for window_ms")
    start, end, step = (_integer(t, "window_ms") for t in window)
    if not step or end < start or end - start > 63 * step:
        raise ValueError("Use an increasing window_ms and a positive step for at most 64 samples")
    return (*range(start, end, step), end)


def _limits(raw: object, *, playback: bool = False) -> dict[str, Limit]:
    allowed = (
        {
            f"{phase}_{stat}_ms"
            for phase in ("cold_load", "frame_intervals")
            for stat in ("median", "p95")
        }
        if playback
        else set(METRICS)
    )
    result = {}
    for name, value in _object(raw, allowed, "limits").items():
        row = _object(value, {"max", "kind", "source"}, name)
        if row.get("kind") not in ("hard", "advisory"):
            raise ValueError(f"Use hard or advisory for {name}.kind")
        maximum = row.get("max")
        if playback:
            if (
                type(maximum) is not int and type(maximum) is not float
            ) or not 0 < maximum <= 86_400_000:
                raise ValueError(f"Use a positive limit in milliseconds for {name}")
        else:
            maximum = _integer(maximum, name, 2**53 - 1)
        result[name] = Limit(
            maximum,
            row["kind"] == "hard",
            _text(row.get("source"), "budget source", 512),
        )
    return result


def read_brief(path: Path) -> Brief:
    """Resolve protected intervals and budgets before opening any storyboard."""
    keys = {
        "version",
        "reference_sha256",
        "change",
        "width",
        "clients",
        "cues",
        "limits",
        "playback_limits",
    }
    doc = _object(read_document(path, 65536), keys, "brief")
    if _integer(doc.get("version"), "version") != 1:
        raise ValueError("Expected experiment version 1")
    reference = _text(doc.get("reference_sha256"), "reference_sha256")
    if not re.fullmatch("[a-f0-9]{64}", reference):
        raise ValueError("Set reference_sha256 to the baseline set's lowercase content_sha256")
    width = _integer(doc.get("width", 1280), "width", 1920)
    if width < 16 or width % 16:
        raise ValueError("Use a multiple of 16 between 16 and 1920 for width")
    targets = doc.get("clients", [])
    if not isinstance(targets, list) or len(targets) > 16:
        raise ValueError("Use a list with at most 16 clients")
    clients = tuple(_text(name, "client", 64) for name in targets)
    if len(set(clients)) != len(clients):
        raise ValueError("Use distinct clients")
    rows = doc.get("cues")
    if not isinstance(rows, list) or not 1 <= len(rows) <= 64:
        raise ValueError("Use 1 to 64 cues")
    cues = []
    for value in rows:
        row = _object(value, {"id", "times_ms", "window_ms", "threshold", "max_pixels"}, "cue")
        ceiling = None
        if "max_pixels" in row:
            ceiling = _integer(row["max_pixels"], "max_pixels", width * width // 16 * 9)
        name = _text(row.get("id"), "cue ID")
        cues.append(
            Cue(name, _times(row), _integer(row.get("threshold", 0), "threshold", 255), ceiling)
        )
    if len({cue.name for cue in cues}) != len(cues):
        raise ValueError("Use distinct cue IDs")
    times = tuple(sorted({t for cue in cues for t in cue.times}))
    if len(times) > 64 or len(times) * width * width // 16 * 9 > 64_000_000:
        raise ValueError("Use up to 64 distinct times and 64 million pixels per side")
    return Brief(
        reference,
        _text(doc.get("change"), "change", 1024),
        width,
        times,
        tuple(cues),
        _limits(doc.get("limits", {})),
        {
            name: _limits(limits, playback=True)
            for name, limits in _object(
                doc.get("playback_limits", {}), set(clients), "playback_limits"
            ).items()
        },
        clients,
    )
