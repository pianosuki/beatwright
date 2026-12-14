"""Validated scene-build settings stored in a project file."""

from __future__ import annotations

import math
import sys
from dataclasses import dataclass
from importlib.machinery import EXTENSION_SUFFIXES
from pathlib import Path
from typing import Literal, NotRequired, Self, TypedDict

from beatwright.model.paths import parts


class _BuildConfigDocument(TypedDict):
    schema_version: Literal[1]
    entries: list[str]
    roots: list[str]
    input_bytes: int
    external_bytes: int
    leased_bytes: int
    timeout_seconds: float
    python_dependencies: NotRequired[list[str]]


def python_dependency_name(path: Path) -> str:
    """Return the top-level import name of a declared package or module file."""
    name, _, _ = path.name.partition(".")
    if (
        not name.isidentifier()
        or name in sys.stdlib_module_names
        or name in {"beatwright", "beatwright_engine", "__main__"}
        or path.name not in {name, name + ".py", *(name + suffix for suffix in EXTENSION_SUFFIXES)}
    ):
        raise ValueError(f"Expected a top-level author package or module path at {path}")
    return name


@dataclass(frozen=True)
class CodeBuildConfig:
    """Entry modules, allowed source roots, and limits for capture and compilation."""

    entries: tuple[str, ...]
    roots: tuple[str, ...] = ("scenes", "data")
    input_bytes: int = 64 * 1024 * 1024
    external_bytes: int = 1024 * 1024 * 1024
    leased_bytes: int = 2 * 1024 * 1024 * 1024
    timeout_seconds: float = 6
    python_dependencies: tuple[str, ...] = ()

    @classmethod
    def parse(cls: type[Self], value: object) -> Self:
        """Validate a versioned scene build setting from the project file."""
        if not isinstance(value, dict) or value.get("schema_version") != 1:
            raise ValueError("scene_build needs schema_version 1")
        allowed = {"schema_version", *cls.__dataclass_fields__}
        if set(value) - allowed:
            raise ValueError(f"Unknown scene_build fields {sorted(set(value) - allowed)}")
        entries = value.get("entries")
        roots = value.get("roots", ["scenes", "data"])
        if (
            not isinstance(entries, list)
            or not 1 <= len(entries) <= 4
            or any(not isinstance(name, str) for name in entries)
            or len(set(entries)) != len(entries)
        ):
            raise ValueError("scene_build.entries must contain one to four unique module names")
        if any(
            not isinstance(name, str)
            or not all(part.isidentifier() for part in name.split("."))
            or name.split(".")[0] == "beatwright"
            for name in entries
        ):
            raise ValueError("Scene entries must be Python module names, such as scenes.main")
        if (
            not isinstance(roots, list)
            or not roots
            or any(not isinstance(name, str) for name in roots)
        ):
            raise ValueError("scene_build.roots must be a nonempty list of logical paths")
        for name in roots:
            parts(name)
            if name.split("/")[0].casefold() in {
                ".cache",
                ".jobs",
                "build",
                ".git",
                "media",
                "timeline",
            } or name in {
                "project.json",
                "lyrics.json",
                ".project.lock",
            }:
                raise ValueError(f"Source root overlaps managed inputs or outputs at {name}")
        for entry in entries:
            path = entry.replace(".", "/") + ".py"
            if not any(path == root or path.startswith(root + "/") for root in roots):
                raise ValueError(f"Scene entry {entry} must be inside a declared source root")
        dependencies = value.get("python_dependencies", [])
        if (
            not isinstance(dependencies, list)
            or len(dependencies) > 16
            or any(not isinstance(path, str) or not path or "\0" in path for path in dependencies)
        ):
            raise ValueError("scene_build.python_dependencies must list up to 16 module paths")
        dependency_names = {python_dependency_name(Path(path)).casefold() for path in dependencies}
        if len(dependency_names) != len(dependencies):
            raise ValueError("scene_build.python_dependencies must use unique import names")
        local_names = {root.split("/")[0].removesuffix(".py").casefold() for root in roots}
        if conflicts := dependency_names & local_names:
            raise ValueError(
                f"Python dependencies shadow these project source roots {sorted(conflicts)}"
            )
        options = {
            key: value[key]
            for key in cls.__dataclass_fields__
            if key not in {"entries", "roots", "python_dependencies"} and key in value
        }
        for key in ("input_bytes", "external_bytes", "leased_bytes"):
            if key in options and (type(options[key]) is not int or options[key] < 0):
                raise ValueError(f"scene_build.{key} must be a nonnegative integer")
        timeout = options.get("timeout_seconds", 6)
        if type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("scene_build.timeout_seconds must be a finite positive number")
        return cls(
            tuple(entries),
            tuple(sorted(set(roots))),
            python_dependencies=tuple(sorted(dependencies)),
            **options,
        )

    def document(self: Self) -> _BuildConfigDocument:
        """Serialize the configuration for project storage."""
        document: _BuildConfigDocument = {
            "schema_version": 1,
            "entries": list(self.entries),
            "roots": list(self.roots),
            "input_bytes": self.input_bytes,
            "external_bytes": self.external_bytes,
            "leased_bytes": self.leased_bytes,
            "timeout_seconds": self.timeout_seconds,
        }
        if self.python_dependencies:
            document["python_dependencies"] = list(self.python_dependencies)
        return document
