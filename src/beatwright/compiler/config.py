"""Explicit code-project entry modules and compilation budgets."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING

from beatwright.project.scene_build import CodeBuildConfig
from beatwright.project.timeline_build import ConfiguredTimeline as ConfiguredTimeline
from beatwright.project.timeline_build import configured_timeline as configured_timeline

if TYPE_CHECKING:
    from beatwright.project import EditReceipt


def configure_scenes(
    directory: Path,
    expected_revision: int,
    entries: Iterable[str],
    roots: Iterable[str] | None = None,
    *,
    input_bytes: int | None = None,
    timeout_seconds: float | None = None,
    python_dependencies: Iterable[str] | None = None,
) -> EditReceipt:
    """Store validated scene modules, source roots and capture limits at the expected revision."""
    from beatwright.project import _commit, load_project

    project, lyrics = load_project(directory)
    previous = (
        project.get("scene_build", {}) if isinstance(project.get("scene_build"), dict) else {}
    )
    if roots is None:
        roots = previous.get("roots") or ("scenes", "data")
    if isinstance(entries, str) or isinstance(roots, str) or isinstance(python_dependencies, str):
        raise TypeError("Pass the names as a sequence, such as a list of strings")
    document = {"schema_version": 1, "entries": list(entries), "roots": list(roots)}
    # Raising a time budget must leave the project's byte limits intact.
    for key in (
        "input_bytes",
        "external_bytes",
        "leased_bytes",
        "timeout_seconds",
        "python_dependencies",
    ):
        if key in previous:
            document[key] = previous[key]
    if input_bytes is not None:
        document["input_bytes"] = input_bytes
    if timeout_seconds is not None:
        document["timeout_seconds"] = timeout_seconds
    if python_dependencies is not None:
        document["python_dependencies"] = list(python_dependencies)
    config = CodeBuildConfig.parse(document)
    project["scene_build"] = config.document()
    return _commit(directory, project, lyrics, expected_revision, kind="configure_scenes")


def configure_timeline_build(directory: Path, expected_revision: int, module: str) -> EditReceipt:
    """Store the validated Timeline module at the expected revision."""
    from beatwright.project import _commit, load_project
    from beatwright.project.scene_build import CodeBuildConfig
    from beatwright.project.timeline_build import timeline_build_document

    project, lyrics = load_project(directory)
    settings = project.get("scene_build")
    if settings is None:
        raise ValueError("Declare scene modules before a timeline module")
    roots = CodeBuildConfig.parse(settings).roots
    project["timeline_build"] = timeline_build_document(module, roots)
    return _commit(directory, project, lyrics, expected_revision, kind="configure_timeline")


def register_timeline(
    directory: Path,
    expected_revision: int,
    staged: Path,
    *,
    manifest_sha256: str,
    source_sha256: str,
    page_inputs_sha256: str | None = None,
) -> EditReceipt:
    """Install verified pages only if the records and sources are still current."""
    from beatwright.compiler.inputs import capture_sources
    from beatwright.project import _commit, load_project, timeline_inputs_sha256

    project, lyrics = load_project(directory)
    registration = {
        "directory": "timeline",
        "sha256": manifest_sha256,
        "revision": expected_revision + 1,
        "inputs_sha256": timeline_inputs_sha256(project, lyrics),
        "source_sha256": source_sha256,
    }
    if page_inputs_sha256 is not None:
        registration["page_inputs_sha256"] = page_inputs_sha256
    project["compiled_timeline"] = registration
    return _commit(
        directory,
        project,
        lyrics,
        expected_revision,
        kind="compile_timeline",
        staged_timeline=staged,
        timeline_sources=lambda: capture_sources(directory, _locked=True),
    )
