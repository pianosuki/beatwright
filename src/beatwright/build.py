"""Configure a project, compile its timeline and export the result.

Compiling a timeline or exporting a scene runs the project's Python code.
Only build projects you trust.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import NotRequired, cast

from beatwright.compiler.config import configure_scenes, configure_timeline_build
from beatwright.compiler.registry import BuildFailure, export_build
from beatwright.compiler.timeline import publish_timeline
from beatwright.model import JsonObject
from beatwright.project import CapturedSources, ConflictError, EditReceipt, load_project
from beatwright.targets.osu.package import package_osu

__all__ = [
    "BuildFailure",
    "CompileReceipt",
    "compile_timeline",
    "configure_scenes",
    "configure_timeline_build",
    "export_osu",
    "export_playback",
    "export_video",
    "package_osu",
]


class CompileReceipt(EditReceipt):
    """Count drawables in image timelines and samples in connected paths."""

    timeline_sha256: str
    pages: int
    reused: int
    artwork: int
    warnings: list[object]
    timing_ms: dict[str, int]
    drawables: NotRequired[int]
    kind: NotRequired[str]
    samples: NotRequired[int]
    runs: NotRequired[int]
    fps: NotRequired[int]
    duration_ms: NotRequired[int]


def _check_revision(directory: Path, expected: int) -> JsonObject:
    if type(expected) is not int or expected < 0:
        raise ValueError("expected_revision must be a nonnegative integer")
    project, _ = load_project(directory)
    if project["revision"] != expected:
        raise ConflictError(f"Expected revision {expected}, current revision {project['revision']}")
    return project


def compile_timeline(directory: Path, expected_revision: int) -> CompileReceipt:
    """Run the configured timeline and register it in one project revision.

    Pass the last edit's revision. A concurrent edit raises ConflictError.
    BuildFailure gives the scene diagnostics for a failed worker.
    """
    project = _check_revision(directory, expected_revision)
    if project.get("timeline_build") is None:
        raise ValueError(
            "Declare a timeline module with configure_timeline_build or beatwright project timeline before compiling"
        )
    try:
        with export_build(directory) as build:
            if build.timeline is None:
                raise ValueError("The configured timeline module produced no timeline")
            return cast(
                CompileReceipt,
                publish_timeline(
                    directory, build.timeline, expected_revision, capture_root=build.root
                ),
            )
    except BuildFailure:
        # The project may have changed while the worker compiled the timeline.
        _check_revision(directory, expected_revision)
        raise


def _profile[T](
    directory: Path,
    target: str,
    overrides: Mapping[str, object],
    kind: type[T],
    *,
    keep_none: bool = False,
) -> T:
    from beatwright.project.canvas import video_dimensions

    if not isinstance(overrides, dict):
        raise ValueError("Profile overrides must be a JSON object")
    project = load_project(directory)[0]
    saved = project.get("settings", {}).get("output_profiles", {}).get(target, {})
    if target == "video":
        saved = {**video_dimensions(project), **saved}
    # An omitted option inherits the project setting. To clear a saved value,
    # set it to null in the profile.
    supplied = {key: value for key, value in overrides.items() if keep_none or value is not None}
    return kind(**{**saved, **supplied})


def _require_current_timeline(directory: Path, *, allow_stale: bool) -> None:
    """Reject an export if the project has changed since compilation."""
    from beatwright.project import (
        StaleTimelineError,
        directory_issues,
        timeline_status,
    )

    if allow_stale:
        return
    project, lyrics = load_project(directory)
    # Export reads the compiled timeline without importing scene modules.
    # Check syntax here so a broken edit can't silently export the previous build.
    broken: dict[str, dict[str, object]] = {}
    for issue in directory_issues(directory, project):
        if issue["kind"] != "scene_syntax":
            continue
        scene_file = str(issue["scene_file"])
        entry = scene_file.removesuffix(".py").replace("/", ".")
        broken[entry] = {
            "scene_file": scene_file,
            "entry": entry,
            "line": issue["line"],
            "message": issue["message"],
        }
    if broken:
        raise BuildFailure(broken)
    status = timeline_status(
        project, lyrics, _current_sources(directory), sources_checked=True, directory=directory
    )
    if status is None or not status["stale"]:
        return
    raise StaleTimelineError(
        "The compiled timeline no longer matches the project's records or sources. "
        f"Run beatwright timeline compile {directory} --revision {project['revision']}"
    )


def _current_sources(directory: Path) -> CapturedSources | None:
    """Capture inputs for a freshness check, or return None if capture fails.

    Project inspection reports file problems separately. Export captures its own inputs.
    """
    from beatwright.compiler.inputs import capture_sources

    try:
        return capture_sources(directory)
    except OSError, ValueError:
        return None


def _timeline_options(
    directory: Path,
    timeline: Path | None,
    digest: str | None,
    *,
    delivering: bool = False,
    allow_stale: bool = False,
) -> tuple[Path, str] | None:
    """Select the timeline and check whether the command can use it."""
    from beatwright.compiler.config import configured_timeline

    if type(allow_stale) is not bool:
        raise TypeError("allow_stale_timeline must be a boolean")
    if (timeline is None) != (digest is None):
        raise ValueError("Compiled timelines require both --timeline and --timeline-sha256")
    if digest is not None and (
        not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest)
    ):
        raise ValueError("A timeline SHA-256 must be 64 lowercase hexadecimal digits")
    configured = configured_timeline(directory)
    resolved = (timeline, digest) if timeline is not None and digest is not None else configured
    if resolved is None:
        return None
    if (
        delivering
        and configured is not None
        and (Path(resolved[0]).resolve(), resolved[1]) == (configured.directory, configured.sha256)
    ):
        _require_current_timeline(directory, allow_stale=allow_stale)
    return resolved


def export_osu(
    directory: Path,
    output: Path,
    *,
    name: str | None = None,
    budget_bytes: int | None = None,
    number_precision: int | None = None,
    direct_only: bool = False,
    timeline: Path | None = None,
    timeline_sha256: str | None = None,
    allow_stale_timeline: bool = False,
) -> JsonObject:
    """Write an osu! storyboard and textures. Set `direct_only` to reject static rasterization."""
    from beatwright.targets.osu.export import ExportProfile, build_osu
    from beatwright.targets.osu.timeline import build_osu_timeline

    if type(direct_only) is not bool:
        raise TypeError("direct_only must be a boolean")
    selected = _timeline_options(
        directory, timeline, timeline_sha256, delivering=True, allow_stale=allow_stale_timeline
    )
    profile = _profile(
        directory,
        "osu",
        {"budget_bytes": budget_bytes, "number_precision": number_precision},
        ExportProfile,
    )
    if selected is not None:
        return build_osu_timeline(
            directory, output, name, *selected, require_configured=timeline is None, profile=profile
        )
    return build_osu(directory, output, name, profile, allow_static_bake=not direct_only)


def export_video(
    directory: Path,
    output: Path,
    *,
    width: int | None = None,
    height: int | None = None,
    fps: int | None = None,
    crf: int | None = None,
    start_ms: int | None = None,
    end_ms: int | None = None,
    draft: bool = False,
    timeline: Path | None = None,
    timeline_sha256: str | None = None,
    allow_stale_timeline: bool = False,
    progress: Callable[[JsonObject], None] | None = None,
) -> JsonObject:
    """Render video.mp4 and a manifest. The optional end time is exclusive."""
    from beatwright.targets.video.export import VideoProfile
    from beatwright.targets.video.jobs import VideoJobs

    if type(draft) is not bool:
        raise TypeError("draft must be a boolean")
    selected = _timeline_options(
        directory, timeline, timeline_sha256, delivering=True, allow_stale=allow_stale_timeline
    )
    profile = _profile(
        directory, "video", {"width": width, "height": height, "fps": fps, "crf": crf}, VideoProfile
    )
    return VideoJobs(directory).run(
        output,
        profile,
        timeline=selected,
        start_ms=start_ms,
        end_ms=end_ms,
        draft=draft,
        progress=progress,
    )


def export_playback(
    directory: Path,
    output: Path,
    *,
    fps: int = 30,
    page_seconds: int = 2,
    timeline: Path | None = None,
    timeline_sha256: str | None = None,
    allow_stale_timeline: bool = False,
    progress: Callable[[int, int], None] | None = None,
) -> JsonObject:
    """Export a compiled image timeline as paged playback data."""
    from beatwright.targets.playback.export import PlaybackProfile, build_playback

    selected = _timeline_options(
        directory, timeline, timeline_sha256, delivering=True, allow_stale=allow_stale_timeline
    )
    if selected is None:
        raise ValueError("Playback requires a compiled timeline")
    return build_playback(
        directory,
        output,
        PlaybackProfile(fps=fps, page_seconds=page_seconds),
        timeline=selected,
        progress=progress,
    )
