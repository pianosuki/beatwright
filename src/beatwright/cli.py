"""Parse Beatwright commands and format their results for people or scripts."""

from __future__ import annotations

import argparse
import json
import math
import os
import shlex
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, Never, Self, cast

from beatwright import __version__
from beatwright.exits import (
    EXIT_CONFLICT,
    EXIT_ERROR,
    EXIT_INTERNAL,
    EXIT_INTERRUPTED,
    EXIT_NEGATIVE,
    EXIT_SUCCESS,
    EXIT_USAGE,
)

if TYPE_CHECKING:
    from fastapi import FastAPI


def _port(text: str) -> int:
    """Parse a TCP port for the loopback preview server."""
    value = int(text)
    if not 0 <= value <= 65535:
        raise argparse.ArgumentTypeError("port must be between 0 and 65535")
    return value


REVISION_HELP = "Expected revision number or 'current' to read it at write time"


def revision_value(text: str) -> int | str:
    """Parse a revision number or 'current'."""
    if text == "current":
        return text
    try:
        value = int(text)
    except ValueError as error:
        raise argparse.ArgumentTypeError("revision must be an integer or 'current'") from error
    if value < 0:
        raise argparse.ArgumentTypeError("revision must not be negative")
    return value


def _read_json(text: str) -> object:
    try:
        payload = (
            sys.stdin.read()
            if text == "-"
            else Path(text[1:]).read_text(encoding="utf-8")
            if text.startswith("@")
            else text
        )
        return json.loads(payload)
    except (OSError, UnicodeError) as error:
        raise argparse.ArgumentTypeError(f"cannot read JSON: {error}") from error
    except json.JSONDecodeError as error:
        raise argparse.ArgumentTypeError(
            f"invalid JSON: {error.msg} at line {error.lineno} column {error.colno}"
        ) from error


def json_object(text: str) -> dict[str, object]:
    """Read a JSON object from an inline value, @file or stdin."""
    value = _read_json(text)
    if not isinstance(value, dict):
        raise argparse.ArgumentTypeError("expected a JSON object")
    return value


def _name_change(text: str) -> dict[str, object]:
    if text == "-" or text.lstrip().startswith(("{", "@")):
        return json_object(text)
    return {"name": text}


def _snap_change(text: str) -> dict[str, object]:
    if text == "-" or text.lstrip().startswith(("{", "@")):
        return json_object(text)
    try:
        return {"snap_divisor": int(text)}
    except ValueError as error:
        raise argparse.ArgumentTypeError("expected an integer snap divisor") from error


def json_array(text: str) -> list[object]:
    """Read a JSON array from an inline value, @file or stdin."""
    value = _read_json(text)
    if not isinstance(value, list):
        raise argparse.ArgumentTypeError("expected a JSON array")
    return value


def serve(
    app: FastAPI,
    host: str,
    port: int,
    command: str,
    json_output: bool,
    *,
    token: str | None = None,
) -> None:
    """Serve one local page and announce the bound address before blocking."""
    import socket as _socket

    import uvicorn

    # Only the link we print includes the session token. Request logs would repeat it.
    config = uvicorn.Config(
        app,
        host=host,
        port=port,
        proxy_headers=False,
        ws="none",
        log_level="warning",
        access_log=False,
    )
    bound: _socket.socket = config.bind_socket()
    # An editor client can open the printed URL before Uvicorn starts its event loop.
    bound.listen(config.backlog)
    url = f"http://{host}:{bound.getsockname()[1]}"
    if token is not None:
        url = f"{url}/?token={token}"
    if json_output:
        print(
            json.dumps(
                {
                    "schema_version": 1,
                    "command": command,
                    "ok": True,
                    "data": {"url": url, "listening": True},
                },
                ensure_ascii=False,
            ),
            flush=True,
        )
    else:
        print(f"listening on {url}", file=sys.stderr, flush=True)
    uvicorn.Server(config).run(sockets=[bound])


def error_response(error: BaseException) -> dict[str, object]:
    """Map a command failure to its error code, message and recovery hint."""
    from beatwright.project import ConflictError, MissingMedia, StaleTimelineError
    from beatwright.targets.osu.commands import DrawOsuUnsupported

    native = sys.modules.get("beatwright_engine.native")
    if native is not None:
        if isinstance(error, native.CancelledError):
            return {"error": {"code": "internal", "message": "The operation was cancelled"}}
        if isinstance(error, native.RequestError):
            return {"error": {"code": "invalid_input", "message": str(error)}}

    details = getattr(error, "errors", None)
    if isinstance(details, dict) and details:
        media = [
            item
            for item in details.values()
            if isinstance(item, dict) and item.get("kind") == "missing_media"
        ]
        if len(details) == 1 and media:
            return {
                "error": {
                    "code": "missing_media",
                    "message": str(error),
                    "hint": "Run beatwright doctor PROJECT. Use beatwright track relink-audio or beatwright track relink-background to update the path.",
                }
            }
        return {"error": {"code": "scene_build_failed", "message": str(error), "details": details}}
    if isinstance(error, MissingMedia):
        return {
            "error": {
                "code": "missing_media",
                "message": str(error),
                "hint": "Run beatwright doctor PROJECT. Use beatwright track relink-audio or beatwright track relink-background to update the path.",
            }
        }
    if isinstance(error, ConflictError):
        return {"error": {"code": "stale_revision", "message": str(error)}}
    if isinstance(error, StaleTimelineError):
        return {
            "error": {
                "code": "stale_timeline",
                "message": str(error),
                "hint": "Run beatwright inspect PROJECT, then beatwright timeline compile PROJECT --revision REVISION. Use --allow-stale-timeline only if you want the previous build.",
            }
        }
    if isinstance(error, DrawOsuUnsupported):
        return {
            "error": {
                "code": "unsupported_target",
                "message": str(error),
                "hint": "Run beatwright plan PROJECT --target osu to see which operations need changes.",
            }
        }
    if isinstance(error, FileNotFoundError):
        name = Path(error.filename).name if error.filename else "file"
        return {"error": {"code": "not_found", "message": f"{name} not found"}}
    if not isinstance(
        error, (ValueError, OSError, KeyError, TypeError, RuntimeError, json.JSONDecodeError)
    ):
        return {"error": {"code": "internal", "message": "internal error"}}
    message = str(error)
    hint = None
    if message.startswith("Not a Beatwright project"):
        hint = "Check the directory for project.json. To start a new project, run beatwright init DIRECTORY."
    return {"error": {"code": "invalid_input", "message": message, "hint": hint}}


def result_document(command: str, result: object) -> dict[str, object]:
    """Wrap one successful result in the JSON envelope."""
    return {"schema_version": 1, "command": command, "ok": True, "data": result}


def failure_document(command: str, error: BaseException) -> dict[str, object]:
    """Wrap one failure in the JSON envelope."""
    return {"schema_version": 1, "command": command, "ok": False, **error_response(error)}


def verdict(command: str, result: object) -> int:
    """Return exit 3 for a negative check and 0 for other successful results."""
    if not isinstance(result, dict):
        return EXIT_SUCCESS
    if command in {"plan", "estimate"} and result.get("ready") is False:
        return EXIT_NEGATIVE
    if command == "validate" and result.get("issues"):
        return EXIT_NEGATIVE
    if command == "doctor" and result.get("exit_code"):
        return EXIT_NEGATIVE
    return EXIT_SUCCESS


def _count(value: int, unit: str, fmt: str = "") -> str:
    """Format a count for regular plurals such as frames and playback pages."""
    suffix = "" if abs(value) == 1 else "s"
    return f"{value:{fmt}} {unit}{suffix}"


def _raster_lines(plan: dict[str, Any]) -> list[str]:
    """Name rasterized layers, including those captured together across scenes."""
    lines: list[str] = []
    limit = 5
    count = 0
    for scene in plan.get("scenes", []):
        for operation in scene["operations"]:
            if operation["classification"] != "bounded_raster_bake":
                continue
            count += 1
            if len(lines) < limit:
                path = "/".join([scene["scene_id"], *operation["source_path"]])
                width, height = operation["raster_preparation"]["resolution"]
                lines.append(f"Raster  {path} ({width}x{height})")
    for output in plan.get("outputs", []):
        if output["kind"] != "canvas_scope":
            continue
        count += 1
        if len(lines) < limit:
            members = output["members"]
            paths = ["/".join([m["scene_id"], *m["source_path"]]) for m in members[:3]]
            if len(members) > len(paths):
                paths.append(f"+{len(members) - len(paths)} more")
            lines.append(f"Raster  {', '.join(paths)} (shared canvas)")
    if not count and plan.get("ready") and plan.get("scenes"):
        return ["No raster operations"]
    if count > len(lines):
        remaining = _count(count - len(lines), "more raster operation")
        lines.append(f"{remaining}. Use --json for details.")
    return lines


