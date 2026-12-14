"""Write and publish a storyboard from a captured Python scene set."""

from __future__ import annotations

import hashlib
import json
import tempfile
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Self, cast

from beatwright.compiler.config import ConfiguredTimeline
from beatwright.compiler.registry import PublishedBuild, export_build
from beatwright.model import JsonObject
from beatwright.project import media_path
from beatwright.project.canvas import canvas_size
from beatwright.render.text_density import TextRasterTarget
from beatwright.targets.delivery import preflight_output, publish_output, validate_output
from beatwright.targets.osu.canvas import canvas_projection
from beatwright.targets.osu.commands import DrawOsuUnsupported, compact_line
from beatwright.targets.osu.naming import osb_stem, validate_stem
from beatwright.targets.osu.planning import prepare_draw_set
from beatwright.targets.osu.sections import HEADER, TAIL, require_closing


@dataclass(frozen=True)
class ExportProfile:
    """Optional byte ceiling and value precision for the delivered storyboard."""

    budget_bytes: int | None = None
    number_precision: int | None = None

    def __post_init__(self: Self) -> None:
        if self.budget_bytes is not None and (
            type(self.budget_bytes) is not int or self.budget_bytes <= 0
        ):
            raise ValueError("budget_bytes must be a positive integer")
        if self.number_precision is not None and (
            type(self.number_precision) is not int or not 1 <= self.number_precision <= 9
        ):
            raise ValueError("number_precision must be an integer from 1 to 9")


def build_osu(
    directory: Path,
    output: Path,
    name: str | None = None,
    profile: ExportProfile | None = None,
    *,
    _build: PublishedBuild | None = None,
    allow_static_bake: bool = True,
) -> JsonObject:
    """Write an osu! storyboard and its textures to a delivery folder.

    Returns the delivery manifest with the output path.
    """
    if type(allow_static_bake) is not bool:
        raise TypeError("allow_static_bake requires bool")
    if name is not None:
        validate_stem(name)
    directory, output = directory.resolve(), output.resolve()
    if _build is None:
        with export_build(
            directory, raster_target=lambda project: TextRasterTarget.osu(*canvas_size(project))
        ) as build:
            original = json.loads(build.inputs.snapshot.canonical_json)["project"]
            validate_output(directory, output, original, "osu")
            return _write_delivery(build, output, name, profile, allow_static_bake)
    return _write_delivery(_build, output, name, profile, allow_static_bake)


