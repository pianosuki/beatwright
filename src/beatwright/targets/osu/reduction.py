"""Plan one change to a flat sprite export and verify the written tracks."""

from __future__ import annotations

import math
import shutil
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING

from beatwright.runtime.engine import native_module

from .labels import read_labels

if TYPE_CHECKING:
    from pathlib import Path

    from beatwright.model import JsonObject

    from .brief import Brief
    from .experiment import _Export
    from .set_budget import _Entry

type Windows = tuple[tuple[int, int], ...]


@dataclass(frozen=True, slots=True)
class Scope:
    """Labels follow declaration order, including unlabelled sprites."""

    names: tuple[str | None, ...]
    locked: tuple[bool, ...]
    windows: Windows


def scope(
    before: _Export,
    plan: Brief,
    labels: Path | None,
    only: tuple[str, ...],
    protect: tuple[str, ...],
    intervals: Windows,
) -> Scope:
    """Resolve labels and merge closed intervals before running any trial."""
    if only and protect:
        raise ValueError("Choose either --only-feature or --protect-feature")
    if len(intervals) > 64:
        raise ValueError("Use at most 64 protected intervals")
    windows = []
    for a, b in intervals:
        if type(a) is not int or type(b) is not int or not 0 <= a <= b <= 2**31 - 1:
            raise ValueError("Use ordered nonnegative start and end milliseconds")
        windows.append((a, b))
    for cue in plan.cues:
        if cue.maximum == 0 and cue.threshold == 0:
            windows.extend((t, t) for t in cue.times)
    merged: list[tuple[int, int]] = []
    for a, b in sorted(windows):
        if merged and a <= merged[-1][1] + 1:
            merged[-1] = merged[-1][0], max(merged[-1][1], b)
        else:
            merged.append((a, b))
    count = before.costs["sprites"]
    names = (None,) * count if labels is None else read_labels(labels, before.samples.sha256, count)
    if len(set(names)) > 4096:
        raise ValueError("Use at most 4096 distinct groups for a search")
    if missing := set(only or protect).difference(names):
        raise ValueError(f"Unknown feature {sorted(missing)[0]!r}. Check --labels")
    selection = set(only or protect)
    locked = tuple(name not in selection if only else name in selection for name in names)
    return Scope(names, locked, tuple(merged))


def attempts(merge: tuple[float, ...], rounding: tuple[float, ...]) -> list[tuple[str, int]]:
    """Express each tolerance in ten-thousandths of an osu! unit."""
    if len(merge) + len(rounding) > 4:
        raise ValueError("Try at most four motion changes in one search")
    result = [("exact", 0)]
    for key, values in (("merge", merge), ("round", rounding)):
        for value in values:
            if type(value) not in (int, float) or not 0 < value <= 16:
                raise ValueError("Use a positive motion tolerance up to 16 osu! units")
            units = Decimal(str(value)) * 10_000
            if units != int(units):
                raise ValueError("Use at most four decimal places for motion tolerances")
            result.append((key, int(units)))
    if len(set(result)) != len(result):
        raise ValueError("Use distinct motion tolerances per method")
    return sorted(result, key=lambda p: (p[1], p[0]))


def _groups(
    area: Scope, costs: list[tuple[int, int, int, int]], *, scenes: bool
) -> list[JsonObject]:
    groups: dict[str | None, list[int]] = defaultdict(lambda: [0] * 5)
    for name, (size, count, saved, removed) in zip(area.names, costs, strict=True):
        row = groups[name.partition(" / ")[0] if name and scenes else name]
        row[0] += 1
        row[1] += size
        row[2] += count
        row[3] += saved
        row[4] += removed
    return [
        {
            "name": key,
            "sprites": row[0],
            "bytes": row[1],
            "commands": row[2],
            "bytes_saved": row[3],
            "commands_removed": row[4],
        }
        for key, row in sorted(groups.items(), key=lambda item: -item[1][1])
    ]


def reduce_package(
    before: _Export,
    inventory: dict[str, _Entry],
    destination: Path,
    area: Scope,
    method: str,
    units: int,
) -> JsonObject:
    """Copy approved artwork and write a new storyboard in declaration order."""
    reduce = getattr(native_module(), "_reduce_storyboard", None)
    if reduce is None:
        raise ValueError("Update beatwright-engine to optimize flat sprite files")
    source = before.preview.source
    destination.mkdir(parents=True)
    for name, entry in inventory.items():
        if entry.path.is_relative_to(source.parent) and entry.path != source:
            target = destination / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(entry.path, target)
    stats: JsonObject = reduce(
        source, destination / source.name, units, method == "round", area.locked, area.windows
    )
    if stats.pop("source_sha256") != before.samples.sha256:
        raise ValueError("Source storyboard changed during reduction")
    costs = stats.pop("costs")
    if any((r[2] or r[3]) and locked for r, locked in zip(costs, area.locked, strict=True)):
        raise ValueError("A protected feature changed")
    features = _groups(area, costs, scenes=False)
    return {
        "method": method,
        "tolerance": units / 10_000,
        **stats,
        "features": features,
        "scenes": _groups(area, costs, scenes=True),
        "other_bytes": before.costs["storyboard_bytes"] - sum(r["bytes"] for r in features),
    }


def verify(before: _Export, after: _Export, stats: JsonObject, area: Scope) -> None:
    """Check the independent decoder's measurements against the proposed edits."""
    name = before.preview.source.name
    baseline = before.report["set"]["members"]
    revised = after.report["set"]["members"]
    if baseline.keys() != revised.keys() or any(
        baseline[k]["sha256"] != revised[k]["sha256"] for k in baseline if k != name
    ):
        raise ValueError("Staged files or textures changed during reduction")
    for metric, key in (("commands", "commands_removed"), ("storyboard_bytes", "bytes_saved")):
        delta = before.costs[metric] - after.costs[metric]
        if delta != sum(r[key] for r in stats["features"]):
            raise ValueError(f"Reduction disagrees with measured {metric}")
    if before.costs["sprites"] != after.costs["sprites"]:
        raise ValueError("Reduction changed the number of sprites")
    sampled = 0.0
    for a, b in zip(before.samples.frames, after.samples.frames, strict=True):
        pinned = any(start <= a.time_ms <= end for start, end in area.windows)
        for p, q in zip(a.sprites, b.sprites, strict=True):
            if (p.name, p.w_scale, p.h_scale, p.angle, p.opacity, p.red, p.green, p.blue) != (
                q.name,
                q.w_scale,
                q.h_scale,
                q.angle,
                q.opacity,
                q.red,
                q.green,
                q.blue,
            ):
                raise ValueError(f"Unexpected sprite or appearance change at {a.time_ms} ms")
            error = math.hypot(p.x - q.x, p.y - q.y)
            if error > (0 if pinned else stats["tolerance"]) + 1e-8:
                raise ValueError(f"Position error exceeds the limit at {a.time_ms} ms")
            sampled = max(sampled, error)
    stats["sampled_max_error"] = sampled