def summary_lines(command: str, result: object) -> list[str]:
    """Format a command result for the terminal."""
    if not isinstance(result, dict):
        return [str(result)]
    if command in {"alignment-status", "alignment-setup"}:
        state = "ready" if result["ready"] else "setup required"
        lines = [f"{result['language']} · {state}"]
        if not result["runtime_ready"]:
            lines.append("The CPU runtime needs a separate Python 3.12 environment.")
        if result["download_bytes"]:
            lines.append(f"Model download: {result['download_bytes'] / 1e6:.1f} MB")
        lines.extend(f"{item['name']}  {item['url']}" for item in result["sources"])
        if not result["ready"]:
            lines.append(f"Run beatwright lyric setup {result['language']}")
        return lines
    if command == "align-lyrics":
        saved = (
            f"Saved {result['output']}"
            if "output" in result
            else f"Added a track at revision {result['revision']}"
        )
        return [
            saved,
            f"{result['words']} words on grid 1/{result['divisor']} · {result['flags']} flagged for review",
        ]
    if command == "guide":
        if "markdown" in result:
            return [result["markdown"].rstrip()]
        if "topics" in result:
            return [
                "Run beatwright guide TOPIC. Add --list to see its sections.",
                *(f"{item['topic']:<14} {item['purpose']}" for item in result["topics"]),
            ]
        return [
            f"Run beatwright guide {result['topic']} --section NAME.",
            *(f"{item['section']}  {item['title']}" for item in result["sections"]),
        ]
    if command == "list-difficulties":
        return list(result["members"])
    if command == "check-playback":
        lines = [
            f"Verified {_count(result['frames'], 'frame')} in "
            f"{_count(result['pages'], 'playback page')} at {result['fps']} fps"
        ]
        if sample := result["sample"]:
            lines.append(
                f"Stored sample at {sample['sample_ms']:.3f} ms for {sample['requested_ms']} ms"
            )
            lines.append(_count(len(sample["drawables"]), "drawable"))
            lines.extend(
                f"Asset {item['asset']} opacity {item['opacity']:.6g}"
                for item in sample["drawables"]
            )
        return lines
    if command == "check-archive":
        return [
            f"Verified {_count(result['files'], 'file')} in {result['archive']}",
            f"SHA-256 {result['sha256']}",
        ]
    if command == "rhythm":
        phrase, counts = result["phrase"], result["counts"]
        keys = f" {phrase['columns']}K" if phrase["columns"] else ""
        return [
            f"{result['difficulty']} ({phrase['ruleset']}{keys}) "
            f"[{phrase['start_ms']}, {phrase['end_ms']}) ms",
            ", ".join(
                f"{count} {name.removesuffix('s') if count == 1 else name}"
                for name, count in counts.items()
            ),
            *(
                [
                    f"{_count(result['pulses']['count'], 'pulse')}, {result['pulses']['last_fade_room_ms']:g} ms after the last attack"
                ]
                if result["pulses"]["count"]
                else ["No pulses"]
            ),
            *(
                [
                    "Fractional attack times. See beatwright guide map-rhythm --section fractional-times."
                ]
                if result["pulses"]["fractional"]
                else []
            ),
        ]
    if command == "compare-timeline-delivery" and "compared_frames" in result:
        lines = [
            f"{_count(result['checked_count'], 'checkpoint', ',')}, {_count(result['matched_pairs'], 'matched pair', ',')}"
        ]
        if result["unmatched_frames"]:
            lines.append(
                f"Unpaired sprites at {_count(result['unmatched_frames'], 'checkpoint', ',')}, first at {result['first_unmatched_ms']:,} ms"
            )
        if result["compared_frames"]:
            lines.append(
                f"Median {result['median_displacement']:.4f} px, 95th percentile {result['p95_displacement']:.4f} px, worst {result['worst_displacement']:.4f} px at {result['worst_time_ms']:,} ms"
            )
        else:
            lines.append("No visible pairs to measure")
        if result["frames_out"]:
            lines.append(result["frames_out"])
        return lines
    if command == "refresh-rhythm":
        lines = [
            f"{result['ruleset']} [{result['start_ms']}, {result['end_ms']}) ms",
            f"{len(result['inserted'])} inserted, {len(result['removed'])} removed, "
            f"{len(result['changed'])} changed, {_count(len(result['possible_moves']), 'possible move')}, "
            f"{_count(len(result['edits']), 'edit')}, {_count(len(result['conflicts']), 'conflict')}",
        ]
        if result["conflicts"]:
            lines.extend(
                f"Conflict  {c['reason']}  {c.get('before', {}).get('time_ms', '')}"
                for c in result["conflicts"][:10]
            )
            lines.append("Use --json to inspect all conflicts. No files written.")
        elif "output" in result:
            lines.append(f"Exported a copy to {result['output']}")
        else:
            lines.append(
                f"To export a copy, add --output NEW_DIRECTORY --accept {result['review_sha256']}"
            )
        return lines
    if command in {"init", "demo"}:
        path = shlex.quote(str(result.get("path", "")))
        if command == "init" and result.get("timeline_build"):
            return [
                f"Created {result.get('name')} at {result.get('path', '')}",
                "Edit scenes/main.py and data/phrase.json, then compile the shot.",
                f"beatwright timeline compile {path} --revision {result['revision']}",
            ]
        return [
            f"Created {result.get('name')} at {result.get('path', '')}",
            f"Next: beatwright preview {path} --trust",
        ]
    if command == "inspect":
        project = result.get("project", {})
        lyrics = result.get("lyrics", {})
        tracks = len(project.get("tracks", [])) if isinstance(project, dict) else 0
        phrases = len(lyrics.get("phrases", [])) if isinstance(lyrics, dict) else 0
        revision = project.get("revision") if isinstance(project, dict) else "?"
        return [
            f"{project.get('name', 'project')} revision {revision}: {_count(tracks, 'track')}, {_count(phrases, 'phrase')}"
        ]
    if command == "doctor":
        checks = result.get("checks", {})
        engine = checks.get("shared_engine", {}) if isinstance(checks, dict) else {}
        ready = checks.get("ready", {}) if isinstance(checks, dict) else {}
        python = checks.get("python", {}) if isinstance(checks, dict) else {}
        lines = [
            f"Python supported   {bool(python.get('supported'))}",
            f"Engine available   {bool(engine.get('available'))}",
            f"Preview ready      {bool(ready.get('preview'))}",
            f"Rendering ready    {bool(ready.get('render'))}",
            f"Video ready        {bool(ready.get('video'))}",
        ]
        if project := result.get("project"):
            for label, key in (("Audio", "audio"), ("Background", "background")):
                path = project[f"{key}_path"]
                if project[f"{key}_available"]:
                    status = f"available ({path})"
                elif path:
                    status = f"missing ({path})"
                elif project.get(f"{key}_expected"):
                    status = "missing"
                else:
                    status = "not linked"
                lines.append(f"{label:<19}{status}")
        if engine.get("error"):
            lines.append(str(engine["error"]))
        editor = checks.get("editor", {})
        if isinstance(editor, dict) and editor.get("hint"):
            lines.append(f"To run the editor, use {editor['hint']}")
        return lines
    if command == "build":
        if "video_sha256" in result:
            return [f"Wrote {_count(result['frame_count'], 'frame')} to {result['output']}"]
        if "pages" in result and "directory" in result:
            return [
                f"Wrote {_count(result['frames'], 'frame')} in {_count(result['pages'], 'playback page')} "
                f"to {result['directory']}"
            ]
        size = result["osb_bytes"] + result["asset_bytes"]
        lines = [
            f"Wrote {_count(len(result['files']), 'storyboard file')} ({_count(size, 'byte')}) to {result['output']}"
        ]
        if package := result.get("package"):
            lines.append(f"Archive {package['output']} ({_count(package['bytes'], 'byte')})")
            lines.append(f"SHA-256 {package['sha256']}")
        return lines
    if command == "package-osu":
        return [f"Packaged {_count(result['files'], 'file')} in {result['output']}"]
    if command == "compare-save":
        before, after, changes = result["before"], result["after"], result["changes"]
        lines = [
            "Equivalent sprite tracks" if result["equivalent"] else "Different sprite tracks",
            f"{before['source_bytes']:,} → {_count(after['source_bytes'], 'byte', ',')}, "
            f"{before['sprites']:,} → {_count(after['sprites'], 'sprite', ',')}, "
            f"{before['commands']:,} → {_count(after['commands'], 'command', ',')}",
            f"{_count(changes['sprites_with_reordered_channels'], 'sprite', ',')} with reordered properties, "
            f"{_count(changes['numeric_format_only'], 'command', ',')} with equivalent number spellings",
        ]
        first = changes["first_difference"]
        if first is not None:
            where = f"sprite {first['sprite']}"
            if first["property"]:
                where += f", {first['property']} command {first['command']}"
            lines.append(f"First difference at {where} ({first['kind']})")
            for side in ("before", "after"):
                if record := first[side]:
                    lines.append(f"{side} line {record['line']}   {record['text']!r}")
        return lines
    if command == "optimize-delivery":
        lines = [
            f"{c['id']}   {_count(c['metrics']['raw_bytes']['delta'], 'byte', '+,')}   {c['verdict']}"
            for c in result["candidates"]
        ]
        if result["stopped"]:
            lines.append(f"Stopped at {result['stopped']}")
        return [*lines, result["next_step"], result["path"]]
    if command == "delivery-experiment":
        return [
            f"Decision   {result['verdict']}",
            result["next_step"],
            result["path"],
        ]
    if command == "measure-set":
        lines = [_count(result["files"], "file", ",")]
        for key, label in (("raw", "Unpacked"), ("archive", "OSZ")):
            size = result[key]
            suffix = (
                ""
                if size["margin_bytes"] is None
                else f"   {_count(size['margin_bytes'], 'byte', '+,')} remaining"
            )
            lines.append(f"{label}   {_count(size['bytes'], 'byte', ',')}{suffix}")
        if projection := result["save_projection"]:
            lines.append(
                f"Estimated unpacked size after an editor save   {_count(projection['raw']['bytes'], 'byte', ',')}"
            )
        lines.append(f"Content SHA-256   {result['content_sha256']}")
        lines.append(f"OSZ SHA-256   {result['archive']['sha256']}")
        if result["archive"]["path"]:
            lines.append(str(result["archive"]["path"]))
        return lines
    if command == "profile-delivery":
        lines = [
            f"{_count(result['source_bytes'], 'byte', ',')}, {_count(result['sprites'], 'sprite', ',')}, "
            f"{_count(result['commands'], 'command line', ',')}, {_count(result['segments'], 'segment', ',')}"
        ]
        for key, unit, detail in (
            ("peak_sprites", "live sprite", ""),
            ("peak_live_commands", "command", " on live sprites"),
            ("peak_command_starts", "command start", " in the next second"),
        ):
            peak = result[key]
            lines.append(f"{peak['at_ms']:,} ms   {_count(peak['value'], unit, ',')}{detail}")
        return lines
    if command in {"plan", "estimate"}:
        raster = _raster_lines(result.get("target_plan", result))
        if result.get("ready") is False and result.get("issue"):
            return [f"{command}: {result['issue']}", *raster]
        if result.get("target") == "video":
            return [
                f"{command}: {_count(result['frames'], 'frame')}, about {_count(result['projected_bytes'], 'byte')}"
            ]
        state = "ready" if result.get("ready", True) else "not ready"
        size = result.get("projected_complete_map_bytes")
        if size is None:
            return [f"{command}: {state}", *raster]
        lines = [f"{command}: {state}, {_count(size, 'projected byte')}", *raster]
        if note := result.get("size_projection_note"):
            lines.append(str(note))
        return lines
    if command == "validate":
        issues = result.get("issues", [])
        return [_count(len(issues), "issue") if issues else "no issues"]
    if command == "scene":
        if "drawables" in result:
            return [
                f"{result.get('scene_id')} at {result.get('time_ms')} ms: {_count(len(result.get('drawables', [])), 'drawable')}"
            ]
        return [_count(len(result.get("scenes", [])), "scene")]
    if command == "compile-timeline":
        pages = result.get("pages", 0)
        if result.get("kind") == "connected_paths":
            return [
                f"timeline: {_count(pages, 'page')}, {_count(result['samples'], 'sample')} "
                f"at {result['fps']} fps, {_count(result['runs'], 'path run')}"
            ]
        return [f"timeline: {_count(pages, 'page')}, {_count(result['drawables'], 'drawable')}"]
    if command == "video-jobs":
        return [_count(len(result.get("jobs", [])), "video job")]
    if command == "capabilities":
        if "command" in result:
            selected = result["command"]
            return [
                selected["help"],
                "Run beatwright " + " ".join(result["path"]) + " --help for syntax.",
            ]
        return [
            f"capabilities: {_count(len(result.get('commands', [])), 'command')}",
            *(
                f"{r['ruleset']} (Mode {r['mode']}, {r['source_format']})  "
                + ", ".join(r["attacks"])
                for r in result["rulesets"]
            ),
        ]
    return [f"{command}: ok"]


def emit(command: str, result: object, *, json_output: bool, quiet: bool, verbose: bool) -> int:
    """Print a summary or JSON and return the exit code."""
    if json_output:
        print(json.dumps(result_document(command, result), ensure_ascii=False, indent=2))
    elif not quiet:
        for line in summary_lines(command, result):
            print(line)
        if verbose:
            print(json.dumps(result, ensure_ascii=False, indent=2), file=sys.stderr)
    return verdict(command, result)


def paint(text: str, code: str, color: bool) -> str:
    """Apply ANSI color when enabled."""
    return f"\x1b[{code}m{text}\x1b[0m" if color else text


def report_failure(
    command: str, error: BaseException, *, json_output: bool, verbose: bool, color: bool
) -> int:
    """Print one failure and return its exit code."""
    from beatwright.project import ConflictError

    detail = error_response(error).get("error")
    assert isinstance(detail, dict)
    code = str(detail["code"])
    message = str(detail["message"])
    hint = detail.get("hint")
    if code == "internal":
        exit_code = EXIT_INTERNAL
        hint = hint or "Run the command again with --verbose to see the traceback."
    elif isinstance(error, ConflictError):
        exit_code = EXIT_CONFLICT
        hint = hint or "Run beatwright inspect PROJECT and review the changes before retrying."
    else:
        exit_code = EXIT_ERROR
    if json_output:
        failure: dict[str, object] = {"code": code, "message": message, "hint": hint}
        if detail.get("details"):
            failure["details"] = detail["details"]
        document = {
            "schema_version": 1,
            "command": command,
            "ok": False,
            "error": failure,
        }
        print(json.dumps(document, ensure_ascii=False, indent=2), file=sys.stderr)
    else:
        print(f"{paint('error', '31', color)}: {message}", file=sys.stderr)
        if hint:
            print(f"{paint('hint', '2', color)}: {hint}", file=sys.stderr)
    if verbose:
        import traceback

        traceback.print_exception(error, file=sys.stderr)
    return exit_code


