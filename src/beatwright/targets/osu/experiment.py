"""Compare two staged linear sprite exports without changing either one."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

from PIL import ImageChops

from .brief import METRICS, read_brief, read_document
from .playback import playback_evidence
from .preview import SpritePreview
from .set_budget import _scan, measure_set
from .stream import profile_storyboard

if TYPE_CHECKING:
    from PIL import Image

    from beatwright.model import JsonObject

    from .brief import Brief
    from .samples import SampleReport


@dataclass(slots=True)
class _Export:
    preview: SpritePreview
    samples: SampleReport
    report: JsonObject
    costs: dict[str, int]


def _export(
    stage: Path, package: Path, plan: Brief, *, baseline: bool, project_save: bool
) -> _Export:
    if not project_save and "projected_raw_bytes" in plan.limits:
        raise ValueError("Use --project-save to evaluate projected_raw_bytes")
    measured = measure_set(stage, delivery=package, project_save=project_save)
    if baseline and measured["content_sha256"] != plan.reference:
        raise ValueError("Baseline set changed. Check the approved copy and reference_sha256")
    preview = SpritePreview(package)
    profile = profile_storyboard(preview.source)
    samples = preview.sample(plan.times)
    sha = measured["members"][preview.source.name]["sha256"]
    if samples.sha256 != sha or profile["sha256"] != sha:
        raise ValueError("Storyboard changed during the experiment")
    costs = {
        "raw_bytes": measured["raw"]["bytes"],
        "archive_bytes": measured["archive"]["bytes"],
        "storyboard_bytes": profile["source_bytes"],
        "commands": profile["commands"],
        "sprites": profile["sprites"],
        **{k: profile[k]["value"] for k in METRICS if k.startswith("peak_")},
    }
    if project_save:
        costs["projected_raw_bytes"] = measured["save_projection"]["raw"]["bytes"]
    return _Export(preview, samples, {"set": measured, "storyboard": profile}, costs)


def _metrics(plan: Brief, before: _Export, after: _Export) -> JsonObject:
    result: JsonObject = {}
    for name in METRICS:
        if name not in before.costs:
            continue
        a, b = before.costs[name], after.costs[name]
        entry: JsonObject = {"baseline": a, "candidate": b, "delta": b - a, "limit": None}
        if limit := plan.limits.get(name):
            entry["limit"] = {
                "max": limit.maximum,
                "source": limit.source,
                "kind": "hard" if limit.hard else "advisory",
                "margin": limit.maximum - b,
                "met": b <= limit.maximum,
            }
        result[name] = entry
    return result


def _save(image: Image.Image, root: Path, name: str) -> JsonObject:
    raw = hashlib.sha256(image.tobytes()).hexdigest()
    image.save(root / name, format="PNG", compress_level=2)
    return {"path": name, "pixel_sha256": raw}


def _images(
    plan: Brief, before: _Export, after: _Export, root: Path
) -> tuple[list[JsonObject], list[JsonObject]]:
    frames: list[JsonObject] = []
    results: dict[str, JsonObject] = {
        cue.name: {
            "id": cue.name,
            "threshold": cue.threshold,
            "max_pixels": cue.maximum,
            "samples": [],
            "failed_ms": [],
        }
        for cue in plan.cues
    }
    for t, a, b in zip(plan.times, before.samples.frames, after.samples.frames, strict=True):
        original = before.preview.draw(a, width=plan.width)
        revised = after.preview.draw(b, width=plan.width)
        difference = ImageChops.difference(original, revised)
        r, g, blue = difference.split()
        peak = ImageChops.lighter(ImageChops.lighter(r, g), blue)
        histogram = peak.histogram()
        frames.append(
            {
                "time_ms": t,
                "baseline": _save(original, root, f"{t}-baseline.png"),
                "candidate": _save(revised, root, f"{t}-candidate.png"),
                "difference": _save(peak, root, f"{t}-difference.png"),
                "baseline_active": len(a.sprites),
                "candidate_active": len(b.sprites),
                "max_channel_delta": peak.getextrema()[1],
                "changed_pixels": sum(histogram[1:]),
                "box": list(box) if (box := peak.getbbox()) else None,
            }
        )
        for cue in plan.cues:
            if t not in cue.times:
                continue
            count = sum(histogram[cue.threshold + 1 :])
            results[cue.name]["samples"].append({"time_ms": t, "pixels_over_threshold": count})
            if cue.maximum is not None and count > cue.maximum:
                results[cue.name]["failed_ms"].append(t)
    return frames, list(results.values())


def _playback_limits(plan: Brief, evidence: JsonObject) -> JsonObject:
    limits: JsonObject = {}
    for client, rules in plan.playback_limits.items():
        runs = evidence["clients"][client]
        for key, rule in rules.items():
            phase, statistic, _ = key.rsplit("_", 2)
            delta = runs[f"{phase}_delta"]
            value = delta[f"{statistic}_ms"]["candidate"] if delta is not None else None
            limits[f"{client} {key}"] = {
                "candidate": value,
                "max": rule.maximum,
                "kind": "hard" if rule.hard else "advisory",
                "source": rule.source,
                "met": None if value is None else value <= rule.maximum,
                "margin": None if value is None else rule.maximum - value,
            }
    return limits


def _decision(
    metrics: JsonObject, cues: list[JsonObject], clients: JsonObject, limits: JsonObject
) -> JsonObject:
    blockers: list[str] = []
    notes: list[str] = []
    for name, entry in metrics.items():
        limit = entry["limit"]
        if limit and not limit["met"]:
            (blockers if limit["kind"] == "hard" else notes).append(name)
    for name, limit in limits.items():
        if limit["met"] is False:
            (blockers if limit["kind"] == "hard" else notes).append(name)
    failed = [c["id"] for c in cues if c["failed_ms"]]
    if failed:
        verdict = "reject"
        action = "Inspect the first failed cue and restore its protected motion before another fit."
    elif blockers and blockers[0] in limits:
        verdict = "reject"
        action = f"Review {blockers[0]} with the recorded client settings before the next trial."
    elif blockers:
        verdict = "reject"
        action = f"Reduce {blockers[0]} by at least {-metrics[blockers[0]]['limit']['margin']} and compare a fresh export."
    elif not clients["complete"]:
        verdict = "needs_playback"
        action = "Record comparable runs for the requested clients and repeat with the same files."
    else:
        verdict = "review"
        action = (
            "Review the pictures, motion and measurements with the author before choosing a build."
        )
    return {
        "verdict": verdict,
        "failed_limits": blockers,
        "advisory_overruns": notes,
        "failed_cues": failed,
        "next_step": action,
    }


def _write(root: Path, name: str, data: JsonObject) -> None:
    (root / name).write_text(
        json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8"
    )


def _comparison(plan: Brief, before: _Export, after: _Export, root: Path) -> JsonObject:
    frames, cues = _images(plan, before, after, root)
    return {
        "version": 1,
        "change": plan.change,
        "width": plan.width,
        "height": plan.width // 16 * 9,
        "metrics": _metrics(plan, before, after),
        "cues": cues,
        "frames": frames,
        "baseline": before.report,
        "candidate": after.report,
    }


def _finish(root: Path, report: JsonObject, clients: JsonObject, plan: Brief) -> None:
    from .review import write_review

    report["playback"] = clients
    report["playback_limits"] = _playback_limits(plan, clients)
    report["decision"] = _decision(
        report["metrics"], report["cues"], clients, report["playback_limits"]
    )
    _write(root, "report.json", report)
    write_review(root, report)


def experiment(
    stage: Path,
    baseline: Path,
    candidate: Path,
    brief: Path,
    output: Path,
    *,
    measurements: Path | None = None,
    project_save: bool = False,
) -> JsonObject:
    """Review a single change on a pinned mapset. Every verdict needs a human decision."""
    plan = read_brief(brief)
    records = read_document(measurements, 4 * 1024 * 1024) if measurements is not None else []
    if output.exists() or output.is_symlink():
        raise FileExistsError("Choose a new output directory for the experiment")
    destination = output.resolve()
    if any(p.is_symlink() or not p.is_dir() for p in (stage, baseline, candidate)):
        raise ValueError("Use real directories for the stage and sprite packages")
    stage, baseline, candidate = (p.resolve(strict=True) for p in (stage, baseline, candidate))
    roots = (stage, baseline, candidate)
    if any(destination.is_relative_to(p) for p in roots):
        raise ValueError("Keep the review outside the stage and both sprite packages")
    if any(a.is_relative_to(b) for a in roots for b in roots if a != b) or len(set(roots)) != 3:
        raise ValueError("Use separate directories for the stage and sprite packages")
    inventory = (_scan((stage, baseline)), _scan((stage, candidate)))
    before = _export(stage, baseline, plan, baseline=True, project_save=project_save)
    after = _export(stage, candidate, plan, baseline=False, project_save=project_save)
    clients = playback_evidence(
        records,
        baseline_sha256=plan.reference,
        candidate_sha256=after.report["set"]["content_sha256"],
        clients=plan.clients,
    )
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent, prefix=".experiment-") as tmp:
        root = Path(tmp) / "review"
        root.mkdir()
        report = _comparison(plan, before, after, root)
        _finish(root, report, clients, plan)
        if inventory != (_scan((stage, baseline)), _scan((stage, candidate))):
            raise ValueError("Mapset or artwork changed during the experiment")
        if destination.exists() or destination.is_symlink():
            raise FileExistsError("Review destination appeared during the experiment")
        root.rename(destination)
    return {
        "path": str(destination / "index.html"),
        "report": str(destination / "report.json"),
        "baseline_sha256": plan.reference,
        "candidate_sha256": after.report["set"]["content_sha256"],
        "metrics": report["metrics"],
        "cues": report["cues"],
        "playback": clients,
        "playback_limits": report["playback_limits"],
        **report["decision"],
    }
