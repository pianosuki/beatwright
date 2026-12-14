"""Compile one complete declared scene set from captured inputs in a child process."""

from __future__ import annotations

import importlib
import json
import os
import sys
import tempfile
import time
import traceback
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import redirect_stdout
from fractions import Fraction
from importlib.abc import MetaPathFinder
from importlib.machinery import PathFinder
from pathlib import Path
from typing import TYPE_CHECKING, NotRequired, Self, TypedDict, cast

from beatwright.compiler.contracts import AuthoredScene
from beatwright.compiler.snapshot import SnapshotEntry, _canonical, _freeze
from beatwright.model import JsonObject
from beatwright.model.authoring import Canvas, SceneRecord, walk_path_geometries
from beatwright.model.context import Cue, DataValue
from beatwright.model.temporal import Instant, MeterEvent, TempoEvent, TempoMap, at_ms, pulses
from beatwright.model.text import PreparedText, TextRequest
from beatwright.project.assets import asset_path, font_path
from beatwright.project.canvas import canvas_size
from beatwright.project.clock import TempoChange
from beatwright.render.layout import word_row
from beatwright.render.reference_sources import ReferenceCapturePool, ReferencePreparationBudget
from beatwright.render.text_density import TextRasterTarget
from beatwright.render.typography import font_selection_scope, layout_direction

if TYPE_CHECKING:
    from importlib.machinery import ModuleSpec
    from types import ModuleType

    from beatwright.model.scene import ImageAsset
    from beatwright.render.geometry import PathGeometry
    from beatwright.render.layout import WordPlacement
    from beatwright.render.outlines import ReferenceCaptureCost
    from beatwright.render.reference_text import PreparedReferenceText, ReferenceTextRequest
    from beatwright.render.text import _GlyphCache


class _Diagnostic(TypedDict):
    scene_file: str
    entry: str
    line: int | None
    message: str
    data_dependencies: NotRequired[dict[str, str | None]]


class _CapturedDependencyFinder(MetaPathFinder):
    """Use only the leased package tree for explicitly named imports."""

    def __init__(self: Self, root: Path, names: Iterable[str]) -> None:
        self.root = root
        self.names = frozenset(names)
        if loaded := self.names.intersection(sys.modules):
            raise ValueError(
                f"The worker already loaded these Python dependencies {sorted(loaded)}"
            )

    def find_spec(
        self: Self,
        fullname: str,
        path: Sequence[str] | None = None,
        target: ModuleType | None = None,
    ) -> ModuleSpec | None:
        """Resolve a declared import without falling back to an installed copy."""
        parts = fullname.split(".")
        if parts[0] not in self.names:
            return None
        parent = self.root.joinpath(*parts[:-1])
        spec = PathFinder.find_spec(fullname, [str(parent)], target)
        if spec is None:
            raise ModuleNotFoundError(
                f"{fullname} was not found in the captured Python dependency", name=fullname
            )
        return spec


