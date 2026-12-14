"""List commands and offline guides, and check the local runtime."""

from __future__ import annotations

import argparse
import platform
import re
import shutil
import subprocess
import sys
import sysconfig
from collections.abc import Mapping
from pathlib import Path
from typing import NamedTuple

from PIL import features

from beatwright.exits import (
    EXIT_CONFLICT,
    EXIT_ERROR,
    EXIT_INTERNAL,
    EXIT_INTERRUPTED,
    EXIT_NEGATIVE,
    EXIT_SUCCESS,
    EXIT_USAGE,
)
from beatwright.imports.rhythm import native_rulesets
from beatwright.model import JsonObject
from beatwright.project import SCHEMA_VERSION, load_project, media_path
from beatwright.render.typography import renderer_signature
from beatwright.runtime.engine import engine_bundle, engine_directory, native_module

EXIT_CODES = {
    str(EXIT_SUCCESS): "success",
    str(EXIT_ERROR): "user error",
    str(EXIT_USAGE): "usage error",
    str(EXIT_NEGATIVE): "preflight negative",
    str(EXIT_CONFLICT): "revision conflict",
    str(EXIT_INTERNAL): "internal error",
    str(EXIT_INTERRUPTED): "interrupted",
}


class _Guide(NamedTuple):
    source: str
    purpose: str
    chapters: tuple[str, ...] = ()


_TOPICS = {
    "agent": _Guide(
        "agents/quickstart.md", "Start a task, check the result and recover from errors"
    ),
    "map-rhythm": _Guide(
        "guides/beatmap-phrase.md", "Animate attacks in a difficulty", ("rulesets", "figures")
    ),
    "rulesets": _Guide("guides/rulesets.md", "Read notes, holds and subdivisions by ruleset"),
    "figures": _Guide("guides/map-figures.md", "Measure slider paths and patterns in osu!standard"),
    "first-scene": _Guide("guides/first-scene.md", "Create and edit a moving rectangle"),
    "authoring": _Guide("guides/authoring.md", "Write scenes and timelines"),
    "python": _Guide("guides/python-builds.md", "Compile, inspect frames and export from Python"),
    "export": _Guide("guides/preview-and-export.md", "Preview, render video and export to osu!"),
    "lyrics": _Guide("guides/timing-lyrics.md", "Time and edit lyrics"),
    "spatial": _Guide(
        "guides/spatial.md",
        "Animate geometry and cameras",
        ("motion", "paths", "projection", "lighting", "figures", "sprites"),
    ),
    "motion": _Guide("guides/motion-fitting.md", "Sample and fit a moving wireframe"),
    "paths": _Guide("guides/paths.md", "Render connected strokes and save a path timeline"),
    "projection": _Guide("guides/projection.md", "Project 3D geometry and test visibility"),
    "lighting": _Guide("guides/lighting.md", "Draw a panorama, color a highlight and mask a view"),
    "sprites": _Guide("guides/direct-sprites.md", "Write projected sprites directly to osu!"),
    "workflow": _Guide(
        "guides/agentic-workflow.md",
        "Plan, edit, optimize and deliver a storyboard",
        ("optimize", "troubleshooting"),
    ),
    "optimize": _Guide("guides/optimize.md", "Compare storyboard size, motion and playback"),
    "troubleshooting": _Guide("guides/troubleshooting.md", "Resolve build and revision errors"),
    "contract": _Guide("agents/cli-contract.md", "Read the JSON, exit code and revision rules"),
    "api": _Guide("reference/build-api.md", "Look up supported Python build signatures"),
    "install": _Guide("guides/install.md", "Install Beatwright and download example projects"),
}


def _topics() -> list[dict[str, str]]:
    """List available guide keys without loading their contents."""
    return [{"topic": name, "purpose": guide.purpose} for name, guide in _TOPICS.items()]


def _sections(text: str) -> dict[str, tuple[str, str]]:
    """Index second-level headings outside code blocks by their Markdown anchor."""
    result: dict[str, tuple[str, str]] = {}
    start = 0
    key = title = ""
    fenced = False
    for match in re.finditer(r"^(?:```.*|## .+)$", text, flags=re.MULTILINE):
        if match[0].startswith("```"):
            fenced = not fenced
        elif not fenced:
            if key:
                result[key] = (title, text[start : match.start()].rstrip())
            title = match[0][3:].strip()
            key = re.sub(r"[^\w -]", "", title.lower()).replace(" ", "-")
            if key in result:
                raise ValueError(f"Duplicate guide section: {key}")
            start = match.start()
    if key:
        result[key] = (title, text[start:].rstrip())
    return result