GROUPS = {
    "project": {
        "canvas": "set-settings",
        "profile": "set-output-profile",
        "scenes": "set-scenes",
        "timeline": "set-timeline",
        "tempo": "set-tempo",
    },
    "track": {
        "add": "add-track",
        "patch": "patch-track",
        "move": "move-track",
        "remove": "remove-track",
        "relink-audio": "relink-audio",
        "relink-background": "relink-background",
    },
    "lyric": {
        "setup": "alignment-setup",
        "status": "alignment-status",
        "align": "align-lyrics",
        "import": "import-lyrics",
        "timing": "import-timing",
        "reimport": "reimport-lyrics",
        "resolve": "resolve-reimport",
    },
    "repeat": {
        "link": "link-repeat",
        "unlink": "unlink-repeat",
        "propagate": "propagate-repeat",
        "revert": "revert-repeat-word",
    },
    "timeline": {
        "compile": "compile-timeline",
        "verify": "verify-timeline",
        "frame": "timeline-frame",
    },
    "check": {
        "archive": "check-archive",
        "playback": "check-playback",
        "experiment": "delivery-experiment",
        "optimize": "optimize-delivery",
        "budget": "measure-set",
        "profile": "profile-delivery",
        "save": "compare-save",
        "render": "render-delivery",
        "compare": "compare-delivery",
        "audit": "audit-delivery",
        "compare-timeline": "compare-timeline-delivery",
    },
    "jobs": {"list": "video-jobs", "show": "video-job", "cancel": "cancel-video"},
    "library": {"folders": "libraries", "mapsets": "mapsets", "difficulties": "list-difficulties"},
    "package": {"osu": "package-osu"},
    "import": {
        "art": "import-art",
        "font": "import-font",
        "list": "list-assets",
        "remove": "remove-asset",
    },
}

VISIBLE = {
    "guide",
    "init",
    "rhythm",
    "refresh-rhythm",
    "doctor",
    "inspect",
    "preview",
    "lyrics",
    "demo",
    "project",
    "track",
    "cue",
    "lyric",
    "repeat",
    "scene",
    "timeline",
    "build",
    "plan",
    "estimate",
    "validate",
    "package",
    "check",
    "jobs",
    "library",
    "import",
    "capabilities",
}

VERSION = f"beatwright {__version__}"

HELP_FOOTER = """Create a project with beatwright init my-scene.
Read offline guides with beatwright guide. For automation, start with beatwright guide agent.
Run beatwright --list for subcommands and beatwright COMMAND --help for flags."""


def command_list(parser: argparse.ArgumentParser) -> str:
    """List the public commands and their subcommands in help order."""
    commands = next(
        action for action in parser._actions if isinstance(action, argparse._SubParsersAction)
    )
    rows = []
    for name, child in commands.choices.items():
        if name not in VISIBLE:
            continue
        children = [
            key
            for action in child._actions
            if isinstance(action, argparse._SubParsersAction)
            for key in action.choices
        ]
        detail = " ".join(children) if children else child.description
        rows.append(f"{name:<16}{detail}")
    return "\n".join(rows)


def normalize_argv(argv: list[str]) -> list[str]:
    """Map the grouped command syntax onto the internal command names."""
    index = 0
    while index < len(argv):
        flag = argv[index]
        if flag == "--color":
            index += 2
        elif flag in {
            "--json",
            "--quiet",
            "--verbose",
            "--no-progress",
            "-q",
            "-v",
        } or flag.startswith("--color="):
            index += 1
        else:
            break
    if index >= len(argv):
        return argv
    return [*argv[:index], *_normalize_command(argv[index:])]


def _normalize_command(argv: list[str]) -> list[str]:
    head, rest = argv[0], argv[1:]
    if head == "build" and rest:
        # An explicit target leaves the directory free to be named osu, video or playback.
        options = rest[: rest.index("--")] if "--" in rest else rest
        target = None
        for index, option in enumerate(options):
            if option == "--target" and index + 1 < len(options):
                target = options[index + 1]
            elif option.startswith("--target="):
                target = option.removeprefix("--target=")
        if target is None and rest[0] in {"osu", "video", "playback"}:
            target = rest[0]
            rest = ["--target", target, *rest[1:]]
        if target == "osu":
            for flag, command in (("--check", "plan"), ("--measure", "estimate")):
                if flag in options:
                    rest.remove(flag)
                    return [command, *rest]
        return ["build", *rest]
    if head == "project" and rest and rest[0] == "canvas" and len(rest) >= 4:
        # The settings handler expects both canvas dimensions in one JSON object.
        directory, width, height = rest[1], rest[2], rest[3]
        if width.lstrip("-").isdigit() and height.lstrip("-").isdigit():
            changes = json.dumps({"canvas": {"width": int(width), "height": int(height)}})
            return ["set-settings", directory, changes, *rest[4:]]
    if head in GROUPS and rest and rest[0] in GROUPS[head]:
        return [GROUPS[head][rest[0]], *rest[1:]]
    return argv


def add_parser(
    target: argparse._SubParsersAction[argparse.ArgumentParser], name: str, **kwargs: object
) -> argparse.ArgumentParser:
    """Add a subcommand with the common output flags."""
    kwargs.setdefault("parents", [COMMON])
    if "help" in kwargs:
        kwargs.setdefault("description", kwargs["help"])
    return target.add_parser(name, **cast(Any, kwargs))


COMMON = argparse.ArgumentParser(add_help=False)
COMMON.add_argument(
    "--json",
    action="store_true",
    default=argparse.SUPPRESS,
    help="Print the result as JSON",
)
COMMON.add_argument(
    "-q",
    "--quiet",
    action="store_true",
    default=argparse.SUPPRESS,
    help="Hide the summary",
)
COMMON.add_argument(
    "-v",
    "--verbose",
    action="store_true",
    default=argparse.SUPPRESS,
    help="Add detail to the output",
)
COMMON.add_argument(
    "--no-progress",
    action="store_true",
    default=argparse.SUPPRESS,
    help="Suppress progress on stderr",
)


class _Parser(argparse.ArgumentParser):
    """Keep usage errors on stderr in the format requested by the caller."""

    def error(self: Self, message: str) -> Never:
        if "--json" not in sys.argv[1:] and os.environ.get("BEATWRIGHT_FORMAT") != "json":
            super().error(message)
        error = {
            "code": "invalid_input",
            "message": message,
            "hint": f"Run {self.prog} --help for usage.",
        }
        command = self.prog.split()[1] if " " in self.prog else "beatwright"
        print(
            json.dumps({"schema_version": 1, "command": command, "ok": False, "error": error}),
            file=sys.stderr,
        )
        self.exit(EXIT_USAGE)