def _write_delivery(
    build: PublishedBuild,
    output: Path,
    name: str | None,
    profile: ExportProfile | None,
    allow_static_bake: bool,
) -> JsonObject:
    root, project = build.root, build.project
    with build.publication_guard():
        preflight_output(root, output, project, "osu")
    if profile is None:
        settings = cast("JsonObject", project.get("settings", {}))
        profiles = cast("JsonObject", settings.get("output_profiles", {}))
        profile = ExportProfile(**cast("JsonObject", profiles.get("osu", {})))
    places = profile.number_precision
    prepared, target_plan = prepare_draw_set(
        build.draw_resources,
        project,
        directory=root,
        allow_static_bake=allow_static_bake,
        sample=build.draw_frame,
    )
    sections = list(HEADER)
    assets: dict[str, bytes] = {}
    by_scene = {scene.id: [0, 0, 0] for scene in build.draw_resources.draws.values()}
    by_scope: dict[str, list[int]] = {}
    for treatment in prepared:
        lines: Sequence[str] = treatment.lines
        if places is not None:
            lines = [compact_line(line, places) for line in lines]
        sections.extend(lines)
        assets.update(treatment.assets)
        commands = [line for line in lines if line.startswith(" _")]
        if treatment.scope_id is not None:
            counts = by_scope.setdefault(treatment.scope_id, [0, 0, 0])
        else:
            (scene_id,) = treatment.source_scene_ids
            counts = by_scene[scene_id]
        counts[0] += treatment.command_count
        counts[1] += len(commands)
        counts[2] += sum(len(line.encode("utf-8")) + 1 for line in commands)
    sections.extend([*TAIL, ""])
    text = "\n".join(sections)
    require_closing(text)
    osb = text.encode("utf-8")
    asset_bytes = sum(len(data) for data in assets.values())
    projection = _package_size(root, project, len(osb) + asset_bytes, profile)
    stem = validate_stem(name if name is not None else osb_stem(project))
    payloads = {f"{stem}.osb": osb, **assets}
    manifest = {
        "schema_version": 1,
        "target": "osu",
        "source_signature": build.inputs.signature,
        "canvas_projection": canvas_projection(project),
        "profile": asdict(profile),
        "files": {
            path: {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
            for path, data in sorted(payloads.items())
        },
        "osb_name": stem,
        "osb_bytes": len(osb),
        "asset_bytes": asset_bytes,
        "asset_files": len(assets),
        "commands_by_scene": {key: counts[0] for key, counts in by_scene.items()},
        "commands_by_scope": {key: counts[0] for key, counts in by_scope.items()},
        "command_count": sum(counts[0] for counts in [*by_scene.values(), *by_scope.values()]),
        "command_lines_by_scene": {key: counts[1] for key, counts in by_scene.items()},
        "command_lines_by_scope": {key: counts[1] for key, counts in by_scope.items()},
        "command_line_count": sum(counts[1] for counts in [*by_scene.values(), *by_scope.values()]),
        "command_bytes_by_scene": {key: counts[2] for key, counts in by_scene.items()},
        "command_bytes_by_scope": {key: counts[2] for key, counts in by_scope.items()},
        "target_plan": target_plan,
        "shared_engine": build.engine,
        "input_snapshot": {
            "id": build.inputs.signature,
            "build_id": build.id,
            "manifest": build.inputs.manifest(),
        },
        **projection,
    }
    with build.publication_guard():
        output.parent.mkdir(parents=True, exist_ok=True)
        staging = tempfile.TemporaryDirectory(prefix=".beatwright-osu-", dir=output.parent)
    with staging as temporary:
        stage = Path(temporary)
        (stage / "sb").mkdir()
        for path, data in payloads.items():
            (stage / path).write_bytes(data)
        (stage / "manifest.json").write_text(
            json.dumps(manifest, sort_keys=True, indent=2) + "\n", encoding="utf-8"
        )
        with build.publication_guard():
            publish_output(root, output, project, "osu", stage)
    return {**manifest, "output": str(output)}


class _BudgetExceeded(ValueError):
    def __init__(self: Self, total: int, budget: int) -> None:
        self.total = total
        self.budget = budget
        super().__init__(f"Projected mapset requires {total:,} bytes, and the budget is {budget:,}")


def _package_size(
    directory: Path, project: JsonObject, storyboard_bytes: int, profile: ExportProfile | None
) -> JsonObject:
    source = project.get("source", {}).get("source_path")
    audio = project.get("media", {}).get("audio_path")
    if source:
        original = sum(
            path.stat().st_size
            for path in media_path(source, directory).parent.rglob("*")
            if path.is_file()
        )
        key = "source_mapset_bytes"
        note = "Original mapset plus new storyboard. This includes any existing storyboard."
    else:
        original = media_path(audio, directory).stat().st_size if audio else 0
        key = "source_audio_bytes"
        note = "Original audio plus new storyboard. Other beatmap files may add bytes."
    total = original + storyboard_bytes
    budget = profile.budget_bytes if profile is not None else None
    if budget is not None and total > budget:
        raise _BudgetExceeded(total, budget)
    return {
        key: original,
        "projected_complete_map_bytes": total,
        "size_projection_note": note,
        "budget_headroom_bytes": budget - total if budget is not None else None,
    }


def estimate_osu(
    directory: Path,
    name: str | None = None,
    profile: ExportProfile | None = None,
    *,
    allow_static_bake: bool = True,
    timeline: tuple[Path, str] | None = None,
) -> JsonObject:
    """Measure storyboard and texture bytes using the selected export settings.

    Unsupported output and budget overruns return reports with ready=False.
    """
    try:
        measured = _measure_osu(directory, name, profile, allow_static_bake, timeline)
    except (DrawOsuUnsupported, _BudgetExceeded) as error:
        negative: JsonObject = {
            "target": "osu",
            "ready": False,
            "issue": str(error),
            "issues": [str(error)],
            "code": "unsupported_target",
            "outputs": [],
        }
        if isinstance(error, _BudgetExceeded):
            negative.update(
                code="budget_exceeded",
                projected_complete_map_bytes=error.total,
                budget_bytes=error.budget,
                budget_headroom_bytes=error.budget - error.total,
            )
        return negative
    return {"ready": True, **measured}


def _measure_osu(
    directory: Path,
    name: str | None,
    profile: ExportProfile | None,
    allow_static_bake: bool,
    timeline: tuple[Path, str] | None,
) -> JsonObject:
    with tempfile.TemporaryDirectory(prefix="beatwright-estimate-") as temporary:
        output = Path(temporary) / "delivery"
        if timeline is None:
            result = build_osu(
                directory, output, name, profile, allow_static_bake=allow_static_bake
            )
        else:
            from beatwright.runtime.path_timeline import (
                KIND,
                UNSUPPORTED,
                PathSession,
                is_path_timeline,
            )
            from beatwright.targets.osu.timeline import build_osu_timeline

            if is_path_timeline(timeline[0]):
                from beatwright.project import load_project
                from beatwright.project.canvas import canvas_size

                project, _ = load_project(directory)
                with PathSession(
                    timeline[0], expected_sha256=timeline[1], expected_canvas=canvas_size(project)
                ) as paths:
                    return {
                        "target": "osu",
                        "ready": False,
                        "code": "unsupported_target",
                        "issue": UNSUPPORTED,
                        "issues": [UNSUPPORTED],
                        "representation": KIND,
                        "timeline_manifest_sha256": paths.manifest_sha256,
                        "samples": paths.report()["samples"],
                        "outputs": [],
                        "alternatives": [
                            "build video",
                            "compile an image timeline with wireframe()",
                        ],
                    }
            result = build_osu_timeline(
                directory,
                output,
                name,
                *timeline,
                profile=profile,
                require_configured=isinstance(timeline, ConfiguredTimeline),
            )
    del result["output"]
    return {**result, "estimate_kind": "measured_preflight"}