def read_guide(topic: str | None, section: str | None, *, list_only: bool) -> JsonObject:
    """Return a topic index, section index, complete page or one named section."""
    if topic is None:
        if section is not None:
            raise ValueError("Choose a guide before selecting a section. Run beatwright guide.")
        return {"topics": _topics()}
    if topic not in _TOPICS:
        raise ValueError(f"Unknown guide {topic!r}. Run beatwright guide to list topics.")
    item = _TOPICS[topic]
    package = Path(__file__).resolve().parent
    docs = package / "docs"
    if not docs.is_dir() and package.parent.name == "src":
        docs = package.parent.parent / "docs"
    # Index each page separately so the last section ends before the next chapter's title.
    pages = []
    index: dict[str, tuple[str, str]] = {}
    for name in (topic, *item.chapters):
        page = (docs / _TOPICS[name].source).read_text(encoding="utf-8").rstrip()
        pages.append(page)
        for key, entry in _sections(page).items():
            if key in index:
                raise ValueError(f"Duplicate guide section: {key}")
            index[key] = entry
    result: JsonObject = {"topic": topic, "purpose": item.purpose}
    if list_only:
        result["sections"] = [{"section": key, "title": title} for key, (title, _) in index.items()]
        return result
    if section is not None:
        if section not in index:
            raise ValueError(f"Unknown section {section!r}. Run beatwright guide {topic} --list.")
        body = index[section][1]
        result["section"] = section
    else:
        body = "\n\n".join(pages)
    result["markdown"] = body + "\n"
    return result