def build_parser() -> argparse.ArgumentParser:
    """Build the command-line parser."""
    parser: argparse.ArgumentParser = _Parser(
        prog="beatwright",
        parents=[COMMON],
        description="Animate to music in Python and export video or osu! storyboards.",
        epilog=HELP_FOOTER,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--version", action="version", version=VERSION, help="Print the version and exit"
    )
    parser.add_argument(
        "--color",
        choices=("auto", "always", "never"),
        default="auto",
        help="Use color for diagnostics (auto respects NO_COLOR)",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.metavar = "command"
    guide = add_parser(sub, "guide", help="Read an offline guide")
    guide.add_argument("topic", nargs="?", help="Try agent, workflow, map-rhythm or contract")
    view = guide.add_mutually_exclusive_group()
    view.add_argument("--list", action="store_true", help="List sections of this topic")
    view.add_argument("--section", help="Show one section using a key from --list")
    init = add_parser(
        sub,
        "init",
        help="Create a project, optionally from audio or an osu! beatmap",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Pulse on each mapped attack. Times are in song milliseconds.\n"
            '  beatwright init pulses --from-osu "../song/Hard.osu" --template map-rhythm '
            "--start-ms 60000 --end-ms 68000\n"
            "  beatwright build video pulses --output pulses/build/cut "
            "--start-ms 60000 --end-ms 68000\n"
            "Run beatwright guide map-rhythm for editing and verification steps."
        ),
    )
    init.add_argument("directory", type=Path)
    init.add_argument("--name", help="Project name (defaults to the directory name)")
    init.add_argument("--audio", type=Path, help="Recording used by the project")
    init.add_argument("--bpm", type=float, help="Tempo in beats per minute (default 120)")
    init.add_argument("--signature", help="Time signature as numerator/denominator (default 4/4)")
    init.add_argument(
        "--from-osu",
        type=Path,
        dest="source_osu",
        help="Import timing and media from a .osu difficulty or .osz archive",
    )
    init.add_argument(
        "--template",
        choices=("scene", "beat-timing", "map-rhythm"),
        default="scene",
        help="Use beat-timing for the tempo or map-rhythm for note onsets in a v14 map",
    )
    rhythm = add_parser(
        sub,
        "rhythm",
        help="Read attacks from a v14 beatmap without creating a project",
    )
    rhythm.add_argument("source_osu", type=Path, help="An .osu difficulty or .osz archive")

    # Keep the chart reader and rendering stack out of help and version checks.
    for command in (init, rhythm):
        command.add_argument(
            "--ruleset",
            choices=("osu", "taiko", "catch", "mania"),
            help="Reject a map written for a different ruleset. Beatwright does not convert maps",
        )
        command.add_argument(
            "--difficulty",
            help="Path to the .osu file in the archive (default first path in sorted order)",
        )
        command.add_argument(
            "--start-ms",
            type=int,
            required=command is rhythm,
            help="Start at this song time in milliseconds",
        )
        command.add_argument(
            "--end-ms",
            type=int,
            required=command is rhythm,
            help="Stop before this song time in milliseconds",
        )
    refresh = add_parser(
        sub,
        "refresh-rhythm",
        help="Compare a saved phrase with a revised map and review changes",
    )
    refresh.add_argument(
        "directory", type=Path, help="Project or earlier review containing data/phrase.json"
    )
    refresh.add_argument("source_osu", type=Path, help="Revised .osu difficulty or .osz archive")
    refresh.add_argument(
        "--difficulty", help="Path to the revised .osu file in the archive (default original path)"
    )
    refresh.add_argument(
        "--base", type=Path, help="Original .osu for an older v1 phrase without sources/rhythm.json"
    )
    refresh.add_argument(
        "--accept", help="SHA-256 from a review with no conflicts. Requires --output"
    )
    refresh.add_argument(
        "--output", type=Path, help="New directory outside the project. Requires --accept"
    )
    scenes_config = add_parser(sub, "set-scenes", help="Set scene modules and source directories")
    timeline_config = add_parser(
        sub, "set-timeline", help="Set the Python module that builds the timeline"
    )
    timeline_config.add_argument("directory", type=Path)
    timeline_config.add_argument("module")
    timeline_config.add_argument(
        "--revision", type=revision_value, required=True, help=REVISION_HELP
    )
    scenes_config.add_argument("directory", type=Path)
    scenes_config.add_argument("entries", nargs="+")
    scenes_config.add_argument(
        "--root",
        action="append",
        dest="roots",
        help="Directory to capture with the scenes. Repeat for each root",
    )
    dependencies = scenes_config.add_mutually_exclusive_group()
    dependencies.add_argument(
        "--python-dependency",
        action="append",
        metavar="PATH",
        dest="python_dependencies",
        help="Include a Python package directory or module file. Repeat to supply the full replacement list",
    )
    dependencies.add_argument(
        "--clear-python-dependencies",
        action="store_const",
        const=(),
        dest="python_dependencies",
        help="Clear the list of Python dependencies to capture",
    )
    scenes_config.add_argument(
        "--input-bytes", type=int, help="Input limit in bytes (defaults to the saved limit)"
    )
    scenes_config.add_argument(
        "--build-seconds",
        type=float,
        help="Build time limit in seconds (defaults to the saved limit)",
    )
    scenes_config.add_argument("--revision", type=revision_value, required=True, help=REVISION_HELP)
    demo = add_parser(sub, "demo", help="Create an eight-second demo with audio")
    demo.add_argument("directory", type=Path, nargs="?", default=Path("demo"))
    add_parser(sub, "libraries", help="List detected osu! song folders")
    capabilities = add_parser(
        sub, "capabilities", help="List available commands or inspect one command"
    )
    capabilities.add_argument("path", nargs="*", help="Command path, e.g. timeline compile")
    difficulties = add_parser(
        sub, "list-difficulties", help="List difficulty paths in the order used for selection"
    )
    difficulties.add_argument("source_osu", type=Path)
    doctor_cmd = add_parser(sub, "doctor", help="Check local tools and optional project media")
    doctor_cmd.add_argument("directory", type=Path, nargs="?")
    mapsets = add_parser(sub, "mapsets", help="Search an imported song library by page")
    mapsets.add_argument("folder", type=Path)
    mapsets.add_argument("--query", default="", help="Filter the mapset list")
    mapsets.add_argument("--limit", type=int, default=50, help="Maximum mapsets to return")
    mapsets.add_argument("--offset", type=int, default=0, help="Number of mapsets to skip")
    art = add_parser(sub, "import-art", help="Import a PNG or JPEG into the project")
    art.add_argument("directory", type=Path)
    art.add_argument("asset_id")
    art.add_argument("source_path", type=Path)
    art.add_argument(
        "--also",
        action="append",
        nargs=2,
        metavar=("ID", "PATH"),
        help="Add another image to the same undoable edit. Repeat for more images",
    )
    art.add_argument(
        "--replace", action="store_true", help="Replace the image registered under this ID"
    )
    art.add_argument("--revision", type=revision_value, required=True, help=REVISION_HELP)
    font = add_parser(sub, "import-font", help="Import a TTF or OTF font into the project")
    font.add_argument("directory", type=Path)
    font.add_argument("font_id")
    font.add_argument("source_path", type=Path)
    font.add_argument(
        "--replace", action="store_true", help="Replace the font registered under this ID"
    )
    font.add_argument("--revision", type=revision_value, required=True, help=REVISION_HELP)
    list_assets = add_parser(sub, "list-assets", help="List registered artwork and fonts")
    list_assets.add_argument("directory", type=Path)
    remove_asset = add_parser(sub, "remove-asset", help="Remove an image or font by ID")
    remove_asset.add_argument("directory", type=Path)
    remove_asset.add_argument("kind", choices=("art", "font"))
    remove_asset.add_argument("asset_id")
    remove_asset.add_argument("--revision", type=revision_value, required=True, help=REVISION_HELP)
    inspect = add_parser(sub, "inspect", help="Show project settings, revision and stale builds")
    inspect.add_argument("directory", type=Path)
    track = add_parser(sub, "add-track", help="Add a lyric track")
    track.add_argument("directory", type=Path)
    track.add_argument("name")
    track.add_argument("--color", default="#77bfff", help="Track color in hexadecimal RGB")
    track.add_argument("--role", default="lead", help="Role of the lyric track")
    track.add_argument("--language", help="Language of this track")
    track.add_argument("--hidden", action="store_true", help="Start with this track hidden")
    track.add_argument("--revision", type=revision_value, required=True, help=REVISION_HELP)
    patch_track_cmd = add_parser(sub, "patch-track", help="Edit lyric track metadata")
    patch_track_cmd.add_argument("directory", type=Path)
    patch_track_cmd.add_argument("track_id")
    patch_track_cmd.add_argument(
        "changes", type=json_object, help="JSON object of track fields, or @file/-"
    )
    patch_track_cmd.add_argument(
        "--revision", type=revision_value, required=True, help=REVISION_HELP
    )
    move_track_cmd = add_parser(sub, "move-track", help="Move a lyric track up or down")
    move_track_cmd.add_argument("directory", type=Path)
    move_track_cmd.add_argument("track_id")
    move_track_cmd.add_argument("direction", choices=("up", "down"))
    move_track_cmd.add_argument(
        "--revision", type=revision_value, required=True, help=REVISION_HELP
    )
    remove_track_cmd = add_parser(sub, "remove-track", help="Remove a lyric track")
    remove_track_cmd.add_argument("directory", type=Path)
    remove_track_cmd.add_argument("track_id")
    remove_track_cmd.add_argument(
        "--with-phrases", action="store_true", help="Remove the track and its phrases"
    )
    remove_track_cmd.add_argument(
        "--revision", type=revision_value, required=True, help=REVISION_HELP
    )
    relink_audio_cmd = add_parser(sub, "relink-audio", help="Locate moved project audio")
    relink_audio_cmd.add_argument("directory", type=Path)
    relink_audio_cmd.add_argument("audio", type=Path)
    relink_audio_cmd.add_argument(
        "--revision", type=revision_value, required=True, help=REVISION_HELP
    )
    relink_background_cmd = add_parser(
        sub, "relink-background", help="Locate a moved project background"
    )
    relink_background_cmd.add_argument("directory", type=Path)
    relink_background_cmd.add_argument("background", type=Path)
    relink_background_cmd.add_argument(
        "--revision", type=revision_value, required=True, help=REVISION_HELP
    )
    settings_cmd = add_parser(
        sub,
        "set-settings",
        help="Edit project name, canvas or default snap grid",
        usage="beatwright project name DIR NAME --revision REV\n"
        "       beatwright project snap DIR DIVISOR --revision REV\n"
        "       beatwright project canvas DIR WIDTH HEIGHT --revision REV\n"
        "       beatwright set-settings DIR JSON --revision REV",
    )
    settings_cmd.add_argument("directory", type=Path)
    settings_cmd.add_argument(
        "changes",
        type=json_object,
        help="JSON object with name, canvas and/or snap_divisor, or @file/-",
    )
    settings_cmd.add_argument("--revision", type=revision_value, required=True, help=REVISION_HELP)
    for operation, explanation in (
        ("alignment-status", "Check the local lyric timing models"),
        ("alignment-setup", "Install the optional CPU worker and lyric timing models"),
    ):
        models = add_parser(sub, operation, help=explanation)
        models.add_argument("language", choices=("en", "ja", "pt-BR"), help="Sung language")
        if operation == "alignment-setup":
            models.add_argument(
                "--from-dir", type=Path, help="Read pinned model files from a local directory"
            )
            models.add_argument(
                "--offline",
                action="store_true",
                help="Use cached Python packages and local model files only",
            )
        else:
            models.add_argument(
                "--verify",
                action="store_true",
                help="Check model contents against their SHA-256 digests",
            )
    align_cmd = add_parser(
        sub, "align-lyrics", help="Time a lyric sheet against the recording and project grid"
    )
    align_cmd.add_argument("directory", type=Path)
    align_cmd.add_argument(
        "source", type=Path, help="UTF-8 lyric sheet with one sung phrase per line"
    )
    align_cmd.add_argument(
        "--language", required=True, choices=("en", "ja", "pt-BR"), help="Sung language"
    )
    align_cmd.add_argument("--revision", type=revision_value, required=True, help=REVISION_HELP)
    align_cmd.add_argument(
        "--grid",
        type=int,
        choices=(1, 2, 3, 4, 6, 8, 12, 16),
        help="Subdivisions per beat (defaults to project grid)",
    )
    align_cmd.add_argument(
        "--install",
        action="store_true",
        help="Allow first-use downloads of runtime and model files",
    )
    align_cmd.add_argument(
        "--output", type=Path, help="Save a new timing JSON file and leave the project unchanged"
    )
    align_cmd.add_argument(
        "--recover",
        action="store_true",
        help="Try restoring omitted repeated phrases in English or Portuguese",
    )
    lyrics = add_parser(sub, "import-lyrics", help="Import one lyric phrase per line")
    lyrics.add_argument("directory", type=Path)
    lyrics.add_argument("track_id")
    lyrics.add_argument("source", type=Path)
    lyrics.add_argument(
        "--anchor-ms",
        type=int,
        default=0,
        help="Start the lyrics at this song time in milliseconds",
    )
    lyrics.add_argument("--revision", type=revision_value, required=True, help=REVISION_HELP)
    timing = add_parser(
        sub, "import-timing", help="Import explicit lyric cue times from UTF-8 JSON"
    )
    timing.add_argument("directory", type=Path)
    timing.add_argument("track_id")
    timing.add_argument("source", type=Path)
    timing.add_argument("--revision", type=revision_value, required=True, help=REVISION_HELP)
    reimport = add_parser(
        sub, "reimport-lyrics", help="Compare a revised lyric file with the imported phrases"
    )
    reimport.add_argument("directory", type=Path)
    reimport.add_argument("track_id")
    reimport.add_argument("source", type=Path)
    reimport.add_argument("--source-name", required=True, help="Name of the lyric source to update")
    reimport.add_argument("--revision", type=revision_value, required=True, help=REVISION_HELP)
    resolve = add_parser(
        sub, "resolve-reimport", help="Keep current cues or apply one changed lyric line"
    )
    resolve.add_argument("directory", type=Path)
    resolve.add_argument("phrase_id")
    resolve.add_argument("decision", choices=("keep", "apply"))
    resolve.add_argument("--revision", type=revision_value, required=True, help=REVISION_HELP)
    link = add_parser(sub, "link-repeat", help="Link a later phrase to an earlier pattern")
    link.add_argument("directory", type=Path)
    link.add_argument("source_phrase_id")
    link.add_argument("target_phrase_id")
    link.add_argument("--revision", type=revision_value, required=True, help=REVISION_HELP)
    unlink = add_parser(sub, "unlink-repeat", help="Keep cues and remove a repeat link")
    unlink.add_argument("directory", type=Path)
    unlink.add_argument("target_phrase_id")
    unlink.add_argument("--revision", type=revision_value, required=True, help=REVISION_HELP)
    propagate = add_parser(sub, "propagate-repeat", help="Apply the source pattern to a repeat")
    propagate.add_argument("directory", type=Path)
    propagate.add_argument("target_phrase_id")
    propagate.add_argument("--revision", type=revision_value, required=True, help=REVISION_HELP)
    revert_repeat = add_parser(sub, "revert-repeat-word", help="Revert one word override")
    revert_repeat.add_argument("directory", type=Path)
    revert_repeat.add_argument("target_phrase_id")
    revert_repeat.add_argument("word_id")
    revert_repeat.add_argument("--revision", type=revision_value, required=True, help=REVISION_HELP)
    patch = add_parser(sub, "patch-word", help="Edit a canonical display cue")
    patch.add_argument("directory", type=Path)
    patch.add_argument("word_id")
    patch.add_argument(
        "changes", type=json_object, help="JSON object with changed fields, or @file/-"
    )
    patch.add_argument("--revision", type=revision_value, required=True, help=REVISION_HELP)
    cue = add_parser(sub, "cue", help="Add, remove, split, merge or move display cues")
    cue_sub = cue.add_subparsers(dest="cue_command", required=True)
    cue_add = add_parser(cue_sub, "add", help="Add a display cue")
    cue_add.add_argument("directory", type=Path)
    cue_add.add_argument("phrase_id")
    cue_add.add_argument("text")
    cue_add.add_argument("onset_ms", type=int)
    cue_add.add_argument("release_ms", type=int)
    cue_add.add_argument("--after-id", help="Insert the cue after this cue ID")
    cue_remove = add_parser(cue_sub, "remove", help="Remove a display cue")
    cue_remove.add_argument("directory", type=Path)
    cue_remove.add_argument("word_id")
    cue_split = add_parser(cue_sub, "split", help="Split a display cue")
    cue_split.add_argument("directory", type=Path)
    cue_split.add_argument("word_id")
    cue_split.add_argument("split_ms", type=int)
    cue_split.add_argument("first_text")
    cue_split.add_argument("second_text")
    cue_merge = add_parser(cue_sub, "merge", help="Merge two display cues")
    cue_merge.add_argument("directory", type=Path)
    cue_merge.add_argument("first_id")
    cue_merge.add_argument("second_id")
    cue_merge.add_argument("--text", help="Text for the merged cue")
    cue_move = add_parser(cue_sub, "move", help="Shift display cues in time")
    cue_move.add_argument("directory", type=Path)
    cue_move.add_argument("delta_ms", type=int)
    cue_move.add_argument("word_ids", nargs="+")
    for command in (cue_add, cue_remove, cue_split, cue_merge, cue_move):
        command.add_argument("--revision", type=revision_value, required=True, help=REVISION_HELP)
    for command_name in ("undo", "redo"):
        command = add_parser(sub, command_name, help=f"{command_name.title()} a saved project edit")
        command.add_argument("directory", type=Path)
        command.add_argument("--revision", type=revision_value, required=True, help=REVISION_HELP)
    tempo_cmd = add_parser(sub, "set-tempo", help="Replace the native tempo map from JSON")
    tempo_cmd.add_argument("directory", type=Path)
    tempo_cmd.add_argument(
        "source", type=json_array, help="JSON array of tempo changes, or @file/-"
    )
    tempo_cmd.add_argument("--revision", type=revision_value, required=True, help=REVISION_HELP)
    tempo_cmd.add_argument(
        "--rationale", default="", help="Explain the change. Required for an imported tempo map"
    )
    validate = add_parser(sub, "validate", help="List timing and reference issues")
    validate.add_argument("directory", type=Path)
    scene = add_parser(sub, "scene", help="List or inspect compiled scenes")
    scene_sub = scene.add_subparsers(dest="scene_command", required=True)
    scene_list_parser = add_parser(scene_sub, "list", help="List compiled scenes")
    scene_list_parser.add_argument("directory", type=Path)
    scene_inspect_parser = add_parser(scene_sub, "inspect", help="Sample one compiled scene")
    scene_inspect_parser.add_argument("directory", type=Path)
    scene_inspect_parser.add_argument("scene_id")
    scene_inspect_parser.add_argument(
        "--time-ms", type=int, help="Sample at this song time in milliseconds"
    )
    scene_inspect_parser.add_argument("--element-id", help="Inspect this element")
    still = add_parser(sub, "render-still", help="Evaluate a deterministic SVG still")
    still.add_argument("directory", type=Path)
    still.add_argument("time_ms", type=int)
    still.add_argument("output", type=Path)
    still.add_argument("--timeline", type=Path, help="Render a compiled native timeline")
    still.add_argument("--timeline-sha256", help="Expected timeline manifest SHA-256")
    timeline_frame = add_parser(
        sub,
        "timeline-frame",
        help="Read compiled frame metadata. For a storyboard PNG use beatwright check render",
    )
    timeline_frame.add_argument(
        "directory", type=Path, help="Compiled directory, e.g. timeline-demo/timeline"
    )
    timeline_frame.add_argument("time_ms", type=int)
    timeline_frame.add_argument("--index", type=int, help="Use frame N at the rate given by --fps")
    timeline_frame.add_argument("--fps", type=int, help="Frames per second for --index")
    timeline_compile = add_parser(
        sub, "compile-timeline", help="Compile the project timeline into pages"
    )
    timeline_compile.add_argument("directory", type=Path)
    timeline_compile.add_argument(
        "--revision", type=revision_value, required=True, help=REVISION_HELP
    )
    timeline_verify = add_parser(
        sub, "verify-timeline", help="Verify every compiled timeline page and its artwork"
    )
    timeline_verify.add_argument("directory", type=Path, help="Project containing captured artwork")
    timeline_verify.add_argument(
        "timeline", type=Path, help="Compiled timeline directory, e.g. timeline-demo/timeline"
    )
    timeline_verify.add_argument(
        "--timeline-sha256", required=True, help="Use timeline_sha256 from the compile result"
    )
    video_jobs = add_parser(sub, "video-jobs", help="List saved video export jobs")
    video_jobs.add_argument("directory", type=Path)
    video_job = add_parser(sub, "video-job", help="Inspect a saved video export job")
    video_job.add_argument("directory", type=Path)
    video_job.add_argument("job_id")
    cancel_video = add_parser(sub, "cancel-video", help="Cancel a saved video export job")
    cancel_video.add_argument("directory", type=Path)
    cancel_video.add_argument("job_id")
    build = add_parser(
        sub,
        "build",
        help="Export a storyboard, video or playback track",
        usage=(
            "%(prog)s {osu,video,playback} PROJECT --output OUTPUT [options]\n"
            "       %(prog)s PROJECT --target {osu,video,playback} --output OUTPUT [options]\n"
            "       %(prog)s osu PROJECT (--check | --measure) [options]\n"
            "       %(prog)s PROJECT --target osu (--check | --measure) [options]"
        ),
        epilog="The forms 'build video PROJECT' and 'build PROJECT --target video' are equivalent. "
        "The same applies to osu and playback.",
    )
    build.add_argument("directory", type=Path)
    build.add_argument(
        "--target", choices=("osu", "video", "playback"), required=True, help="Output format"
    )
    build.add_argument(
        "--output", type=Path, required=True, help="Directory for the exported files"
    )
    build.add_argument(
        "--name",
        default=None,
        help="Storyboard name without .osb (defaults to the imported metadata when available)",
    )
    packaging = build.add_mutually_exclusive_group()
    packaging.add_argument(
        "--package-to", type=Path, metavar="FILE.osz", help="Write an archive at this fresh path"
    )
    packaging.add_argument(
        "--package",
        action="store_true",
        help="Package the osu! build with its source mapset as an .osz",
    )
    build.add_argument(
        "--replace-source-storyboard",
        action="store_true",
        help="Omit an existing .osb from the packaged archive",
    )
    build.add_argument("--budget-bytes", type=int, help="Limit the projected osu! mapset size")
    build.add_argument("--width", type=int, help="Video pixel width")
    build.add_argument("--height", type=int, help="Video pixel height")
    build.add_argument("--fps", type=int, help="Video or playback frames per second")
    build.add_argument(
        "--page-seconds", type=int, help="Playback-track page duration in seconds (default 2)"
    )
    build.add_argument(
        "--crf", type=int, help="H.264 quality setting (lower values give higher quality)"
    )
    build.add_argument(
        "--start-ms", type=int, help="Start the video at this song time in milliseconds"
    )
    build.add_argument("--end-ms", type=int, help="Stop before this song time in milliseconds")
    build.add_argument(
        "--draft",
        action="store_true",
        help="Render at half resolution with the ultrafast preset",
    )
    build.add_argument("--timeline", type=Path, help="Export a compiled timeline")
    build.add_argument("--timeline-sha256", help="Expected timeline manifest SHA-256")
    build.add_argument(
        "--allow-stale-timeline",
        action="store_true",
        help="Export the previous timeline even if the project has changed",
    )
    build.add_argument(
        "--direct-only",
        action="store_true",
        help="Reject groups and layers that need static raster images",
    )
    build.add_argument(
        "--check",
        action="store_true",
        help="Check osu! support without exporting files. Omit --output",
    )
    build.add_argument(
        "--measure",
        action="store_true",
        help="Measure osu! export size in a temporary directory. Omit --output",
    )
    plan = add_parser(sub, "plan", help="Check whether the project can export to osu!")
    plan.add_argument("directory", type=Path)
    plan.add_argument("--target", choices=("osu",), required=True, help="Output format")
    plan.add_argument(
        "--direct-only",
        action="store_true",
        help="Reject groups and layers that need static raster images",
    )
    plan.add_argument(
        "--allow-stale-timeline",
        action="store_true",
        help="Plan the previous timeline even if the project has changed",
    )
    playback = add_parser(
        sub, "check-playback", help="Verify a playback track against the current compiled timeline"
    )
    playback.add_argument("directory", type=Path)
    playback.add_argument(
        "track", type=Path, nargs="?", help="Track directory (default PROJECT/playback)"
    )
    playback.add_argument(
        "--at-ms", type=int, help="Read the nearest stored frame at this song time"
    )
    archive = add_parser(
        sub,
        "check-archive",
        help="Compare each archived file with the export and its source mapset",
    )
    archive.add_argument("directory", type=Path)
    archive.add_argument("delivery", type=Path)
    archive.add_argument("archive", type=Path)
    archive.add_argument(
        "--replace-source-storyboard",
        action="store_true",
        help="Expect the original .osb to be omitted",
    )
    package = add_parser(
        sub, "package-osu", help="Archive an imported mapset with a built storyboard"
    )
    package.add_argument("directory", type=Path)
    package.add_argument("delivery", type=Path)
    package.add_argument("output", type=Path)
    package.add_argument(
        "--replace-source-storyboard",
        action="store_true",
        help="Omit the original .osb from the archive",
    )
    estimate = add_parser(sub, "estimate", help="Measure storyboard size or estimate video size")
    estimate.add_argument("directory", type=Path)
    estimate.add_argument("--target", choices=("osu", "video"), required=True, help="Output format")
    estimate.add_argument("--name", default=None, help="Storyboard name without .osb")
    estimate.add_argument(
        "--budget-bytes", type=int, help="Compare the size with this budget in bytes"
    )
    estimate.add_argument(
        "--direct-only",
        action="store_true",
        help="Reject groups and layers that need static raster images",
    )
    estimate.add_argument(
        "--allow-stale-timeline",
        action="store_true",
        help="Estimate the size of the previous timeline even if the project has changed",
    )
    save_profile = add_parser(sub, "set-output-profile", help="Save export settings for one target")
    save_profile.add_argument("directory", type=Path)
    save_profile.add_argument("target", choices=("osu", "video"))
    save_profile.add_argument(
        "profile", type=json_object, help="Target profile as JSON object, or @file/-"
    )
    save_profile.add_argument("--revision", type=revision_value, required=True, help=REVISION_HELP)
    trial = add_parser(
        sub, "delivery-experiment", help="Review a change against a pinned set and visual cues"
    )
    trial.add_argument(
        "stage", type=Path, help="Staged media and .osu files without the sprite export"
    )
    trial.add_argument("baseline", type=Path, help="Reference sprite package")
    trial.add_argument("candidate", type=Path, help="Proposed sprite package")
    trial.add_argument("brief", type=Path, help="Version 1 JSON brief with limits and cue times")
    trial.add_argument(
        "output", type=Path, help="New directory for the comparison report and frames"
    )
    trial.add_argument("--measurements", type=Path, help="JSON list of manual client measurements")
    trial.add_argument(
        "--project-save",
        action="store_true",
        help="Estimate how saving each linear export in osu!stable changes its size",
    )
    search = add_parser(
        sub, "optimize-delivery", help="Try smaller linear sprite exports from one pinned baseline"
    )
    search.add_argument("stage", type=Path, help="Staged media and .osu files")
    search.add_argument("baseline", type=Path, help="Approved linear sprite package")
    search.add_argument(
        "brief", type=Path, help="Version 1 delivery brief with limits and cue times"
    )
    search.add_argument("output", type=Path, help="New directory for the packages and comparison")
    search.add_argument(
        "--merge-motion",
        type=float,
        action="append",
        default=[],
        metavar="UNITS",
        help="Try merging position commands within this error in osu! units",
    )
    search.add_argument(
        "--round-motion",
        type=float,
        action="append",
        default=[],
        metavar="UNITS",
        help="Try rounding shared positions within this error in osu! units",
    )
    search.add_argument(
        "--labels", type=Path, help="Sprite labels matching the baseline storyboard"
    )
    search.add_argument(
        "--only-feature",
        action="append",
        default=[],
        metavar="NAME",
        help="Limit changes to these feature labels",
    )
    search.add_argument(
        "--protect-feature",
        action="append",
        default=[],
        metavar="NAME",
        help="Keep these feature labels unchanged",
    )
    search.add_argument(
        "--protect-ms",
        type=int,
        nargs=2,
        action="append",
        default=[],
        metavar=("START", "END"),
        help="Keep commands touching this interval unchanged",
    )
    search.add_argument(
        "--measurements", type=Path, help="Client measurements for the reference and trials"
    )
    search.add_argument(
        "--project-save", action="store_true", help="Estimate each stable editor rewrite"
    )
    search.add_argument(
        "--max-seconds",
        type=int,
        default=600,
        help="Stop starting new trials after this many seconds",
    )
    search.add_argument(
        "--max-output-mib",
        type=int,
        default=2048,
        help="Limit the saved packages and reviews in MiB",
    )
    measure = add_parser(
        sub, "measure-set", help="Measure the mapset before and after ZIP compression"
    )
    measure.add_argument("mapset", type=Path, help="Staged mapset with at least one .osu file")
    measure.add_argument(
        "--delivery", type=Path, help="Include a separate directory with one .osb and sb/*.png"
    )
    measure.add_argument("--raw-limit", type=int, help="Maximum unpacked size in bytes")
    measure.add_argument("--archive-limit", type=int, help="Maximum .osz size in bytes")
    measure.add_argument(
        "--archive", type=Path, help="Keep the measured archive at a new .osz path"
    )
    measure.add_argument(
        "--project-save",
        action="store_true",
        help="Also estimate an unsaved linear Sprite export after the observed osu!stable rewrite",
    )
    profile_delivery = add_parser(
        sub, "profile-delivery", help="Measure sprite and command peaks in an osu! storyboard"
    )
    profile_delivery.add_argument("storyboard", type=Path, help="Path to an .osb file")
    save = add_parser(
        sub,
        "compare-save",
        help="Compare flat, linear Sprite tracks before and after an editor save",
    )
    save.add_argument("before", type=Path, help="Original .osb file")
    save.add_argument("after", type=Path, help="Saved .osb file")
    delivery_still = add_parser(
        sub, "render-delivery", help="Render one frame of an exported storyboard as a PNG"
    )
    delivery_still.add_argument("folder", type=Path)
    delivery_still.add_argument("time_ms", type=int)
    delivery_still.add_argument("output", type=Path)
    delivery_still.add_argument(
        "--linear", action="store_true", help="Preview a flat linear Sprite export over black"
    )
    delivery_still.add_argument(
        "--width", type=int, help="Preview width in pixels. Requires --linear (default 1280)"
    )
    compare_delivery = add_parser(
        sub, "compare-delivery", help="Compare a storyboard frame with the original scene"
    )
    compare_delivery.add_argument("directory", type=Path)
    compare_delivery.add_argument("folder", type=Path)
    compare_delivery.add_argument("time_ms", type=int)
    audit_delivery = add_parser(
        sub, "audit-delivery", help="Compare the storyboard with the scene at several times"
    )
    audit_delivery.add_argument("directory", type=Path)
    audit_delivery.add_argument("folder", type=Path)
    audit_delivery.add_argument(
        "--max-frames", type=int, default=24, help="Maximum number of frames to compare"
    )
    compare_timeline = add_parser(
        sub,
        "compare-timeline-delivery",
        help="Compare the compiled timeline with its exported osu! sprites",
    )
    compare_timeline.add_argument("directory", type=Path)
    compare_timeline.add_argument("folder", type=Path)
    compare_timeline.add_argument(
        "--max-frames", type=int, help="Automatic checkpoint limit (2 to 128, default 24)"
    )
    compare_timeline.add_argument(
        "--at-ms",
        type=int,
        action="append",
        help="Check only this millisecond (repeat up to 128 times, sorted and deduplicated)",
    )
    compare_timeline.add_argument(
        "--checkpoints",
        type=Path,
        help="Check 1 to 65536 song times in milliseconds from a JSON array",
    )
    compare_timeline.add_argument(
        "--attacks", type=Path, help="Check every attack time in a captured v1 phrase"
    )
    compare_timeline.add_argument(
        "--frames-out",
        type=Path,
        help="Write each frame as JSON Lines to a new file with --checkpoints or --attacks",
    )
    lyrics = add_parser(sub, "lyrics", help="Edit lyric text and timing in the browser")
    lyrics.add_argument("directory", type=Path)
    lyrics.add_argument("--host", default="127.0.0.1", help="Loopback address for the local server")
    lyrics.add_argument("--port", type=_port, default=8766, help="Loopback port (default 8766)")
    preview = add_parser(sub, "preview", help="Preview Python scenes with audio and live reload")
    preview.add_argument("directory", type=Path)
    preview.add_argument(
        "--trust",
        action="store_true",
        help="Run the project's Python with your account's permissions",
    )
    preview.add_argument(
        "--host", default="127.0.0.1", help="Loopback address for the local server"
    )
    preview.add_argument("--port", type=_port, default=8765, help="Loopback port (default 8765)")
    preview.add_argument("--timeline", type=Path, help="Preview a compiled native timeline")
    preview.add_argument("--timeline-sha256", help="Expected timeline manifest SHA-256")

    def add_group(name: str, help_text: str, children: dict[str, str]) -> None:
        group = add_parser(sub, name, help=help_text)
        child_sub = group.add_subparsers(dest=f"{name}_command", required=True)
        for child, text in children.items():
            action = add_parser(child_sub, child, help=text)
            if name == "project" and child in {"name", "snap"}:
                action.add_argument("directory", type=Path)
                if child == "name":
                    action.add_argument(
                        "changes",
                        metavar="NAME",
                        type=_name_change,
                        help="New project name. Quote names with spaces.",
                    )
                else:
                    action.add_argument(
                        "changes",
                        metavar="DIVISOR",
                        type=_snap_change,
                        help="Divisions per beat, for example 4",
                    )
                action.add_argument(
                    "--revision", type=revision_value, required=True, help=REVISION_HELP
                )
                action.set_defaults(command="set-settings")

    add_group(
        "project",
        "Edit project records",
        {
            "name": "Set the display name",
            "canvas": "Set the canvas size",
            "snap": "Set the default snap grid",
            "profile": "Save target output settings",
            "scenes": "Declare scene modules and roots",
            "timeline": "Declare the timeline module",
            "tempo": "Replace the tempo map",
        },
    )
    add_group(
        "track",
        "Edit lyric tracks",
        {
            "add": "Add a track",
            "patch": "Edit track metadata",
            "move": "Move a track",
            "remove": "Remove a track",
            "relink-audio": "Relink project audio",
            "relink-background": "Relink project background",
        },
    )
    add_group(
        "lyric",
        "Import lyrics and review changes",
        {
            "setup": "Install the local timing models for one language",
            "status": "Check model availability and download size",
            "align": "Automatically time a lyric sheet on the beat grid",
            "import": "Import one lyric phrase per line",
            "timing": "Import cue times",
            "reimport": "Diff changed text",
            "resolve": "Resolve a changed line",
        },
    )
    add_group(
        "repeat",
        "Link repeated lyric patterns",
        {
            "link": "Link a later phrase",
            "unlink": "Remove a link",
            "propagate": "Apply the source pattern",
            "revert": "Revert one override",
        },
    )
    add_group(
        "timeline",
        "Compile and inspect the native timeline",
        {
            "compile": "Compile timeline pages",
            "verify": "Verify a project and its timeline directory with --timeline-sha256",
            "frame": "Read frame metadata. For a PNG use check render",
        },
    )
    add_group(
        "check",
        "Verify playback and osu! delivery",
        {
            "playback": "Verify the playback track or sample a stored frame",
            "archive": "Verify the delivered files in an .osz",
            "optimize": "Test smaller sprite exports and review each change",
            "experiment": "Compare two sprite packages against a delivery brief",
            "budget": "Measure unpacked and compressed mapset sizes",
            "profile": "Measure sprite and command peaks without loading artwork",
            "save": "Compare Sprite tracks across an editor save",
            "render": "Render one frame as PNG",
            "compare": "Compare native and built pixels",
            "audit": "Audit scene checkpoints",
            "compare-timeline": "Compare an authored timeline with its package",
        },
    )
    add_group(
        "jobs",
        "Inspect video export jobs",
        {"list": "List jobs", "show": "Show one job", "cancel": "Cancel a job"},
    )
    add_group(
        "library",
        "Find song folders, mapsets and difficulties",
        {
            "difficulties": "List exact difficulty names",
            "folders": "List song folders",
            "mapsets": "Search mapsets",
        },
    )
    add_group("package", "Archive a build", {"osu": "Package an osu! mapset"})
    add_group(
        "import",
        "Manage project artwork and fonts",
        {
            "art": "Copy PNG or JPEG art",
            "font": "Copy a TTF or OTF font",
            "list": "List registered media",
            "remove": "Drop one registered ID",
        },
    )
    sub._choices_actions[:] = [
        action for action in sub._choices_actions if getattr(action, "dest", None) in VISIBLE
    ]
    return parser


