"""Try bounded changes to one approved export. Keep each package and its review."""

from __future__ import annotations

import shutil
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from typing import TYPE_CHECKING

from .brief import read_brief, read_document
from .experiment import _comparison, _export, _finish, _write
from .playback import partial_records, playback_comparisons
from .reduction import attempts, reduce_package, scope, verify
from .review import write_search
from .set_budget import _scan

if TYPE_CHECKING:
    from beatwright.model import JsonObject

    from .brief import Brief
    from .experiment import _Export
    from .reduction import Scope, Windows
    from .set_budget import _Entry


def _trial(
    path: Path,
    stage: Path,
    inventory: dict[str, _Entry],
    before: _Export,
    plan: Brief,
    area: Scope,
    method: str,
    units: int,
) -> JsonObject:
    package = path / "package"
    stats = reduce_package(before, inventory, package, area, method, units)
    after = _export(
        stage, package, plan, baseline=False, project_save="projected_raw_bytes" in before.costs
    )
    verify(before, after, stats, area)
    if method == "exact":
        # Mathematically identical segments can round to opposite sides of a
        # pixel boundary in the reader. Check the rendered result as well.
        plan = replace(plan, cues=tuple(replace(c, threshold=0, maximum=0) for c in plan.cues))
    result = _comparison(plan, before, after, path)
    result["reduction"] = stats
    result["change"] = f"{plan.change} · {method} {units / 10_000:g}"
    return result


def _assess(
    root: Path, plan: Brief, reports: dict[str, JsonObject], records: object
) -> list[JsonObject]:
    hashes = tuple(r["candidate"]["set"]["content_sha256"] for r in reports.values())
    comparisons = playback_comparisons(
        records, baseline_sha256=plan.reference, candidate_sha256s=hashes, clients=plan.clients
    )
    rows = []
    seen = {plan.reference: "baseline"}
    for (name, report), digest in zip(reports.items(), hashes, strict=True):
        _finish(root / name, report, comparisons[digest], plan)
        stats = report["reduction"]
        rows.append(
            {
                "id": name,
                "package": f"{name}/package",
                "review": f"{name}/index.html",
                "report": f"{name}/report.json",
                "candidate_sha256": digest,
                "same_as": seen.get(digest),
                "method": stats["method"],
                "tolerance": stats["tolerance"],
                "max_error": stats["max_error"],
                "worst_ms": stats["worst_ms"],
                "changed_pixels": sum(f["changed_pixels"] for f in report["frames"]),
                "metrics": report["metrics"],
                "playback_limits": report["playback_limits"],
                **report["decision"],
            }
        )
        seen.setdefault(digest, name)
    return rows


def _next(rows: list[JsonObject]) -> tuple[str | None, str]:
    viable = [r for r in rows if not r["same_as"] and r["verdict"] != "reject"]
    if viable:
        # Prefer the smallest visual change that meets the requested limits.
        choice = min(
            viable,
            key=lambda r: (
                len(r["advisory_overruns"]),
                r["changed_pixels"],
                r["max_error"],
                r["metrics"]["raw_bytes"]["candidate"],
            ),
        )
        return choice["id"], f"Inspect {choice['id']} first. {choice['next_step']}"
    rejected = [r for r in rows if r["verdict"] == "reject"]
    if rejected:
        return None, f"Keep the reference. {rejected[0]['next_step']}"
    return None, "Keep the reference. No completed trial produced a different package."