def _json_value(value: object) -> object:
    """Use the value directly if JSON supports it. Otherwise use its string form."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (list, tuple)):
        return [_json_value(item) for item in value]
    return str(value)


def _option_entry(action: argparse.Action) -> JsonObject:
    """Describe one flag and the value it accepts."""
    default = None if action.default is argparse.SUPPRESS else _json_value(action.default)
    choices = list(action.choices) if isinstance(action.choices, (list, tuple)) else None
    return {
        "flags": list(action.option_strings),
        "dest": action.dest,
        "nargs": action.nargs,
        "metavar": _json_value(action.metavar),
        "default": default,
        "required": bool(action.required),
        "choices": choices,
        "help": "" if action.help == argparse.SUPPRESS else action.help or "",
    }


def _argument_entry(action: argparse.Action) -> JsonObject:
    """Describe one positional argument."""
    choices = list(action.choices) if isinstance(action.choices, (list, tuple)) else None
    return {
        "name": action.dest,
        "metavar": _json_value(action.metavar),
        "help": action.help or "",
        "required": bool(action.required),
        "nargs": action.nargs,
        "choices": choices,
    }


def _command_entry(
    name: str,
    parser: argparse.ArgumentParser,
    flat: Mapping[str, argparse.ArgumentParser] | None = None,
    groups: Mapping[str, Mapping[str, str]] | None = None,
) -> JsonObject:
    """Describe a command, its arguments, flags and subcommands.

    For grouped commands, read the arguments from the parser that handles
    the request after alias resolution.
    """
    arguments = []
    options = []
    subcommands = []
    children = groups.get(name, {}) if groups else {}
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for child_name, child in sorted(action.choices.items()):
                target = child
                if flat is not None and child_name in children:
                    target = flat.get(children[child_name], child)
                entry = _command_entry(child_name, target, flat, groups)
                entry["name"] = child_name
                subcommands.append(entry)
        elif action.option_strings:
            if action.option_strings != ["-h", "--help"]:
                options.append(_option_entry(action))
        else:
            arguments.append(_argument_entry(action))
    return {
        "name": name,
        "help": parser.description or "",
        "arguments": arguments,
        "options": options,
        "subcommands": subcommands,
    }


def parser_catalog(
    parser: argparse.ArgumentParser,
    visible: set[str] | None = None,
    groups: Mapping[str, Mapping[str, str]] | None = None,
) -> JsonObject:
    """List the public commands and flags in the argument parser."""
    commands = []
    for action in parser._actions:
        if not isinstance(action, argparse._SubParsersAction):
            continue
        flat = dict(action.choices)
        for name, child in sorted(action.choices.items()):
            if visible is not None and name not in visible:
                continue
            entry = _command_entry(name, child, flat, groups)
            entry["flags"] = sorted(
                {
                    option
                    for item in child._actions
                    for option in item.option_strings
                    if option not in {"-h", "--help"}
                }
            )
            commands.append(entry)
    return {"commands": commands, "exit_codes": EXIT_CODES}


def catalog(
    parser: argparse.ArgumentParser | None = None,
    visible: set[str] | None = None,
    groups: Mapping[str, Mapping[str, str]] | None = None,
    *,
    path: list[str] | None = None,
) -> JsonObject:
    """List the authoring, preview, lyric and delivery features exposed by the CLI."""
    document: JsonObject = {
        "schema_version": 1,
        "project_schema_version": SCHEMA_VERSION,
        "rulesets": native_rulesets(),
        "platform": "linux_x86_64_glibc_cp315",
        "authoring": {
            "module": "beatwright.author",
            "entry": "build(ctx)",
            "timing": ["explicit_timing_json_v1", "patch-word"],
        },
        "guides": _topics(),
        "inputs": ["audio_free_scene", "local_audio", "osu_beatmap"],
        "preview": {
            "command": "preview",
            "loopback_only": True,
            "read_only": True,
            "source_reload": True,
            "audio_seek_and_speed": True,
        },
        "lyrics": {
            "command": "lyrics",
            "loopback_only": True,
            "edits": ["timing", "wording", "import", "undo_redo"],
        },
        "delivery": {
            "osu": {
                "format": ".osb + referenced PNGs",
                "preflight": "plan --target osu",
                "default_treatments": ["direct", "bounded_static_raster"],
                "direct_only_option": "--direct-only",
                "native_client_verified": False,
            },
            "video": {"format": "mp4_h264_aac", "requires_ffmpeg": True},
        },
    }
    if parser is not None:
        parser_dump = parser_catalog(parser, visible, groups)
        if path:
            candidates = parser_dump["commands"]
            for part in path:
                selected = next((item for item in candidates if item["name"] == part), None)
                if selected is None:
                    choices = ", ".join(item["name"] for item in candidates)
                    raise ValueError(
                        f"Unknown command path: {' '.join(path)}. "
                        + (
                            f"Choose from {choices}."
                            if choices
                            else "Check the parent command's options."
                        )
                    )
                candidates = selected["subcommands"]
            return {
                "schema_version": 1,
                "path": path,
                "command": selected,
                "exit_codes": EXIT_CODES,
            }
        document["commands"] = parser_dump["commands"]
        document["exit_codes"] = parser_dump["exit_codes"]
    return document


def _command(command: str, args: list[str]) -> JsonObject:
    executable = shutil.which(command)
    if not executable:
        return {"available": False, "path": None, "version": None}
    try:
        result = subprocess.run(
            [executable, *args],
            capture_output=True,
            text=True,
            timeout=8,
            check=False,
        )
    except OSError, subprocess.TimeoutExpired:
        return {"available": False, "path": executable, "version": None}
    return {
        "available": result.returncode == 0,
        "path": executable,
        "version": result.stdout.splitlines()[0] if result.stdout else None,
    }


def doctor(directory: Path | None = None) -> JsonObject:
    """Inspect the local runtime and an optional project without changing either."""
    ffmpeg = _command("ffmpeg", ["-version"])
    ffprobe = _command("ffprobe", ["-version"])
    encoders = {"libx264": False, "aac": False}
    if ffmpeg["available"]:
        try:
            result = subprocess.run(
                [ffmpeg["path"], "-hide_banner", "-encoders"],
                capture_output=True,
                text=True,
                timeout=8,
                check=False,
            )
            if result.returncode == 0:
                for name in encoders:
                    encoders[name] = any(
                        line.split()[1:2] == [name] for line in result.stdout.splitlines()
                    )
        except OSError, subprocess.TimeoutExpired:
            pass
    python_supported = (
        sys.implementation.name == "cpython"
        and sys.version_info[:2] == (3, 15)
        and not sysconfig.get_config_var("Py_GIL_DISABLED")
    )
    checks = {
        "python": {
            "version": platform.python_version(),
            "supported": python_supported,
        },
        "platform": platform.system().lower(),
        "architecture": platform.machine(),
        "libc": {"name": platform.libc_ver()[0], "version": platform.libc_ver()[1]},
        "text_rendering_ready": features.check("raqm"),
        "text_renderer": renderer_signature(),
        "ffmpeg": ffmpeg,
        "ffprobe": ffprobe,
        "video_encoders": encoders,
        "video_dependencies_ready": ffmpeg["available"]
        and ffprobe["available"]
        and all(encoders.values()),
    }
    try:
        import fastapi  # noqa: F401
        import uvicorn  # noqa: F401

        editor_available = True
    except ImportError:
        editor_available = False
    checks["editor"] = {
        "available": editor_available,
        "hint": None if editor_available else 'pip install "beatwright[editor]"',
    }
    installed = engine_directory() is not None
    engine_available = False
    try:
        bundle = engine_bundle()
        native_module()
    except (OSError, ValueError) as error:
        checks["shared_engine"] = {"installed": installed, "available": False, "error": str(error)}
    else:
        engine_available = True
        checks["shared_engine"] = {"installed": True, "available": True, **bundle.identity()}
    render_ready = engine_available and bool(checks["text_rendering_ready"])
    checks["ready"] = {
        "render": render_ready,
        "video": render_ready and bool(checks["video_dependencies_ready"]),
        "preview": render_ready and editor_available,
    }
    project_info = None
    if directory is not None:
        if not (directory / "project.json").is_file():
            raise ValueError(f"Not a Beatwright project: {directory}")
        project, _ = load_project(directory)
        audio_path = project["media"].get("audio_path")
        background_path = project["media"].get("background_path")
        project_info = {
            "path": str(directory.resolve()),
            "id": project["id"],
            "revision": project["revision"],
            "source_adapter": project.get("source", {}).get("adapter", "manual"),
            "audio_path": audio_path,
            "audio_available": bool(audio_path and media_path(audio_path, directory).is_file()),
            "background_path": background_path,
            "background_expected": bool(
                background_path or project.get("source", {}).get("background_filename")
            ),
            "background_available": bool(
                background_path and media_path(background_path, directory).is_file()
            ),
        }
    required = python_supported and not (installed and not engine_available)
    return {
        "schema_version": 1,
        "checks": checks,
        "project": project_info,
        "exit_code": 0 if required else 1,
    }