def main() -> None:
    """Parse the command line and dispatch project, preview, and delivery commands."""
    argv = sys.argv[1:]
    if argv == ["--version"]:
        print(VERSION)
        return
    if argv == ["--list"]:
        print(command_list(build_parser()))
        return
    parser = build_parser()
    args = parser.parse_args(normalize_argv(argv))
    command_name = str(args.command)
    json_output = bool(
        getattr(args, "json", False) or os.environ.get("BEATWRIGHT_FORMAT") == "json"
    )
    quiet = bool(getattr(args, "quiet", False))
    verbose = bool(getattr(args, "verbose", False))
    color = bool(
        args.color == "always"
        or (args.color == "auto" and not os.environ.get("NO_COLOR") and sys.stderr.isatty())
    )
    if getattr(args, "directory", None) is not None:
        args.directory = args.directory.expanduser()
    for option in ("audio", "source_osu"):
        value = getattr(args, option, None)
        if value is not None:
            setattr(args, option, value.expanduser())
    result: object
    try:
        if getattr(args, "revision", None) == "current":
            from beatwright.project import load_project

            project, _ = load_project(args.directory)
            args.revision = project["revision"]
        from beatwright import build as builds
        from beatwright.capabilities import catalog, doctor, read_guide
        from beatwright.imports.beatmap import discover_song_folders, init_from_osu, list_mapsets
        from beatwright.net import loopback_host
        from beatwright.project import (
            add_track,
            add_word,
            directory_issues,
            import_lyrics,
            import_timing,
            init_project,
            link_repeat,
            load_project,
            merge_words,
            move_track,
            move_words,
            patch_track,
            patch_word,
            project_issues,
            propagate_repeat,
            put_output_profile,
            put_project_settings,
            put_tempo_map,
            redo,
            reimport_lyrics_text,
            relink_audio,
            relink_background,
            remove_track,
            remove_word,
            resolve_reimport,
            revert_repeat_word,
            snapshot,
            split_word,
            undo,
            unlink_repeat,
        )
        from beatwright.project.assets import import_font, import_image, import_images
        from beatwright.project.canvas import canvas_size
        from beatwright.project.clock import TempoChange, rational
        from beatwright.render.frames import render_still, scene_inspect, scene_list
        from beatwright.targets.osu.compare import audit_osu_frames, compare_osu_frame
        from beatwright.targets.osu.export import ExportProfile, estimate_osu
        from beatwright.targets.osu.readback import render_osb_frame
        from beatwright.targets.osu.timeline_compare import compare_timeline_delivery
        from beatwright.targets.video.export import VideoProfile
        from beatwright.targets.video.jobs import VideoJobs

        if args.command == "guide":
            result = read_guide(args.topic, args.section, list_only=args.list)
        elif args.command == "list-difficulties":
            from beatwright.imports.beatmap import list_difficulties

            result = list_difficulties(args.source_osu)
        elif args.command == "rhythm":
            from beatwright.imports.beatmap import rhythm_report

            result = rhythm_report(
                args.source_osu, args.start_ms, args.end_ms, args.difficulty, ruleset=args.ruleset
            )
        elif args.command == "refresh-rhythm":
            from beatwright.imports.refresh import refresh_rhythm

            result = refresh_rhythm(
                args.directory,
                args.source_osu,
                difficulty=args.difficulty,
                base_path=args.base,
                output=args.output,
                accept=args.accept,
            )
        elif args.command == "init":
            if args.source_osu:
                if args.audio is not None or args.bpm is not None or args.signature is not None:
                    raise ValueError("--audio, --bpm and --signature do not apply with --from-osu")
                result = init_from_osu(
                    args.directory,
                    args.source_osu,
                    args.name,
                    template=args.template,
                    difficulty=args.difficulty,
                    ruleset=args.ruleset,
                    start_ms=args.start_ms,
                    end_ms=args.end_ms,
                )
            else:
                if args.difficulty is not None:
                    raise ValueError("--difficulty requires --from-osu and an .osz archive")
                if (
                    args.ruleset is not None
                    or args.template == "map-rhythm"
                    or args.start_ms is not None
                    or args.end_ms is not None
                ):
                    raise ValueError("A map phrase requires --from-osu, --start-ms and --end-ms")
                bpm = 120.0 if args.bpm is None else args.bpm
                if not (bpm > 0 and math.isfinite(bpm)):
                    raise ValueError("--bpm must be a positive finite number")
                signature = "4/4" if args.signature is None else args.signature
                parts = signature.split("/")
                if len(parts) != 2:
                    raise ValueError("--signature requires numerator/denominator")
                try:
                    numerator, denominator = (int(part) for part in parts)
                except ValueError as error:
                    raise ValueError("--signature requires two integers") from error
                if numerator < 1 or denominator < 1:
                    raise ValueError("--signature terms must be positive")
                tempo = [
                    TempoChange(
                        rational(0), rational(60000) / rational(bpm), numerator, denominator
                    )
                ]
                result = init_project(
                    args.directory,
                    args.name or args.directory.resolve().name,
                    args.audio,
                    tempo,
                    scaffold=True,
                    template=args.template,
                )
            assert isinstance(result, dict)
            result = {**result, "path": str(args.directory.resolve())}
        elif args.command == "set-scenes":
            result = builds.configure_scenes(
                args.directory,
                args.revision,
                args.entries,
                args.roots,
                input_bytes=args.input_bytes,
                timeout_seconds=args.build_seconds,
                python_dependencies=args.python_dependencies,
            )
        elif args.command == "set-timeline":
            result = builds.configure_timeline_build(args.directory, args.revision, args.module)
        elif args.command == "inspect":
            result = snapshot(
                args.directory,
                sources=builds._current_sources(args.directory),
                sources_checked=True,
            )
            result["issues"] = [
                *result["issues"],
                *directory_issues(args.directory, load_project(args.directory)[0]),
            ]
        elif args.command == "demo":
            from beatwright.demo import create_demo

            result = create_demo(args.directory)
            assert isinstance(result, dict)
            result = {**result, "path": str(args.directory.resolve())}
        elif args.command == "libraries":
            result = {"folders": [str(path) for path in discover_song_folders()]}
        elif args.command == "capabilities":
            result = catalog(parser, VISIBLE, GROUPS, path=args.path)
        elif args.command == "doctor":
            result = doctor(args.directory)
        elif args.command == "mapsets":
            result = {"mapsets": list_mapsets(args.folder, args.query, args.limit, args.offset)}
        elif args.command == "list-assets":
            from beatwright.project.assets import list_assets

            result = list_assets(args.directory)
        elif args.command == "remove-asset":
            from beatwright.project.assets import remove_asset

            result = remove_asset(args.directory, args.revision, args.kind, args.asset_id)
        elif args.command == "import-art":
            if args.also:
                sources = [(args.asset_id, args.source_path)]
                sources.extend((key, Path(path)) for key, path in args.also)
                result = import_images(args.directory, args.revision, sources, replace=args.replace)
            else:
                result = import_image(
                    args.directory,
                    args.revision,
                    args.asset_id,
                    args.source_path,
                    replace=args.replace,
                )
        elif args.command == "import-font":
            result = import_font(
                args.directory,
                args.revision,
                args.font_id,
                args.source_path,
                replace=args.replace,
            )
        elif args.command == "add-track":
            result = add_track(
                args.directory,
                args.revision,
                args.name,
                args.color,
                args.role,
                args.language,
                not args.hidden,
            )
        elif args.command == "patch-track":
            result = patch_track(args.directory, args.revision, args.track_id, args.changes)
        elif args.command == "move-track":
            result = move_track(args.directory, args.revision, args.track_id, args.direction)
        elif args.command == "remove-track":
            result = remove_track(args.directory, args.revision, args.track_id, args.with_phrases)
        elif args.command == "relink-audio":
            result = relink_audio(args.directory, args.revision, args.audio)
        elif args.command == "relink-background":
            result = relink_background(args.directory, args.revision, args.background)
        elif args.command == "set-settings":
            result = put_project_settings(args.directory, args.revision, args.changes)
        elif args.command in ("align-lyrics", "alignment-status", "alignment-setup"):
            from beatwright import alignment

            task = alignment.Task(
                None
                if quiet or json_output or getattr(args, "no_progress", False)
                else lambda message: print(message, file=sys.stderr, flush=True)
            )
            if args.command == "alignment-status":
                result = alignment.status(args.language, verify=args.verify)
            elif args.command == "alignment-setup":
                result = alignment.prepare(
                    args.language, source=args.from_dir, offline=args.offline, task=task
                )
            else:
                if args.output:
                    target = args.output.expanduser()
                    if target.exists() or target.is_symlink():
                        raise ValueError(
                            "The timing file already exists. Choose a new output path."
                        )
                    if not target.parent.is_dir():
                        raise ValueError("Choose an existing output directory for the timing file.")
                with args.source.expanduser().open("rb") as sheet:
                    raw = sheet.read(100001)
                if len(raw) > 100000:
                    raise ValueError("Lyric sheet exceeds 100,000 bytes.")
                draft = alignment.align(
                    args.directory,
                    args.revision,
                    raw.decode("utf-8-sig"),
                    args.language,
                    divisor=args.grid,
                    install=args.install,
                    recover=args.recover,
                    task=task,
                )
                if args.output:
                    with args.output.expanduser().open("xb") as handle:
                        handle.write(draft.document)
                    result = {**draft.summary(), "output": str(args.output)}
                else:
                    result = draft.apply()
        elif args.command == "import-lyrics":
            result = import_lyrics(
                args.directory, args.revision, args.track_id, args.source, args.anchor_ms
            )
        elif args.command == "import-timing":
            result = import_timing(args.directory, args.revision, args.track_id, args.source)
        elif args.command == "reimport-lyrics":
            result = reimport_lyrics_text(
                args.directory,
                args.revision,
                args.track_id,
                args.source.read_text(encoding="utf-8-sig"),
                args.source_name,
            )
        elif args.command == "resolve-reimport":
            result = resolve_reimport(args.directory, args.revision, args.phrase_id, args.decision)
        elif args.command == "link-repeat":
            result = link_repeat(
                args.directory, args.revision, args.source_phrase_id, args.target_phrase_id
            )
        elif args.command == "unlink-repeat":
            result = unlink_repeat(args.directory, args.revision, args.target_phrase_id)
        elif args.command == "propagate-repeat":
            result = propagate_repeat(args.directory, args.revision, args.target_phrase_id)
        elif args.command == "revert-repeat-word":
            result = revert_repeat_word(
                args.directory, args.revision, args.target_phrase_id, args.word_id
            )
        elif args.command == "patch-word":
            result = patch_word(args.directory, args.revision, args.word_id, args.changes)
        elif args.command == "cue":
            if args.cue_command == "add":
                result = add_word(
                    args.directory,
                    args.revision,
                    args.phrase_id,
                    args.text,
                    args.onset_ms,
                    args.release_ms,
                    args.after_id,
                )
            elif args.cue_command == "remove":
                result = remove_word(args.directory, args.revision, args.word_id)
            elif args.cue_command == "split":
                result = split_word(
                    args.directory,
                    args.revision,
                    args.word_id,
                    args.split_ms,
                    args.first_text,
                    args.second_text,
                )
            elif args.cue_command == "move":
                result = move_words(args.directory, args.revision, args.word_ids, args.delta_ms)
            else:
                result = merge_words(
                    args.directory, args.revision, args.first_id, args.second_id, args.text
                )
        elif args.command == "undo":
            result = undo(args.directory, args.revision)
        elif args.command == "redo":
            result = redo(args.directory, args.revision)
        elif args.command == "set-tempo":
            changes = [TempoChange.from_dict(item) for item in args.source]
            result = put_tempo_map(args.directory, args.revision, changes, args.rationale)
        elif args.command == "validate":
            result = {"issues": project_issues(args.directory)}
        elif args.command == "scene":
            from beatwright.compiler.registry import export_build

            with export_build(args.directory, include_timeline=False) as published:
                result = (
                    scene_list(published)
                    if args.scene_command == "list"
                    else scene_inspect(published, args.scene_id, args.time_ms, args.element_id)
                )
        elif args.command == "timeline-frame":
            from fractions import Fraction

            from beatwright import frames

            if (args.index is None) != (args.fps is None):
                raise ValueError("--index requires --fps to convert the frame number to song time")
            time_ms: Fraction | int = args.time_ms
            if args.index is not None and args.fps is not None:
                if args.index < 0:
                    raise ValueError("--index must be a nonnegative frame number")
                if args.fps < 1:
                    raise ValueError("--fps must be a positive integer")
                # Match the video exporter's frame time without rounding to whole milliseconds.
                time_ms = Fraction(args.index * 1000, args.fps)
            with frames.open_timeline(args.directory) as reader:
                result = reader.sample(time_ms)
        elif args.command == "compile-timeline":
            result = builds.compile_timeline(args.directory, args.revision)
        elif args.command == "verify-timeline":
            from beatwright.runtime.timeline import verify_timeline

            project, _ = load_project(args.directory)
            result = verify_timeline(
                args.timeline,
                args.directory,
                expected_sha256=args.timeline_sha256,
                expected_canvas=canvas_size(project),
            )
        elif args.command == "render-still":
            from beatwright.compiler.config import configured_timeline
            from beatwright.runtime.timeline import still_frame

            if args.timeline is None and args.timeline_sha256 is not None:
                raise ValueError("--timeline-sha256 requires --timeline")
            timeline = (
                (args.timeline, args.timeline_sha256)
                if args.timeline is not None
                else configured_timeline(args.directory)
            )
            if timeline is not None:
                project, _ = load_project(args.directory)
                if args.timeline is None and configured_timeline(
                    args.directory, project=project
                ) != (timeline[0].resolve(), timeline[1]):
                    raise ValueError("The timeline changed before capture. Run the command again.")
                canvas = canvas_size(project)
                from beatwright.runtime.path_timeline import PathSession, is_path_timeline

                if is_path_timeline(timeline[0]):
                    from beatwright.render.frames import write_still

                    if args.output.resolve().is_relative_to(timeline[0].resolve()):
                        raise ValueError("Still output must not overlap the compiled timeline")
                    with PathSession(
                        timeline[0], expected_sha256=timeline[1], expected_canvas=canvas
                    ) as paths:
                        result = write_still(args.output, args.time_ms, paths.svg(args.time_ms))
                else:
                    result = render_still(
                        args.directory,
                        args.time_ms,
                        args.output,
                        frames=[
                            still_frame(
                                timeline[0],
                                args.time_ms,
                                canvas=canvas,
                                expected_sha256=timeline[1],
                            )
                        ],
                        canvas=canvas,
                        flat_image_timeline=True,
                    )
            else:
                from beatwright.compiler.registry import export_build

                with export_build(args.directory) as published:
                    result = render_still(
                        published.root,
                        args.time_ms,
                        args.output,
                        frames=published.draw_frames(args.time_ms),
                        canvas=canvas_size(published.project),
                    )
        elif args.command == "build":
            if (args.check or args.measure) and args.target != "osu":
                raise ValueError("Use --check or --measure with beatwright build osu only")
            if args.check or args.measure:
                raise ValueError(
                    "Use build osu PROJECT --check or --measure without an output folder"
                )
            package_path = None
            if args.package or args.package_to is not None:
                from beatwright.targets.osu.naming import osb_stem, validate_stem
                from beatwright.targets.osu.package import preflight_package

                if args.target != "osu":
                    raise ValueError("--package and --package-to apply to osu! delivery")
                if args.package_to is None:
                    stem = validate_stem(
                        args.name
                        if args.name is not None
                        else osb_stem(load_project(args.directory)[0])
                    )
                    package_path = args.output.resolve().parent / f"{stem}.osz"
                else:
                    package_path = args.package_to.expanduser()
                preflight_package(
                    args.directory,
                    args.output,
                    package_path,
                    replace_source_storyboard=args.replace_source_storyboard,
                )
            elif args.replace_source_storyboard:
                raise ValueError("--replace-source-storyboard requires --package or --package-to")
            if args.name is not None and args.target != "osu":
                raise ValueError("--name applies to osu! delivery")
            if args.target == "osu" and any(
                value is not None
                for value in (args.width, args.height, args.fps, args.crf, args.page_seconds)
            ):
                raise ValueError(
                    "--width, --height, --fps, --crf and --page-seconds apply to video or playback delivery"
                )
            if args.target == "playback" and (
                args.direct_only
                or any(
                    value is not None
                    for value in (args.width, args.height, args.crf, args.budget_bytes)
                )
            ):
                raise ValueError(
                    "--width, --height, --crf, --budget-bytes and --direct-only do not apply to playback"
                )
            if args.target == "playback":
                result = builds.export_playback(
                    args.directory,
                    args.output,
                    fps=30 if args.fps is None else args.fps,
                    page_seconds=2 if args.page_seconds is None else args.page_seconds,
                    timeline=args.timeline,
                    timeline_sha256=args.timeline_sha256,
                    allow_stale_timeline=args.allow_stale_timeline,
                    progress=(
                        None
                        if quiet or getattr(args, "no_progress", False)
                        else lambda done, total: print(
                            f"playback page {done}/{total}", file=sys.stderr, flush=True
                        )
                    ),
                )
            elif args.target == "osu":
                result = builds.export_osu(
                    args.directory,
                    args.output,
                    name=args.name,
                    budget_bytes=args.budget_bytes,
                    direct_only=args.direct_only,
                    timeline=args.timeline,
                    timeline_sha256=args.timeline_sha256,
                    allow_stale_timeline=args.allow_stale_timeline,
                )
            else:
                if args.direct_only or args.budget_bytes is not None:
                    raise ValueError("--direct-only and --budget-bytes apply to osu! delivery")
                if args.page_seconds is not None:
                    raise ValueError("--page-seconds applies to playback delivery")
                result = builds.export_video(
                    args.directory,
                    args.output,
                    width=args.width,
                    height=args.height,
                    fps=args.fps,
                    crf=args.crf,
                    timeline=args.timeline,
                    timeline_sha256=args.timeline_sha256,
                    allow_stale_timeline=args.allow_stale_timeline,
                    start_ms=args.start_ms,
                    end_ms=args.end_ms,
                    draft=args.draft,
                    progress=(
                        None
                        if getattr(args, "quiet", False) or getattr(args, "no_progress", False)
                        else lambda update: print(
                            update.get("message", ""), file=sys.stderr, flush=True
                        )
                    ),
                )
            if package_path is not None:
                assert isinstance(result, dict)
                result = {
                    **result,
                    "package": builds.package_osu(
                        args.directory,
                        args.output,
                        package_path,
                        args.replace_source_storyboard,
                    ),
                }
        elif args.command == "video-jobs":
            result = {"jobs": VideoJobs(args.directory).list()}
        elif args.command == "video-job":
            result = VideoJobs(args.directory).inspect(args.job_id)
        elif args.command == "cancel-video":
            result = VideoJobs(args.directory).cancel(args.job_id)
        elif args.command == "check-playback":
            from beatwright.preview.playback import check_playback

            timeline = builds._timeline_options(args.directory, None, None, delivering=True)
            if timeline is None:
                raise ValueError("Playback verification requires a registered image timeline")
            track = (
                args.track.expanduser() if args.track is not None else args.directory / "playback"
            )
            result = check_playback(track, timeline, at_ms=args.at_ms)
            if timeline != builds._timeline_options(args.directory, None, None, delivering=True):
                raise ValueError("The registered timeline changed during verification")
        elif args.command == "check-archive":
            from beatwright.targets.osu.package import check_archive

            result = check_archive(
                args.directory,
                args.delivery,
                args.archive,
                replace_source_storyboard=args.replace_source_storyboard,
            )
        elif args.command == "package-osu":
            result = builds.package_osu(
                args.directory, args.delivery, args.output, args.replace_source_storyboard
            )
        elif args.command == "plan":
            from beatwright.targets.osu.planning import plan_osu

            timeline = builds._timeline_options(
                args.directory, None, None, delivering=True, allow_stale=args.allow_stale_timeline
            )
            if timeline is None:
                result = plan_osu(args.directory, allow_static_bake=not args.direct_only)
            else:
                delivery = estimate_osu(args.directory, timeline=timeline)
                result = (
                    delivery
                    if delivery.get("ready") is False
                    else {
                        "target": "osu",
                        "ready": True,
                        "outputs": [
                            {"kind": "direct_timeline", "commands": delivery["command_count"]}
                        ],
                        "timeline_manifest_sha256": delivery["timeline_manifest_sha256"],
                        "projected_complete_map_bytes": delivery["projected_complete_map_bytes"],
                    }
                )
        elif args.command == "estimate" and args.target == "video":
            from beatwright.targets.video.estimate import estimate_video

            result = estimate_video(
                args.directory,
                None,
                timeline=builds._timeline_options(
                    args.directory,
                    None,
                    None,
                    delivering=True,
                    allow_stale=args.allow_stale_timeline,
                ),
                budget_bytes=args.budget_bytes,
            )
        elif args.command == "estimate":
            result = estimate_osu(
                args.directory,
                args.name,
                builds._profile(
                    args.directory, "osu", {"budget_bytes": args.budget_bytes}, ExportProfile
                ),
                timeline=builds._timeline_options(
                    args.directory,
                    None,
                    None,
                    delivering=True,
                    allow_stale=args.allow_stale_timeline,
                ),
                allow_static_bake=not args.direct_only,
            )
        elif args.command == "set-output-profile":
            values = args.profile
            kind = ExportProfile if args.target == "osu" else VideoProfile
            normalized = vars(
                builds._profile(args.directory, args.target, values, kind, keep_none=True)
            )
            result = put_output_profile(args.directory, args.revision, args.target, normalized)
        elif args.command == "render-delivery":
            if args.output.suffix.lower() != ".png":
                raise ValueError("Choose a filename ending in .png for the storyboard frame")
            if args.linear:
                from beatwright.targets.osu.preview import SpritePreview

                preview = SpritePreview(args.folder)
                (frame,) = preview.sample((args.time_ms,)).frames
                width = args.width if args.width is not None else 1280
                image = preview.draw(frame, width=width)
                args.output.parent.mkdir(parents=True, exist_ok=True)
                with args.output.open("xb") as output:
                    image.save(output, format="PNG")
            else:
                if args.width is not None:
                    raise ValueError("--width requires --linear")
                image = render_osb_frame(args.folder, args.time_ms)
                args.output.parent.mkdir(parents=True, exist_ok=True)
                image.save(args.output, format="PNG")
            result = {"path": str(args.output.resolve()), "time_ms": args.time_ms}
        elif args.command == "compare-save":
            from beatwright.targets.osu.stream import compare_save

            result = compare_save(args.before, args.after)
        elif args.command == "delivery-experiment":
            from beatwright.targets.osu.experiment import experiment

            result = experiment(
                args.stage,
                args.baseline,
                args.candidate,
                args.brief,
                args.output,
                measurements=args.measurements,
                project_save=args.project_save,
            )
        elif args.command == "optimize-delivery":
            from beatwright.targets.osu.optimize import optimize

            result = optimize(
                args.stage,
                args.baseline,
                args.brief,
                args.output,
                merge=tuple(args.merge_motion),
                rounding=tuple(args.round_motion),
                labels=args.labels,
                only=tuple(args.only_feature),
                protect=tuple(args.protect_feature),
                intervals=tuple((a, b) for a, b in args.protect_ms),
                measurements=args.measurements,
                project_save=args.project_save,
                max_seconds=args.max_seconds,
                max_output_mib=args.max_output_mib,
            )
        elif args.command == "measure-set":
            from beatwright.targets.osu.set_budget import measure_set

            result = measure_set(
                args.mapset.expanduser(),
                delivery=args.delivery.expanduser() if args.delivery else None,
                output=args.archive.expanduser() if args.archive else None,
                raw_limit=args.raw_limit,
                archive_limit=args.archive_limit,
                project_save=args.project_save,
            )
        elif args.command == "profile-delivery":
            from beatwright.targets.osu.stream import profile_storyboard

            result = profile_storyboard(args.storyboard)
        elif args.command == "compare-delivery":
            result = compare_osu_frame(args.directory, args.folder, args.time_ms)
        elif args.command == "audit-delivery":
            result = audit_osu_frames(args.directory, args.folder, args.max_frames)
        elif args.command == "compare-timeline-delivery":
            choices = (args.at_ms, args.max_frames, args.checkpoints, args.attacks)
            if sum(flag is not None for flag in choices) > 1:
                raise ValueError("Choose one of --max-frames, --at-ms, --checkpoints or --attacks")
            if args.checkpoints is not None or args.attacks is not None:
                from beatwright.imports.capture import attack_checkpoints
                from beatwright.targets.osu.timeline_scan import (
                    read_checkpoints,
                    scan_timeline_delivery,
                )

                phrase_info = None
                if args.attacks is not None:
                    times, phrase_info = attack_checkpoints(args.attacks)
                else:
                    times = read_checkpoints(args.checkpoints)
                result = scan_timeline_delivery(
                    args.directory, args.folder, times, frames_out=args.frames_out
                )
                if phrase_info is not None:
                    result["attacks"] = phrase_info
            else:
                if args.frames_out is not None:
                    raise ValueError("--frames-out requires --checkpoints or --attacks")
                result = compare_timeline_delivery(
                    args.directory,
                    args.folder,
                    24 if args.max_frames is None else args.max_frames,
                    at_ms=args.at_ms,
                )
        elif args.command == "lyrics":
            try:
                import uvicorn

                from beatwright.lyrics.app import create_app as create_lyrics_app
            except ImportError as error:
                raise ValueError(
                    'The lyric editor requires the editor extra: pip install "beatwright[editor]"'
                ) from error

            import secrets

            from beatwright.alignment import available

            token = secrets.token_urlsafe(24)
            serve(
                create_lyrics_app(args.directory, token=token, automatic=available()),
                loopback_host(args.host),
                args.port or 0,
                "lyrics",
                json_output,
                token=token,
            )
            return
        elif args.command == "preview":
            try:
                import uvicorn  # noqa: F401  (the import is the availability check)

                from beatwright.preview.app import create_app
            except ImportError as error:
                raise ValueError(
                    'The preview requires the editor extra: pip install "beatwright[editor]"'
                ) from error

            host = loopback_host(args.host)
            timeline = builds._timeline_options(args.directory, args.timeline, args.timeline_sha256)
            if timeline is None and not args.trust:
                raise ValueError(
                    "Preview runs the project's Python code with your permissions. "
                    "Review the code before passing --trust. To preview a compiled "
                    "timeline, supply --timeline and --timeline-sha256. "
                    "The inspect, validate and lyrics commands never run "
                    "project code."
                )
            if timeline is None:
                print(
                    "Running project Python with your permissions.",
                    file=sys.stderr,
                    flush=True,
                )
            serve(
                create_app(
                    args.directory,
                    timeline=timeline[0] if timeline else None,
                    timeline_sha256=timeline[1] if timeline else None,
                    require_configured=timeline is not None and args.timeline is None,
                ),
                host=host,
                port=args.port or 0,
                command="preview",
                json_output=json_output,
            )
            return
        code = emit(command_name, result, json_output=json_output, quiet=quiet, verbose=verbose)
        if code:
            raise SystemExit(code)
    except KeyboardInterrupt:
        raise SystemExit(EXIT_INTERRUPTED) from None
    except (ValueError, OSError, KeyError, TypeError, RuntimeError, json.JSONDecodeError) as error:
        raise SystemExit(
            report_failure(
                command_name, error, json_output=json_output, verbose=verbose, color=color
            )
        ) from None
    except Exception as error:
        native = sys.modules.get("beatwright_engine.native")
        if native is None or not isinstance(error, (native.CancelledError, native.RequestError)):
            raise
        raise SystemExit(
            report_failure(
                command_name, error, json_output=json_output, verbose=verbose, color=color
            )
        ) from None


if __name__ == "__main__":
    main()
