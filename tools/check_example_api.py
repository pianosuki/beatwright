"""Check the Beatwright imports in shipped examples and init template sources."""

from __future__ import annotations

import argparse
import ast
import json
import sys
from collections.abc import Iterator
from importlib import import_module, metadata
from pathlib import Path
from types import ModuleType
from typing import Literal, NamedTuple, TypedDict

ROOT = Path(__file__).resolve().parents[1]
AUTHOR = "beatwright.author"
EFFECTS = "beatwright.author.effects"
MODULE_IMPORT = "<module>"

# Read the root author API from __all__. List supported imports from other
# modules explicitly, including the effects API.
PUBLIC = {
    "beatwright.alignment": frozenset(
        {"Cancelled", "Draft", "Task", "align", "available", "prepare", "status"}
    ),
    EFFECTS: frozenset({"evaluate", "keyframes", "sample"}),
    "beatwright.author.paths": frozenset(
        {
            "Panorama",
            "PathClip",
            "PathExposure",
            "PathFrame",
            "PathLimits",
            "PathMask",
            "PathTimeline",
            "PathTint",
            "WaterPlane",
            "WorldBatch",
            "WorldStroke",
            "capture_paths",
            "path_timeline",
        }
    ),
    "beatwright.author.rhythm": frozenset({"Attack", "Phrase"}),
    "beatwright.author.spatial": frozenset(
        {
            "ScreenEdge",
            "WireframeCapture",
            "WorldProjection",
            "project_edges",
            "sample_wireframe",
            "trail",
            "wireframe",
        }
    ),
    "beatwright.build": frozenset(
        {
            "BuildFailure",
            "CompileReceipt",
            "compile_timeline",
            "configure_scenes",
            "configure_timeline_build",
            "export_osu",
            "export_playback",
            "export_video",
            "package_osu",
        }
    ),
    "beatwright.frames": frozenset({"TimelineChangedError", "TimelineReader", "open_timeline"}),
    "beatwright.imports.beatmap": frozenset(
        {"MapsetMedia", "init_from_osu", "read_beatmap", "read_mapset_media"}
    ),
    "beatwright.imports.refresh": frozenset({"compare_captures"}),
    "beatwright.imports.capture": frozenset({"Events", "RhythmAdapter", "capture_bytes"}),
    "beatwright.imports.phrases": frozenset({"SpokeFigure", "spoke_figure"}),
    "beatwright.imports.rhythm": frozenset(
        {"HitObject", "Point", "Rhythm", "read_phrase", "read_rhythm"}
    ),
    "beatwright.project": frozenset(
        {
            "ConflictError",
            "EditReceipt",
            "StaleTimelineError",
            "add_track",
            "load_project",
            "import_timing",
            "init_project",
            "put_output_profile",
            "put_tempo_map",
            "relink_audio",
        }
    ),
    "beatwright.project.assets": frozenset({"import_font", "import_image", "import_images"}),
    "beatwright.project.clock": frozenset({"TempoChange", "rational"}),
}

EDGE_SPRITE = {
    "beatwright.targets.osu.beams": frozenset({"Beam", "BeamProjector"}),
    "beatwright.targets.osu.preview": frozenset({"SpritePreview"}),
    "beatwright.targets.osu.stream": frozenset({"SpriteStream", "sprite_stream"}),
    "beatwright.targets.osu.visits": frozenset(
        {
            "Collector",
            "Completed",
            "FittedVisit",
            "Residual",
            "SpriteFormat",
            "Tolerance",
            "VisitSummary",
        }
    ),
}

type Status = Literal["public", "edge_sprite", "unsupported"]


class Reference(NamedTuple):
    """A Beatwright dependency and its source line."""

    module: str
    name: str
    line: int


class Usage(TypedDict):
    """The support status and locations of one observed dependency."""

    status: Status
    locations: list[str]


type Inventory = dict[str, dict[str, Usage]]


def _assignments(path: Path) -> dict[str, ast.expr]:
    assignments: dict[str, ast.expr] = {}
    for node in ast.parse(path.read_bytes(), filename=str(path)).body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    assignments[target.id] = node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value:
            assignments[node.target.id] = node.value
    return assignments


def _string(node: ast.expr | None, source: str) -> str:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    raise ValueError(f"{source} requires a string literal")


def _public_names(root: Path) -> dict[str, frozenset[str]]:
    path = root / "src/beatwright/author/__init__.py"
    exports = _assignments(path).get("__all__")
    if not isinstance(exports, (ast.List, ast.Tuple)):
        raise ValueError(f"{path}: expected a literal __all__")
    names = frozenset(_string(item, f"{path}: __all__") for item in exports.elts)
    return {**PUBLIC, AUTHOR: names}


def _templates(root: Path) -> Iterator[tuple[str, str]]:
    path = root / "src/beatwright/project/templates.py"
    assignments = _assignments(path)
    sources = assignments.get("SOURCES")
    if not isinstance(sources, ast.Dict):
        raise ValueError(f"{path}: expected a literal SOURCES mapping")
    for key, value in zip(sources.keys, sources.values, strict=True):
        template = _string(key, f"{path}: SOURCES key")
        body = assignments.get(value.id) if isinstance(value, ast.Name) else value
        yield f"init/{template}", _string(body, f"{path}: SOURCES[{template!r}]")


def _is_beatwright(module: str) -> bool:
    return module.partition(".")[0] == "beatwright"