class CodeContext:
    """Scene inputs from a captured project."""

    def __init__(
        self: Self,
        project: JsonObject,
        lyrics: JsonObject,
        directory: Path,
        entries: Mapping[str, JsonObject] | None = None,
    ) -> None:
        self.directory = directory
        self.width, self.height = canvas_size(project)
        self.center = (self.width / 2, self.height / 2)
        self.project: Mapping[str, DataValue] = cast("Mapping[str, DataValue]", _freeze(project))
        self.lyrics: Mapping[str, DataValue] = cast("Mapping[str, DataValue]", _freeze(lyrics))
        self.imported_assets = cast(
            "Mapping[str, Mapping[str, DataValue]]", self.project["imported_assets"]
        )
        self.imported_fonts = cast(
            "Mapping[str, Mapping[str, DataValue]]", self.project["imported_fonts"]
        )
        self.section_ids = frozenset(row["id"] for row in project["sections"])
        self._verified_fonts: set[str] = set()
        self.layout_dependencies: dict[str, str] = {}
        self._draw_images: dict[str, ImageAsset] = {}
        self._draw_paths: dict[str, str] = {}
        self._draw_text: dict[TextRequest, PreparedText] = {}
        self._text_glyphs: _GlyphCache = {}
        self._reference_text: dict[ReferenceTextRequest, PreparedReferenceText] = {}
        self.reference_pool = ReferenceCapturePool()
        self.reference_budget = ReferencePreparationBudget()
        self._phrases = tuple(
            tuple(
                Cue(word["id"], word["text"], at_ms(word["onset_ms"]), at_ms(word["release_ms"]))
                for word in phrase["words"]
            )
            for phrase in lyrics["phrases"]
        )
        self._cues = {cue.id: cue for phrase in self._phrases for cue in phrase}
        self._words = {cue.id: cue.text for cue in self._cues.values()}
        changes = [TempoChange.from_dict(row) for row in project["tempo_map"]]
        self._clock = TempoMap(
            tempos=tuple(TempoEvent(row.start_ms, row.quarter_ms) for row in changes),
            meters=tuple(
                MeterEvent(row.start_ms, row.numerator, row.denominator) for row in changes
            ),
            extrapolate_before=True,
            extrapolate_after=True,
        )
        self._inputs = entries or {}
        self.data_dependencies: dict[str, str | None] = {}
        self.output_dir = directory / ".cache" / "author"
        self.output_dir.mkdir(parents=True, exist_ok=True)

    @property
    def phrases(self: Self) -> tuple[tuple[Cue, ...], ...]:
        """Return captured cues grouped by phrase in project order."""
        return self._phrases

    def cue(self: Self, cue_id: str) -> Cue:
        """Look up a cue by its stable ID."""
        return self._cues[self.require_cue(cue_id)]

    def offset_beats(self: Self, time: Instant, beats: int | str | Fraction) -> Instant:
        """Move by written beats through tempo and meter changes."""
        return at_ms((time + pulses(beats)).resolve(self._clock))

    @property
    def canvas(self: Self) -> Canvas:
        """Return the logical canvas of the captured project."""
        return Canvas(self.width, self.height)

    def data(self: Self, name: str) -> DataValue:
        """Read a declared UTF-8 input and record its digest as a dependency."""
        SnapshotEntry(name, "absent")
        entry = self._inputs.get(name)
        self.data_dependencies[name] = entry.get("sha256") if entry else None
        if not entry or entry["kind"] != "file":
            raise FileNotFoundError(f"Data file {name} is absent from declared inputs")
        text = (self.directory / name).read_text(encoding="utf-8")
        return _freeze(_canonical(json.loads(text))) if name.endswith(".json") else text

    def lower(
        self: Self, scene: AuthoredScene, target: TextRasterTarget | None = None
    ) -> JsonObject:
        """Resolve scene resources and compile against the target raster density."""
        result = scene.lower(
            asset_resolver=self.resolve_image_asset,
            text_resolver=self.resolve_text,
            reference_resolver=self.resolve_reference_text,
            path_resolver=self.resolve_path,
            raster_target=target or TextRasterTarget.canvas(self.width, self.height),
        ).to_dict()
        result["layout_dependencies"] = dict(sorted(self.layout_dependencies.items()))
        result["data_dependencies"] = self.data_dependencies
        return result

    def layout_words(
        self: Self,
        cue_ids: list[str],
        *,
        x: float | None = None,
        baseline: float | None = None,
        font_size: float = 48,
        max_width: float | None = None,
        gap: float = 0.35,
        align: str = "center",
        font: str | None = None,
        outline: float = 0,
        direction: str = "auto",
        language: str | None = None,
        fallback_fonts: tuple[str, ...] = (),
        emphasis: dict[str, float] | None = None,
    ) -> list[WordPlacement]:
        """Lay out resolved cue text using defaults from the project canvas."""
        words = []
        for cue_id in cue_ids:
            self.require_cue(cue_id)
            text = self._words[cue_id]
            self.layout_dependencies[cue_id] = text
            words.append((cue_id, text))
        return word_row(
            self.directory,
            words,
            x=self.center[0] if x is None else x,
            baseline=self.center[1] + 30 if baseline is None else baseline,
            font_size=font_size,
            max_width=self.width * 5 / 6 if max_width is None else max_width,
            gap=gap,
            align=align,
            font=font,
            outline=outline,
            direction=direction,
            language=language,
            fallback_fonts=fallback_fonts,
            emphasis=emphasis,
        )

    def layout_direction(self: Self, cue_ids: list[str], direction: str = "auto") -> str:
        """Choose the reading direction for the selected cues."""
        for cue_id in cue_ids:
            self.require_cue(cue_id)
            self.layout_dependencies[cue_id] = self._words[cue_id]
        return layout_direction(" ".join(self._words[cue_id] for cue_id in cue_ids), direction)

    def require_cue(self: Self, cue_id: str) -> str:
        """Check that the captured project contains the cue ID."""
        if cue_id not in self._cues:
            raise ValueError(f"Unknown cue ID {cue_id}")
        return cue_id

    def require_section(self: Self, section_id: str) -> str:
        """Check that the captured project contains the section ID."""
        if section_id not in self.section_ids:
            raise ValueError(f"Unknown section ID {section_id}")
        return section_id

    def asset(self: Self, asset_id: str) -> str:
        """Resolve an imported asset ID and verify the captured bytes."""
        imported = self.imported_assets.get(asset_id)
        if imported is None:
            raise ValueError(f"Unknown imported artwork ID {asset_id}")
        asset_path(self.directory, cast("str", imported["hash"]))
        return cast("str", imported["ref"])

    def resolve_image_asset(self: Self, reference: str) -> ImageAsset:
        """Capture and reuse a verified image descriptor by content reference."""
        from beatwright.render.images import capture_image

        if reference not in self._draw_images:
            self._draw_images[reference] = capture_image(self.directory, reference)
        return self._draw_images[reference]

    def resolve_path(self: Self, element: PathGeometry) -> str:
        """Admit and capture a path, reusing identical geometry within the build."""
        from beatwright.render.paths import admit_path_geometries, prepare_path
        from beatwright.runtime.scene import _canonical

        key = _canonical(element)
        if key not in self._draw_paths:
            admit_path_geometries((element,), self.reference_budget)
            self._draw_paths[key] = prepare_path(self.directory, element)
        return self._draw_paths[key]

    def resolve_text(self: Self, request: TextRequest) -> PreparedText:
        """Shape and cache text after resolving its literal or cue wording."""
        from beatwright.render.text import prepare_text

        if request.cue_text_id is not None:
            self.require_cue(request.cue_text_id)
            self.layout_dependencies[request.cue_text_id] = self._words[request.cue_text_id]
        if request not in self._draw_text:
            self._draw_text[request] = prepare_text(
                self.directory,
                request,
                self._words,
                glyph_cache=self._text_glyphs,
                admit_capture=self.reference_budget.admit_capture,
            )
        return self._draw_text[request]

    def admit_reference_plan(self: Self, plan: ReferenceCaptureCost) -> None:
        """Charge a text preparation plan against the build budget."""
        self.reference_budget.admit(plan)

    def resolve_reference_text(self: Self, request: ReferenceTextRequest) -> PreparedReferenceText:
        """Resolve a text outline request against the captured wording and fonts."""
        from beatwright.render.reference_text import prepare_reference_text

        cue_id = request.wording.cue_text_id
        if cue_id is not None:
            self.require_cue(cue_id)
            self.layout_dependencies[cue_id] = self._words[cue_id]
        if request not in self._reference_text:
            prepared = prepare_reference_text(
                self.directory, request, self._words, admit_plan=self.admit_reference_plan
            )
            prepared = self.reference_pool.retain(prepared)
            self._reference_text[request] = prepared
        return self._reference_text[request]

    def font(self: Self, font_id: str) -> str:
        """Resolve an imported font ID and verify its bytes on first use."""
        imported = self.imported_fonts.get(font_id)
        if imported is None:
            raise ValueError(f"Unknown imported font ID {font_id}")
        digest = cast("str", imported["hash"])
        if digest not in self._verified_fonts:
            font_path(self.directory, digest)
            self._verified_fonts.add(digest)
        return cast("str", imported["ref"])


