"""Validated timeline-module setting stored in a project file."""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path
from typing import Literal, NamedTuple, TypedDict

from beatwright.model.paths import parts


class _TimelineBuildDocument(TypedDict):
    schema_version: Literal[1]
    module: str


class TimelineBuildError(ValueError):
    """The timeline_build setting is malformed."""


def parse_timeline_build(value: object, roots: tuple[str, ...]) -> _TimelineBuildDocument:
    """Validate a versioned timeline module setting against the declared roots."""
    if not isinstance(value, dict) or value.get("schema_version") != 1:
        raise TimelineBuildError("timeline_build needs schema_version 1")
    if set(value) != {"schema_version", "module"}:
        raise TimelineBuildError(
            f"Unknown timeline_build fields {sorted(set(value) - {'schema_version', 'module'})}"
        )
    module = value["module"]
    if (
        not isinstance(module, str)
        or not all(part.isidentifier() for part in module.split("."))
        or module.split(".")[0] == "beatwright"
    ):
        raise TimelineBuildError("timeline_build.module must be a Python module name")
    for name in roots:
        parts(name)
    path = module.replace(".", "/") + ".py"
    if not any(path == root or path.startswith(root + "/") for root in roots):
        raise TimelineBuildError(f"Timeline module {module} must be inside a declared source root")
    return {"schema_version": 1, "module": module}


def timeline_build_document(module: str, roots: tuple[str, ...]) -> _TimelineBuildDocument:
    """Validate a module name and return the stored project form."""
    return parse_timeline_build({"schema_version": 1, "module": module}, roots)


class ConfiguredTimeline(NamedTuple):
    """A project-local compiled timeline directory and its manifest SHA-256."""

    directory: Path
    sha256: str


def configured_timeline(
    directory: Path, *, project: Mapping[str, object] | None = None
) -> ConfiguredTimeline | None:
    """Resolve a compiled example artifact inside the selected project."""
    from beatwright.project import load_project

    directory = directory.resolve()
    if project is None:
        project, _ = load_project(directory)
    value = project.get("compiled_timeline")
    if value is None:
        return None
    if (
        type(value) is not dict
        or set(value)
        - {
            "directory",
            "sha256",
            "revision",
            "inputs_sha256",
            "source_sha256",
            "page_inputs_sha256",
        }
        or type(value.get("directory")) is not str
        or not value["directory"]
        or type(value.get("sha256")) is not str
        or re.fullmatch(r"[0-9a-f]{64}", str(value["sha256"])) is None
        or ("revision" in value and (type(value["revision"]) is not int or value["revision"] < 1))
        or any(
            type(value[key]) is not str or re.fullmatch(r"[0-9a-f]{64}", value[key]) is None
            for key in ("inputs_sha256", "source_sha256", "page_inputs_sha256")
            if key in value
        )
    ):
        raise ValueError("Invalid compiled timeline project setting")
    relative = Path(value["directory"])
    if relative.is_absolute() or not relative.parts or ".." in relative.parts:
        raise ValueError("Compiled timeline directory must be inside the selected project")
    artifact = (directory / relative).resolve()
    if artifact == directory or not artifact.is_relative_to(directory):
        raise ValueError("Compiled timeline directory must be inside the selected project")
    return ConfiguredTimeline(artifact, value["sha256"])