def _references(tree: ast.AST) -> Iterator[Reference]:
    nodes = list(ast.walk(tree))
    effects: dict[str, int] = {}
    for node in nodes:
        if isinstance(node, ast.Import):
            for alias in node.names:
                if _is_beatwright(alias.name):
                    yield Reference(alias.name, MODULE_IMPORT, alias.lineno)
        elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
            if not _is_beatwright(node.module):
                continue
            for alias in node.names:
                if node.module == AUTHOR and alias.name == "effects":
                    effects[alias.asname or alias.name] = alias.lineno
                else:
                    yield Reference(node.module, alias.name, alias.lineno)

    if not effects:
        return
    # Require explicit attribute reads after `from beatwright.author import effects`
    # so the checker can identify which names the example uses.
    attributes = {
        node.value: node.attr
        for node in nodes
        if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load)
    }
    used: set[str] = set()
    for node in nodes:
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id in effects:
            used.add(node.id)
            yield Reference(EFFECTS, attributes.get(node, MODULE_IMPORT), node.lineno)
    for name in effects.keys() - used:
        yield Reference(EFFECTS, MODULE_IMPORT, effects[name])


def _classify(
    module: str, name: str, public: dict[str, frozenset[str]]
) -> tuple[Status, str | None]:
    if name == "*":
        return "unsupported", f"star import from {module}; import supported names explicitly"
    if any(part.startswith("_") for part in module.split(".")):
        return "unsupported", f"private Beatwright module {module}"
    if name.startswith("_"):
        return "unsupported", f"private Beatwright name {module}.{name}"
    if module not in public and module not in EDGE_SPRITE:
        target = module if name == MODULE_IMPORT else f"{module}.{name}"
        return "unsupported", f"unsupported Beatwright module {module} (import of {target})"
    if name == MODULE_IMPORT:
        return (
            "unsupported",
            f"unchecked module import of {module}; import supported names explicitly",
        )
    if name in public.get(module, ()):
        return "public", None
    if name in EDGE_SPRITE.get(module, ()):
        return "edge_sprite", None
    return "unsupported", f"unsupported Beatwright name {module}.{name}"


def _record(
    source: str | bytes,
    path: str,
    public: dict[str, frozenset[str]],
    inventory: Inventory,
    problems: list[str],
) -> None:
    try:
        tree = ast.parse(source, filename=path)
    except SyntaxError as error:
        problems.append(f"{path}:{error.lineno or 1}: {error.msg}")
        return
    for module, name, line in sorted(_references(tree), key=lambda ref: ref.line):
        status, problem = _classify(module, name, public)
        location = f"{path}:{line}"
        entry = inventory.setdefault(module, {}).setdefault(
            name, {"status": status, "locations": []}
        )
        if location not in entry["locations"]:
            entry["locations"].append(location)
        if problem:
            problems.append(f"{location}: {problem}")


def _wheel_problems(public: dict[str, frozenset[str]], inventory: Inventory) -> Iterator[str]:
    try:
        distribution = metadata.distribution("beatwright")
    except metadata.PackageNotFoundError:
        yield "wheel: Beatwright distribution is missing in this Python environment"
        return
    installed = {
        path.resolve()
        for file in distribution.files or ()
        if file.parts[0] == "beatwright"
        and isinstance(path := distribution.locate_file(file), Path)
    }
    if not installed:
        yield "wheel: Beatwright distribution has no recorded package files; use a wheel install"
        return
    for module, names in sorted((public | EDGE_SPRITE).items()):
        try:
            loaded = import_module(module)
        except Exception as error:
            yield f"wheel: cannot import {module}: {error}"
            continue
        if not loaded.__file__ or Path(loaded.__file__).resolve() not in installed:
            yield f"wheel: {module} resolved outside the installed wheel ({loaded.__file__})"
            continue
        for name in sorted(names):
            if not name.startswith("_"):
                location = inventory.get(module, {}).get(name)
                prefix = location["locations"][0] if location else "wheel"
                try:
                    if isinstance(getattr(loaded, name), ModuleType):
                        yield f"{prefix}: installed {module}.{name} is a module; expected a symbol"
                except Exception as error:
                    yield f"{prefix}: cannot resolve installed {module}.{name}: {error}"


def main(argv: list[str] | None = None, *, root: Path = ROOT) -> int:
    """Report unsupported imports and optionally verify the installed wheel."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="write the import inventory to stdout")
    parser.add_argument(
        "--check-wheel",
        action="store_true",
        help="verify supported symbols in the active wheel install",
    )
    args = parser.parse_args(argv)
    problems: list[str] = []
    inventory: Inventory = {}
    scanned = 0
    try:
        public = _public_names(root)
        for example in sorted((root / "examples").rglob("*.py")):
            if "__pycache__" not in example.relative_to(root).parts:
                _record(
                    example.read_bytes(),
                    example.relative_to(root).as_posix(),
                    public,
                    inventory,
                    problems,
                )
                scanned += 1
        for path, source in _templates(root):
            _record(source, path, public, inventory, problems)
            scanned += 1
        if args.check_wheel:
            problems.extend(_wheel_problems(public, inventory))
    except (OSError, SyntaxError, ValueError) as error:
        problems.append(str(error))

    if args.json:
        print(json.dumps({"scanned": scanned, "imports": inventory}, sort_keys=True))
    elif not problems:
        print(f"Checked Beatwright imports in {scanned} example and init sources.")
    for problem in problems:
        print(problem, file=sys.stderr)
    return int(bool(problems))


if __name__ == "__main__":
    raise SystemExit(main())