def stage_reference_scene_set(
    directory: Path,
    scenes: Iterable[dict[str, object]],
    preparations: Iterable[PreparedReferenceText],
) -> None:
    """Admit actual placements together before publishing any prepared masks."""
    from beatwright.render.reference_sources import stage_reference_masks
    from beatwright.render.reference_text import admit_reference_text_set
    from beatwright.runtime.scene import validate_draw_scene

    if not preparations:
        return
    inventory = {prepared.source_sha256: prepared for prepared in preparations}
    placed = []
    for scene in scenes:
        validated = validate_draw_scene(scene).to_dict()
        placed.append(
            tuple(
                inventory[binding["source_sha256"]]
                for binding in validated.get("reference_sources", {}).get("bindings", ())
            )
        )
    admit_reference_text_set(placed)
    stage_reference_masks(directory, (prepared for rows in placed for prepared in rows))


def _outside_roots(error: BaseException, root: Path, declared_roots: tuple[str, ...]) -> str | None:
    """Explain a read outside the declared roots without exposing a snapshot path."""
    if not isinstance(error, (FileNotFoundError, NotADirectoryError, PermissionError)):
        return None
    filename = getattr(error, "filename", None)
    if not isinstance(filename, (str, Path)):
        return None
    missing = Path(filename)
    if missing.is_absolute():
        try:
            relative = missing.relative_to(root)
        except ValueError:
            return None
    else:
        relative = missing
    top = relative.parts[0] if relative.parts else None
    if top is None or top in declared_roots:
        return None
    return (
        f"the scene build reads only the declared roots ({', '.join(declared_roots) or 'none'}). "
        f"Declare {top!r} with project scenes --root {top}"
    )