def optimize(
    stage: Path,
    baseline: Path,
    brief: Path,
    output: Path,
    *,
    merge: tuple[float, ...] = (),
    rounding: tuple[float, ...] = (),
    labels: Path | None = None,
    only: tuple[str, ...] = (),
    protect: tuple[str, ...] = (),
    intervals: Windows = (),
    measurements: Path | None = None,
    project_save: bool = False,
    max_seconds: int = 600,
    max_output_mib: int = 2048,
) -> JsonObject:
    """Compare isolated changes. The clock is checked before starting each trial."""
    started = monotonic()
    jobs = attempts(merge, rounding)
    if not 1 <= max_seconds <= 86400 or not 1 <= max_output_mib <= 8192:
        raise ValueError("Use 1 to 86400 seconds and 1 to 8192 MiB for the search")
    plan = read_brief(brief)
    records = read_document(measurements, 4 * 1024 * 1024) if measurements is not None else []
    if output.exists() or output.is_symlink():
        raise FileExistsError("Choose a new output directory for the search")
    destination = output.resolve()
    if any(p.is_symlink() or not p.is_dir() for p in (stage, baseline)):
        raise ValueError("Use real directories for the stage and baseline")
    stage, baseline = stage.resolve(strict=True), baseline.resolve(strict=True)
    if any(destination.is_relative_to(p) for p in (stage, baseline)):
        raise ValueError("Keep the search outside the stage and baseline")
    if stage.is_relative_to(baseline) or baseline.is_relative_to(stage):
        raise ValueError("Use separate stage and baseline directories")
    inventory = _scan((stage, baseline))
    before = _export(stage, baseline, plan, baseline=True, project_save=project_save)
    area = scope(before, plan, labels, only, protect, intervals)
    destination.parent.mkdir(parents=True, exist_ok=True)
    limit = max_output_mib * 1024**2
    package_bytes = sum(e.size for e in inventory.values() if e.path.is_relative_to(baseline))
    # Two RGB images, one difference plane and room for PNG overhead per frame.
    reserve = package_bytes + len(plan.times) * (plan.width**2 * 9 // 16 * 8 + 4096)
    reports: dict[str, JsonObject] = {}
    used = 0
    stopped = None
    with TemporaryDirectory(dir=destination.parent, prefix=".optimize-") as directory:
        root = Path(directory) / "search"
        root.mkdir()
        for method, units in jobs:
            if monotonic() - started >= max_seconds:
                stopped = "max_seconds"
                break
            if reserve > min(limit - used, shutil.disk_usage(root).free):
                stopped = "max_output_mib" if reserve > limit - used else "disk_space"
                break
            name = method if not units else f"{method}-{units / 10_000:g}"
            report = _trial(root / name, stage, inventory, before, plan, area, method, units)
            reports[name] = report
            used += sum(f.stat().st_size for f in (root / name).rglob("*") if f.is_file())
        while reports:
            # Keep the digest for measurements of absent candidates. Score only
            # candidates in this search.
            unmatched: list[str] = []
            matched = records
            if stopped and measurements is not None:
                completed = {
                    plan.reference,
                    *(r["candidate"]["set"]["content_sha256"] for r in reports.values()),
                }
                matched, unmatched = partial_records(
                    records,
                    completed=completed,
                    clients=plan.clients,
                    pending=len(jobs) - len(reports),
                )
            rows = _assess(root, plan, reports, matched)
            inspect, action = _next(rows)
            result: JsonObject = {
                "version": 1,
                "change": plan.change,
                "baseline_sha256": plan.reference,
                "storyboard_sha256": before.samples.sha256,
                "clients": list(plan.clients),
                "scope": {
                    "only_features": list(only),
                    "protected_features": list(protect),
                    "protected_ms": [list(w) for w in area.windows],
                    "locked_sprites": sum(area.locked),
                },
                "limits": {"max_seconds": max_seconds, "max_output_mib": max_output_mib},
                "stopped": stopped,
                "unmatched_measurements": unmatched,
                "pending": [{"method": m, "tolerance": n / 10_000} for m, n in jobs[len(rows) :]],
                "candidates": rows,
                "inspect_first": inspect,
                "next_step": action,
            }
            _write(root, "report.json", result)
            write_search(root, result, reports)
            if sum(p.stat().st_size for p in root.rglob("*") if p.is_file()) <= limit:
                break
            # Large inventories can put the final JSON over budget. Keep
            # earlier complete reviews and queue the last trial for a retry.
            last, _ = reports.popitem()
            shutil.rmtree(root / last)
            stopped = "max_output_mib"
        else:
            raise ValueError(f"Search stopped before the first complete trial. Check {stopped}")
        if inventory != _scan((stage, baseline)):
            raise ValueError("Staged files changed during the search")
        if destination.exists() or destination.is_symlink():
            raise FileExistsError("Search destination appeared during the experiment")
        root.rename(destination)
    return {
        **result,
        "path": str(destination / "index.html"),
        "report": str(destination / "report.json"),
    }