def diagnostic(
    error: BaseException, root: Path, module: str, declared_roots: tuple[str, ...] = ()
) -> _Diagnostic:
    """Format an exception against a project-relative source location."""
    path = None
    line = None
    if isinstance(error, SyntaxError) and error.filename:
        path, line = Path(error.filename), error.lineno
    else:
        for frame in reversed(traceback.extract_tb(error.__traceback__)):
            candidate = Path(frame.filename)
            if candidate.is_relative_to(root):
                path, line = candidate, frame.lineno
                break
    name = (
        path.relative_to(root).as_posix()
        if path and path.is_relative_to(root)
        else module.replace(".", "/") + ".py"
    )
    message = f"{type(error).__name__}: {error}".replace(str(root), "<inputs>")
    guidance = _outside_roots(error, root, declared_roots)
    if guidance is not None:
        message = f"{message} ({guidance})"
    return {
        "scene_file": name,
        "entry": module,
        "line": line,
        "message": message,
    }


def _write_result(path: Path | str, value: object, *, limit: int = 64 * 1024 * 1024) -> None:
    """Stream a bounded JSON result into a sibling and publish it atomically."""
    encoder = json.JSONEncoder(ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    total = 0

    def chunks(item: object) -> Iterator[str]:
        if isinstance(item, str):
            yield '"'
            for offset in range(0, len(item), 8192):
                yield json.encoder.encode_basestring(item[offset : offset + 8192])[1:-1]
            yield '"'
        elif isinstance(item, dict):
            yield "{"
            for index, (key, child) in enumerate(item.items()):
                if index:
                    yield ","
                if not isinstance(key, str):
                    raise TypeError("Scene result keys must be strings")
                yield from chunks(key)
                yield ":"
                yield from chunks(child)
            yield "}"
        elif isinstance(item, (list, tuple)):
            yield "["
            for index, child in enumerate(item):
                if index:
                    yield ","
                yield from chunks(child)
            yield "]"
        else:
            yield from encoder.iterencode(item)

    path = Path(path)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=path.parent, prefix=".scene-result-", delete=False
        ) as out:
            temporary = Path(out.name)
            for chunk in chunks(value):
                data = chunk.encode("utf-8")
                total += len(data)
                if total > limit:
                    raise ValueError("Scene result exceeds 64 MiB")
                out.write(data)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


@font_selection_scope()
def _apply_limits(limits: object) -> None:
    """Lower this process's resource caps before project code runs."""
    import resource

    if not isinstance(limits, dict):
        return
    for name, value in (
        ("RLIMIT_AS", limits.get("memory_bytes")),
        ("RLIMIT_CPU", limits.get("cpu_seconds")),
        ("RLIMIT_NPROC", limits.get("processes")),
    ):
        if type(value) is not int or value < 1:
            continue
        which = getattr(resource, name, None)
        if which is None:
            continue
        try:
            resource.setrlimit(which, (value, value))
        except OSError, ValueError:
            continue


def main() -> None:
    """Compile the requested scene modules and write their results for the parent process."""
    request = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    _apply_limits(request.get("limits"))
    root = Path(request["directory"])
    sys.path.insert(0, str(root))
    declared_roots = tuple(request["project"].get("scene_build", {}).get("roots", ()))
    scenes, errors = {}, {}
    from beatwright.render.paths import admit_path_geometries

    reference_pool = ReferenceCapturePool()
    reference_budget = ReferencePreparationBudget()
    path_cache: dict[str, str] = {}
    authored = []
    entries = {item["path"]: item for item in request["manifest"]["entries"]}
    target = TextRasterTarget.from_dict(request["raster_target"])
    if expected := request.get("native_sha256"):
        from beatwright.compiler.inputs import native_source_identity

        if native_source_identity() != expected:
            errors["@engine"] = diagnostic(
                ValueError("Engine changed after input capture. Restart Beatwright and rebuild."),
                root,
                "engine",
                declared_roots,
            )
    if dependency_names := request.get("python_dependencies"):
        try:
            sys.meta_path.insert(
                0,
                _CapturedDependencyFinder(
                    Path(request["python_dependency_root"]), dependency_names
                ),
            )
        except ValueError as error:
            errors["@python-dependencies"] = diagnostic(
                error, root, "python-dependencies", declared_roots
            )

    with redirect_stdout(sys.stderr):
        for index, module_name in enumerate(request["modules"] if not errors else ()):
            if index >= 4:
                errors[module_name] = diagnostic(
                    ValueError("A project can declare up to four scene modules"),
                    root,
                    module_name,
                    declared_roots,
                )
                break
            context = CodeContext(request["project"], request["lyrics"], root, entries)
            context.reference_pool = reference_pool
            context.reference_budget = reference_budget
            context._draw_paths = path_cache
            try:
                source_file = module_name.replace(".", "/") + ".py"
                module = importlib.import_module(module_name)
                module_file = getattr(module, "__file__", None)
                if not module_file or Path(module_file).resolve() != root / source_file:
                    raise ImportError(
                        f"{module_name} resolves outside this project's captured source. "
                        "Choose a scene module name that does not shadow an installed module."
                    )
                build = getattr(module, "build", None)
                if not callable(build):
                    raise ValueError("Declared scene entry must define build(ctx)")
                result = build(context)
                if not isinstance(result, SceneRecord):
                    raise TypeError("build(ctx) must return beatwright.author.Scene")
                authored.append((module_name, source_file, cast("AuthoredScene", result), context))
            except Exception as error:
                detail = diagnostic(error, root, module_name, declared_roots)
                detail["data_dependencies"] = context.data_dependencies
                errors[module_name] = detail
        if not errors:
            try:
                admit_path_geometries(
                    (
                        element
                        for _, _, scene, _ in authored
                        for element in walk_path_geometries(scene.items)
                    ),
                    reference_budget,
                )
            except Exception as error:
                errors["@path-assets"] = diagnostic(error, root, "path-assets", declared_roots)
        for module_name, source_file, scene, context in authored if not errors else ():
            try:
                result = context.lower(scene, target)
                result["source_file"] = source_file
                result["source_hash"] = entries[source_file]["sha256"]
                scenes[source_file] = result
            except Exception as error:
                detail = diagnostic(error, root, module_name, declared_roots)
                detail["data_dependencies"] = context.data_dependencies
                errors[module_name] = detail
        timeline_module = request.get("timeline_module")
        timeline_summary: dict[str, object] | None = None
        if timeline_module and not errors:
            timeline_started = time.perf_counter()
            source_file = timeline_module.replace(".", "/") + ".py"
            if source_file not in entries:
                errors[timeline_module] = diagnostic(
                    ValueError("The timeline module is not part of the captured inputs"),
                    root,
                    timeline_module,
                    declared_roots,
                )
            else:
                context = CodeContext(request["project"], request["lyrics"], root, entries)
                context.reference_pool = reference_pool
                context.reference_budget = reference_budget
                context._draw_paths = path_cache
                try:
                    module = importlib.import_module(timeline_module)
                    module_file = getattr(module, "__file__", None)
                    if not module_file or Path(module_file).resolve() != root / source_file:
                        raise ImportError(
                            f"{timeline_module} resolves outside this project's captured source."
                            " Choose a module name that does not shadow an installed module."
                        )
                    build_timeline = getattr(module, "build_timeline", None)
                    if not callable(build_timeline):
                        raise ValueError("Declared timeline entry must define build_timeline(ctx)")
                    from beatwright.compiler.page_cache import PageCache
                    from beatwright.compiler.timeline import build_pages
                    from beatwright.model.authoring import Timeline as AuthoredTimeline

                    document = build_timeline(context)
                    from beatwright.compiler.path_pages import PathTimeline, build_path_pages

                    if not isinstance(document, (AuthoredTimeline, PathTimeline)):
                        raise TypeError(
                            "build_timeline(ctx) must return beatwright.author.Timeline or path_timeline(...)"
                        )
                    cache = request.get("previous_timeline")
                    previous = (
                        PageCache(Path(cache["directory"]), cache["inputs"], cache["pages"])
                        if cache is not None
                        else None
                    )
                    authored_ms = (time.perf_counter() - timeline_started) * 1000
                    pages_started = time.perf_counter()
                    summary = (
                        build_path_pages(document, Path(request["timeline_directory"]))
                        if isinstance(document, PathTimeline)
                        else build_pages(
                            context,
                            document,
                            target,
                            Path(request["timeline_directory"]),
                            previous=previous,
                        )
                    )
                    worker_pages = summary.pop("pages")
                    assert isinstance(worker_pages, list)
                    page_wires: dict[str, object] = {}
                    for index, page in enumerate(worker_pages):
                        page_wires[str(index)] = page
                    timeline_summary = {
                        **summary,
                        "pages": page_wires,
                        "module": timeline_module,
                        "module_hash": entries[source_file]["sha256"],
                        "timing_ms": {
                            # Measure import, build_timeline and asset resolution separately from page lowering.
                            "timeline_module": round(authored_ms),
                            "pages": round((time.perf_counter() - pages_started) * 1000),
                        },
                    }
                except Exception as error:
                    detail = diagnostic(error, root, timeline_module, declared_roots)
                    detail["data_dependencies"] = context.data_dependencies
                    errors[timeline_module] = detail
    if not errors:
        try:
            stage_reference_scene_set(root, tuple(scenes.values()), reference_pool.records.values())
        except Exception as error:
            errors["@reference-assets"] = diagnostic(
                error, root, "reference-assets", declared_roots
            )
    _write_result(
        sys.argv[2],
        {
            "scenes": scenes if not errors else {},
            "errors": errors,
            "timeline": timeline_summary if not errors else None,
        },
    )


if __name__ == "__main__":
    main()
