"""Complete captured scene-set compilation, publication and export leases."""

from __future__ import annotations

import hashlib
import json
import math
import os
import signal
import subprocess
import sys
import threading
import time
import weakref
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from fractions import Fraction
from pathlib import Path
from typing import TYPE_CHECKING, Self, cast

from beatwright.compiler.inputs import (
    PYTHON_DEPENDENCY_ROOT,
    CapturedInputs,
    MetadataToken,
    capture_inputs,
    metadata_token,
    watch_inputs,
)
from beatwright.compiler.page_cache import PageCache, read_page_index
from beatwright.compiler.snapshot import CompilationSnapshot
from beatwright.model import JsonObject
from beatwright.model.encoding import encoded
from beatwright.model.publication import (
    PngRelation,
    ProducerRelation,
    scene_identity,
)
from beatwright.model.temporal import Side
from beatwright.project import MissingMedia, _project_lock, timeline_source_sha256
from beatwright.project.scene_build import python_dependency_name
from beatwright.render.typography import font_selection_scope

if TYPE_CHECKING:
    from beatwright.model.text import PreparedText, TextRequest
    from beatwright.render.reference_text import PreparedReferenceText
    from beatwright.render.text import _GlyphCache
    from beatwright.render.text_density import TextRasterTarget
    from beatwright.runtime.engine import EngineIdentity
    from beatwright.runtime.resources import ValidatedSceneSet
    from beatwright.runtime.scene import NativeDrawSession, ValidatedDrawScene
    from beatwright.runtime.timeline import _TimelinePage

type _RasterTargetFactory = Callable[[dict[str, object]], TextRasterTarget]


def location(name: str, item: Mapping[str, object]) -> str:
    """Name a diagnostic by its source file and line when the build knows them."""
    source = item.get("scene_file") or name
    line = item.get("line")
    where = f"{source}:{line}" if line is not None else str(source)
    return f"{where}: {item.get('message')}"


class BuildFailure(ValueError):
    """Diagnostics and worker output from a failed scene build."""

    def __init__(
        self: Self, errors: Mapping[str, JsonObject], input_id: str | None = None, logs: str = ""
    ) -> None:
        self.errors, self.input_id, self.logs = errors, input_id, logs
        super().__init__("; ".join(location(name, item) for name, item in errors.items()))


@dataclass(frozen=True, slots=True)
class _VerifiedPngRelations:
    """Record PNG relations observed during compilation. Author Python runs outside a sandbox."""

    records: tuple[PngRelation, ...]


@dataclass(frozen=True, slots=True)
class _VerifiedTextRelations:
    """Record successful reproduction by the host producer.

    Foreign runtimes remain unauthenticated.
    """

    records: tuple[ProducerRelation, ...]


@dataclass(frozen=True, slots=True)
class _VerifiedPathRelations:
    """Successful host producer reproduction for a held canonical path."""

    records: tuple[ProducerRelation, ...]


def _path_relation_records(
    draws: Mapping[str, ValidatedDrawScene],
) -> tuple[ProducerRelation, ...]:
    from beatwright.render.paths import PROFILE
    from beatwright.runtime.scene import _canonical

    records = []
    for name, checked in draws.items():
        scene = checked.to_dict()
        sources = scene.get("path_sources")
        if sources is None:
            continue
        identity = scene_identity(name, checked)
        rows = {row["id"]: row for row in scene["drawables"]}
        for source in sources["records"]:
            drawable_id = source["drawable_id"]
            records.append(
                (
                    *identity,
                    drawable_id,
                    PROFILE,
                    hashlib.sha256(_canonical(source).encode("utf-8")).hexdigest(),
                    hashlib.sha256(_canonical(rows[drawable_id]).encode("utf-8")).hexdigest(),
                )
            )
    return tuple(records)


def _text_relation_records(
    draws: Mapping[str, ValidatedDrawScene],
) -> tuple[ProducerRelation, ...]:
    from beatwright.runtime.scene import _canonical

    records = []
    for name, checked in draws.items():
        if not any(getattr(row, "kind", None) in ("image", "text") for row in checked.rects):
            continue
        scene = checked.to_dict()
        if "text_sources" not in scene and "reference_sources" not in scene:
            continue
        rows = {row["id"]: row for row in scene["drawables"]}
        identity = None

        def retain(
            drawable_id: str,
            profile: str,
            source_sha256: str,
            *,
            name: str = name,
            checked: ValidatedDrawScene = checked,
            rows: Mapping[str, JsonObject] = rows,
        ) -> None:
            nonlocal identity
            if identity is None:
                identity = scene_identity(name, checked)
            row_json = _canonical(rows[drawable_id])
            records.append(
                (
                    *identity,
                    drawable_id,
                    profile,
                    source_sha256,
                    hashlib.sha256(row_json.encode("utf-8")).hexdigest(),
                )
            )

        for source in scene.get("text_sources", {}).get("records", ()):
            source_json = _canonical(source)
            retain(
                source["drawable_id"],
                "host-raqm-whole-run-v1",
                hashlib.sha256(source_json.encode("utf-8")).hexdigest(),
            )
        reference = scene.get("reference_sources", {})
        for binding in reference.get("bindings", ()):
            # The producer ID distinguishes cluster and glyph paint records from RAQM runs.
            # Validation matched the source body to this digest once for all placements.
            retain(
                binding["drawable_id"],
                "host-reference-glyph-paint-v1",
                binding["source_sha256"],
            )
    return tuple(records)


def _png_relation_records(draws: Mapping[str, ValidatedDrawScene]) -> tuple[PngRelation, ...]:
    from beatwright.runtime.scene import AffineDrawable

    records: list[PngRelation] = []
    for name, checked in draws.items():
        identity = None
        for row in checked.rects:
            if not isinstance(row, AffineDrawable) or row.asset is None:
                continue
            if identity is None:
                identity = scene_identity(name, checked)
            records.append((*identity, row.id, row.asset))
    return tuple(records)


class PublishedBuild:
    """A compiled scene set and the captured inputs it owns."""

    def __init__(
        self: Self,
        inputs: CapturedInputs,
        scenes: Mapping[str, JsonObject],
        logs: str,
        *,
        validated_set: ValidatedSceneSet | None = None,
        _png_proof: _VerifiedPngRelations | None = None,
        _text_proof: _VerifiedTextRelations | None = None,
        _path_proof: _VerifiedPathRelations | None = None,
        _timeline: Mapping[str, object] | None = None,
    ) -> None:
        from beatwright.runtime.resources import validate_scene_set

        if validated_set is None:
            validated_set = validate_scene_set(scenes)
        if tuple(scenes) != tuple(validated_set.draws) or any(
            encoded(scenes[name]) != checked.raw.encode("utf-8")
            for name, checked in validated_set.draws.items()
        ):
            raise ValueError("Validated scene set does not match published scenes")
        self._draw_resources = validated_set
        self.inputs = inputs
        self.root = inputs.root
        self.timeline = dict(_timeline) if _timeline is not None else None
        self._scenes = encoded(scenes)
        self._scene_order = tuple(scenes)
        self._draw_lock = threading.RLock()
        self.project, self.lyrics = inputs.project_data()
        self.logs = logs
        self.bytes = (
            sum(len(item.content or b"") for item in inputs.snapshot.entries)
            + inputs.external_bytes
            + len(self._scenes)
        )
        self._draw_sessions = {}
        # A direct constructor validates structure but cannot attest reproduction.
        self._verified_png_relations: tuple[PngRelation, ...] = ()
        if _png_proof is not None:
            if type(_png_proof) is not _VerifiedPngRelations:
                raise TypeError("PNG compilation proof has an invalid type")
            expected = _png_relation_records(validated_set.draws)
            if _png_proof.records != expected:
                raise ValueError("PNG compilation proof differs from validated scenes")
            self._verified_png_relations = _png_proof.records
        self._verified_text_relations: tuple[ProducerRelation, ...] = ()
        if _text_proof is not None:
            if type(_text_proof) is not _VerifiedTextRelations:
                raise TypeError("Text compilation proof has an invalid type")
            if _text_proof.records != _text_relation_records(validated_set.draws):
                raise ValueError("Text compilation proof differs from validated scenes")
            self._verified_text_relations = _text_proof.records
        self._verified_path_relations: tuple[ProducerRelation, ...] = ()
        if _path_proof is not None:
            if type(_path_proof) is not _VerifiedPathRelations:
                raise TypeError("Path compilation proof has an invalid type")
            if _path_proof.records != _path_relation_records(validated_set.draws):
                raise ValueError("Path compilation proof differs from validated scenes")
            self._verified_path_relations = _path_proof.records
        self._preview_descriptors: bytes | None = None
        from beatwright.runtime.engine import engine_identity, native_module
        from beatwright.runtime.scene import open_native

        if len({scene["canvas"]["space"] for scene in scenes.values()}) != 1:
            raise ValueError("Published scenes must use one canvas space")
        self._engine_json = encoded(engine_identity())
        self.id = hashlib.sha256(
            encoded([inputs.signature, scenes, self.engine, self._scene_order])
        ).hexdigest()
        native = native_module()
        domain = native.ResourceDomain(
            4,
            4,
            4,
            1,
            32 * 1024 * 1024,
            decoded_values=2_000_000,
            decoded_text_bytes=32 * 1024 * 1024,
        )
        try:
            for name, scene in scenes.items():
                self._draw_sessions[scene["id"]] = open_native(
                    validated_set.draws[name], domain=domain
                )
        except Exception:
            _close_draw_sessions(self._draw_sessions.values())
            raise
        weakref.finalize(self, _close_draw_sessions, tuple(self._draw_sessions.values()))

    @property
    def engine(self: Self) -> EngineIdentity:
        """Detached public view of the sealed publication-time engine identity."""
        return cast("EngineIdentity", json.loads(self._engine_json))

    @property
    def draw_resources(self: Self) -> ValidatedSceneSet:
        """Return the verified scene and asset inventory for this generation."""
        return self._draw_resources

    def scenes(self: Self) -> dict[str, JsonObject]:
        """Decode scene records in the original compilation order."""
        decoded = json.loads(self._scenes)
        return {name: decoded[name] for name in self._scene_order}

    def preview_scenes(self: Self) -> list[JsonObject]:
        """Return scene descriptors stripped of data the browser fetches separately."""
        if self._preview_descriptors is not None:
            return cast("list[JsonObject]", json.loads(self._preview_descriptors))
        result = []
        for scene in self.scenes().values():
            scene.pop("plan")
            scene.pop("manifest")
            scene.pop("reference_sources", None)
            scene["scene_url"] = f"/api/shared-engine/scene/{scene['digest']}?build={self.id}"
            result.append(scene)
        self._preview_descriptors = encoded(result)
        return cast("list[JsonObject]", json.loads(self._preview_descriptors))

    def draw_frames(
        self: Self, time_ms: Fraction | int | str | float, *, side: Side | None = None
    ) -> list[dict[str, object]]:
        """Sample all scenes at the same instant in draw order."""
        with self._draw_lock:
            return [session.sample(time_ms, side=side) for session in self._draw_sessions.values()]

    def draw_frame(
        self: Self,
        scene_id: str,
        time_ms: Fraction | int | str | float,
        *,
        side: Side | None = None,
    ) -> dict[str, object]:
        """Sample one compiled scene using its stable ID."""
        with self._draw_lock:
            if scene_id not in self._draw_sessions:
                raise ValueError(f"Unknown shared-engine scene {scene_id}")
            return self._draw_sessions[scene_id].sample(time_ms, side=side)

    def assert_current(self: Self, *, _locked: bool = False) -> None:
        """Raise if the original inputs have changed since capture."""
        if (
            capture_inputs(self.inputs.original, materialize=False, _locked=_locked).signature
            != self.inputs.signature
        ):
            raise ValueError(
                "Build inputs changed. Beatwright refused a stale export before writing delivery files"
            )

    @contextmanager
    def publication_guard(self: Self) -> Iterator[None]:
        """Hold the project lock while checking inputs and publishing output."""
        with _project_lock(self.inputs.original):
            self.assert_current(_locked=True)
            yield


def _close_draw_sessions(sessions: Iterable[NativeDrawSession]) -> None:
    for session in sessions:
        session.close()


def _preflight_draw_scenes(scenes: Mapping[str, JsonObject]) -> dict[str, dict[str, object]]:
    """Validate the scene set and return its decoded draw records."""
    from beatwright.runtime.resources import validate_scene_set

    return {name: scene.to_dict() for name, scene in validate_scene_set(scenes).draws.items()}


def _timeline_words(lyrics: Mapping[str, object]) -> dict[str, str]:
    """Collect the captured cue wording that timeline text may reference."""
    phrases = cast("list[JsonObject]", lyrics["phrases"])
    return {w["id"]: w["text"] for p in phrases for w in cast("list[JsonObject]", p["words"])}


def _verify_timeline_pages(
    root: Path,
    page_directory: Path,
    timeline: JsonObject,
    words: dict[str, str],
    target: TextRasterTarget | None,
    previous: PageCache | None,
    canvas: tuple[int, int],
    source_sha256: str,
) -> dict[str, object]:
    """Reproduce each new page through the same reader used for playback."""
    from beatwright.compiler.timeline import VerifiedPages
    from beatwright.model.scene import AffineDrawable, ImageAsset
    from beatwright.render.images import capture_image
    from beatwright.render.text import reproduce_text_sources
    from beatwright.runtime.path_timeline import KIND
    from beatwright.runtime.timeline import (
        _validate_page_metadata,
        admit_timeline_pages,
        read_timeline_payload,
    )

    if timeline.get("kind") == KIND:
        from beatwright.compiler.path_pages import verify_path_pages

        return verify_path_pages(page_directory, timeline, canvas, source_sha256)
    pages = [timeline["pages"][str(i)] for i in range(len(timeline["pages"]))]
    _validate_page_metadata(pages, compressed=True)
    if timeline["canvas"] != list(canvas):
        raise ValueError("Timeline canvas differs from project canvas")
    index, keys = read_page_index(page_directory)
    by_digest = {digest: key for key, digest in keys.items()}
    if len(by_digest) != len(keys) or set(by_digest) != {page["sha256"] for page in pages}:
        raise ValueError("Timeline page index differs from the compiled pages")
    reused = set(cast("list[str]", timeline.get("reused", [])))
    fresh: list[_TimelinePage] = []
    artwork: dict[str, tuple[ImageAsset, ...]] = {}
    captured_images: dict[str, ImageAsset] = {}
    text_cache: dict[TextRequest, PreparedText] = {}
    glyph_cache: _GlyphCache = {}

    for page in cast("list[_TimelinePage]", pages):
        digest = page["sha256"]
        if digest not in reused:
            fresh.append(page)
            continue
        if previous is None or encoded(previous.page(by_digest[digest])) != encoded(page):
            raise ValueError("Reused page differs from the registered timeline")
        # A partial rebuild can drop assets. Reconstruct the inventory from
        # the surviving pages even if the old artwork manifest is unavailable.
        wire = json.loads(read_timeline_payload(page_directory, page))
        artwork[digest] = tuple(ImageAsset(**row["asset"]) for row in wire["drawables"])

    def reproduce(page: _TimelinePage, scene: ValidatedDrawScene) -> None:
        wire = scene.to_dict()
        if "text_sources" in wire:
            reproduce_text_sources(
                root,
                wire["text_sources"],
                wire["drawables"],
                words,
                target=target,
                cache=text_cache,
                glyph_cache=glyph_cache,
            )
        images = []
        for drawable in scene.rects:
            if not isinstance(drawable, AffineDrawable) or drawable.asset is None:
                raise ValueError("Timeline pages require flat image drawables")
            descriptor = drawable.asset
            reference = descriptor.source_ref
            if reference not in captured_images:
                captured_images[reference] = capture_image(root, reference)
            if captured_images[reference] != descriptor:
                raise ValueError("Timeline artwork differs from captured source PNG")
            images.append(descriptor)
        artwork[page["sha256"]] = tuple(images)

    admit_timeline_pages(page_directory, fresh, canvas, reproduce)
    # Preserve source order when different source PNGs canonicalize to one texture.
    images = tuple(asset for page in pages for asset in artwork[page["sha256"]])
    return {
        "pages": pages,
        "verified_pages": VerifiedPages(
            encoded((canvas, pages, timeline.get("fidelity", []))), images, index
        ),
        "reused": [page["sha256"] for page in pages if page["sha256"] in reused],
        "drawables": timeline["drawables"],
        "canvas": list(canvas),
        "fidelity": timeline.get("fidelity", []),
        "module": timeline["module"],
        "module_hash": timeline["module_hash"],
        "page_directory": str(page_directory),
        "timing_ms": timeline.get("timing_ms"),
    }


def _worker_limits(config: object) -> dict[str, int]:
    """Hard caps the worker applies before it imports project code."""

    def positive(name: str, default: int) -> int:
        raw = os.environ.get(name)
        try:
            value = int(raw) if raw is not None else default
        except ValueError as error:
            raise ValueError(f"{name} must be a positive integer") from error
        if value < 1:
            raise ValueError(f"{name} must be a positive integer")
        return value

    timeout = getattr(config, "timeout_seconds", 6)
    return {
        "memory_bytes": positive("BEATWRIGHT_WORKER_MEMORY_MIB", 4096) * 1024 * 1024,
        "cpu_seconds": math.ceil(float(timeout)) + 30,
        "processes": positive("BEATWRIGHT_WORKER_PROCESSES", 4096),
    }


def _kill_worker(process: subprocess.Popen[bytes]) -> None:
    """Kill the worker and anything it started."""
    if process.poll() is not None:
        return
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except OSError:
        process.kill()


@font_selection_scope()
def _changed_inputs(before: CompilationSnapshot, after: CompilationSnapshot) -> str:
    """Name the captured inputs that differ between two captures of one project."""
    old = {
        entry["path"]: (entry["kind"], entry["sha256"]) for entry in before.manifest()["entries"]
    }
    new = {entry["path"]: (entry["kind"], entry["sha256"]) for entry in after.manifest()["entries"]}
    changed = [path for path in sorted(set(old) | set(new)) if old.get(path) != new.get(path)]
    if not changed:
        if before.canonical_json != after.canonical_json:
            changed.append("project records or external inputs")
        elif before.versions_json != after.versions_json:
            changed.append("tool versions")
    if not changed:
        return "an input the manifest does not name"
    listed = ", ".join(changed[:4])
    return f"{listed} and {len(changed) - 4} more" if len(changed) > 4 else listed


def compile_inputs(
    inputs: CapturedInputs,
    *,
    raster_target: _RasterTargetFactory | None = None,
    include_timeline: bool = True,
) -> PublishedBuild:
    """Compile a captured scene set in a worker and verify its output.

    ``include_timeline`` lets an inspection command build the scenes without
    compiling and verifying the project's authored timeline.
    """
    root = inputs.root
    storage = inputs.storage
    if storage is None:
        raise ValueError(
            "This operation requires a materialized build. This capture records input identity only"
        )
    request = Path(storage.name) / "request.json"
    result = Path(storage.name) / "result.json"
    logs = Path(storage.name) / "worker.log"
    project, lyrics = inputs.project_data()
    from beatwright.project.canvas import canvas_size
    from beatwright.render.text_density import TextRasterTarget

    target = (
        raster_target(project)
        if raster_target is not None
        else TextRasterTarget.canvas(*canvas_size(project))
    )
    manifest = inputs.snapshot.manifest()
    entries = [*manifest["entries"], *inputs.external]
    timeline_module = None
    timeline_setting = project.get("timeline_build")
    if include_timeline and isinstance(timeline_setting, dict) and timeline_setting.get("module"):
        timeline_module = timeline_setting["module"]
    previous_pages = None
    compiled = project.get("compiled_timeline")
    if timeline_module and isinstance(compiled, dict):
        from beatwright.compiler.config import configured_timeline
        from beatwright.compiler.timeline import TIMELINE_VERSION

        registration = configured_timeline(inputs.original, project=project)
        if registration is not None:
            previous_pages = PageCache.load(
                registration.directory,
                compiled,
                canvas_size(project),
                timeline_version=TIMELINE_VERSION,
            )
    request.write_bytes(
        encoded(
            {
                "directory": str(root),
                "project": project,
                "lyrics": lyrics,
                "modules": inputs.config.entries,
                "native_sha256": manifest["versions"]["native_sha256"],
                "python_dependencies": [
                    python_dependency_name(Path(path)) for path in inputs.config.python_dependencies
                ],
                "python_dependency_root": str(root / PYTHON_DEPENDENCY_ROOT),
                "timeline_module": timeline_module,
                "timeline_directory": str(Path(storage.name) / "timeline"),
                "previous_timeline": previous_pages.worker_record() if previous_pages else None,
                "raster_target": target.to_dict(),
                "manifest": {"entries": entries},
                "limits": _worker_limits(inputs.config),
            }
        )
    )
    started = time.monotonic()
    with logs.open("wb") as log:
        process = subprocess.Popen(
            [
                sys.executable,
                "-I",
                "-B",
                "-X",
                "utf8",
                "-m",
                "beatwright.compiler.worker",
                str(request),
                str(result),
            ],
            cwd=root,
            stdout=log,
            stderr=subprocess.STDOUT,
            process_group=0,
        )
        try:
            while process.poll() is None:
                if time.monotonic() - started > inputs.config.timeout_seconds:
                    raise ValueError(
                        f"The build exceeded its compile budget of {inputs.config.timeout_seconds:g} seconds. "
                        "Check the scene loops and sample count. To allow more time, set --build-seconds "
                        "with beatwright project scenes. Keep the same entries and source roots."
                    )
                if logs.stat().st_size > 1024 * 1024 or (
                    result.exists() and result.stat().st_size > 64 * 1024 * 1024
                ):
                    raise ValueError(
                        "Scene worker exceeded its log byte budget or result byte budget"
                    )
                time.sleep(0.02)
        finally:
            _kill_worker(process)
            process.wait()
    if logs.stat().st_size > 1024 * 1024:
        raise ValueError("Scene worker exceeded its log byte budget")
    with logs.open("rb") as handle:
        log_text = (
            handle.read(65536).decode("utf-8", errors="replace").replace(str(root), "<inputs>")
        )
    if process.returncode or not result.is_file():
        raise ValueError(f"Scene worker exited {process.returncode}: {log_text}")
    if result.stat().st_size > 64 * 1024 * 1024:
        raise ValueError("Scene result exceeds 64 MiB")
    response = json.loads(result.read_text(encoding="utf-8"))
    if response["errors"]:
        raise BuildFailure(response["errors"], inputs.signature, log_text)
    scenes = response["scenes"]

    from beatwright.render.images import read_image
    from beatwright.runtime.resources import validate_scene_set

    scene_set = validate_scene_set(scenes)
    checked_draws = {name: scene.to_dict() for name, scene in scene_set.draws.items()}
    encoded_bytes = 0
    for asset in scene_set.assets.values():
        encoded_bytes += len(read_image(root, asdict(asset)))
        if encoded_bytes > 32 * 1024 * 1024:
            raise ValueError("Shared-engine image set exceeds 32 MiB encoded")
    ids: set[str] = set()
    captured_images: dict[str, JsonObject] = {}
    verified_png_relations: list[PngRelation] = []
    verified_text_relations: list[ProducerRelation] = []
    verified_path_relations: list[ProducerRelation] = []
    captured_paths: dict[str, str] = {}
    captured_text: dict[TextRequest, PreparedText] = {}
    captured_glyphs: _GlyphCache = {}
    from beatwright.render.paths import admit_path_geometries, path_geometry, reproduce_path_sources
    from beatwright.render.reference_sources import ReferenceCapturePool, ReferencePreparationBudget

    replay_budget = ReferencePreparationBudget()
    admit_path_geometries(
        (
            path_geometry(record)
            for scene in checked_draws.values()
            for record in cast("JsonObject", scene.get("path_sources", {})).get("records", ())
        ),
        replay_budget,
    )
    replay_pool = ReferenceCapturePool()
    reference_cache: dict[str, PreparedReferenceText] = {}
    reference_scenes: list[tuple[PreparedReferenceText, ...]] = []
    phrases = cast("list[JsonObject]", lyrics["phrases"])
    words = {w["id"]: w["text"] for p in phrases for w in cast("list[JsonObject]", p["words"])}
    for name, scene in scenes.items():
        validated = checked_draws[name]
        if "path_sources" in validated:
            reproduce_path_sources(root, validated, captured_paths)
            verified_path_relations.extend(_path_relation_records({name: scene_set.draws[name]}))
        if "text_sources" in validated:
            from beatwright.render.text import reproduce_text_sources

            reproduce_text_sources(
                root,
                validated["text_sources"],
                validated["drawables"],
                words,
                cache=captured_text,
                target=target,
                glyph_cache=captured_glyphs,
                admit_capture=replay_budget.admit_capture,
            )
        if "reference_sources" in validated:
            from beatwright.render.reference_sources import reproduce_reference_sources

            reference_scenes.append(
                reproduce_reference_sources(
                    root,
                    validated["reference_sources"],
                    validated["drawables"],
                    words,
                    cache=reference_cache,
                    target=target,
                    admit_plan=replay_budget.admit,
                    pool=replay_pool,
                )
            )
        else:
            reference_scenes.append(())
        # Record verified text relations only after reproducing both sidecars from held inputs.
        verified_text_relations.extend(_text_relation_records({name: scene_set.draws[name]}))
        if "drawables" in validated:
            from beatwright.render.images import capture_image

            image_identity = None
            for drawable in validated["drawables"]:
                if drawable["kind"] == "image":
                    descriptor = drawable["asset"]
                    reference = descriptor["source_ref"]
                    if reference not in captured_images:
                        captured_images[reference] = asdict(capture_image(root, reference))
                    if captured_images[reference] != descriptor:
                        raise ValueError("Image descriptor differs from captured source PNG")
                    from beatwright.runtime.scene import ImageAsset

                    if image_identity is None:
                        image_identity = scene_identity(name, scene_set.draws[name])
                    verified_png_relations.append(
                        (
                            *image_identity,
                            drawable["id"],
                            ImageAsset(**descriptor),
                        )
                    )
        if (validated["canvas"]["width"], validated["canvas"]["height"]) != canvas_size(project):
            raise ValueError("Draw scene canvas must match the captured project canvas")
        if scene["id"] in ids:
            raise ValueError(f"Duplicate scene ID {scene['id']}")
        ids.add(scene["id"])
    verification_started = time.perf_counter()
    source_sha256 = (
        timeline_source_sha256(inputs.manifest(), inputs.config.roots)
        if response["timeline"]
        else ""
    )
    verified_timeline = (
        _verify_timeline_pages(
            root,
            Path(storage.name) / "timeline",
            response["timeline"],
            _timeline_words(lyrics),
            target,
            previous_pages,
            canvas_size(project),
            source_sha256,
        )
        if response["timeline"]
        else None
    )
    if verified_timeline is not None:
        timing = verified_timeline.get("timing_ms")
        if isinstance(timing, dict):
            timing["verify"] = round((time.perf_counter() - verification_started) * 1000)
        verified_timeline["source_sha256"] = source_sha256
    if reference_scenes:
        from beatwright.render.reference_text import admit_reference_text_set

        admit_reference_text_set(reference_scenes)
    inputs.verify_materialized()
    current = capture_inputs(inputs.original, materialize=False)
    if current.signature != inputs.signature:
        raise ValueError(
            "Inputs changed during compilation. No scene set was published. Retry. "
            f"Affected inputs are {_changed_inputs(inputs.snapshot, current.snapshot)}"
        )
    proof = _VerifiedPngRelations(tuple(verified_png_relations))
    return PublishedBuild(
        inputs,
        scenes,
        log_text,
        validated_set=scene_set,
        _png_proof=proof,
        _timeline=verified_timeline,
        _text_proof=_VerifiedTextRelations(tuple(verified_text_relations)),
        _path_proof=_VerifiedPathRelations(tuple(verified_path_relations)),
    )


class CodeRegistry:
    """Track source changes and retain the most recent successful build."""

    def __init__(
        self: Self, directory: Path, *, raster_target: _RasterTargetFactory | None = None
    ) -> None:
        self.directory = directory.resolve()
        self.raster_target = raster_target
        self.lock = threading.RLock()
        self.build_lock = threading.Lock()
        self.current: PublishedBuild | None = None
        self.errors: dict[str, JsonObject] = {}
        self.logs = ""
        self.attempted_id: str | None = None
        self.building = False
        self.revision = 0
        self._token: MetadataToken | None = None
        self._timeline: bool | None = None
        self._lease_retry: tuple[int, ...] | None = None
        self._roots: tuple[str, ...] = ("scenes", "data")
        self._externals: tuple[Path, ...] = ()
        self._leases: weakref.WeakValueDictionary[int, PublishedBuild] = (
            weakref.WeakValueDictionary()
        )

    def release_current(self: Self) -> None:
        """Drop the registry's lease after its watcher and requests have joined."""
        with self.build_lock, self.lock:
            self.current = None
            self.errors = {}
            self.logs = ""
            self.attempted_id = None
            self._token = None
            self._timeline = None
            self._lease_retry = None

    def refresh(
        self: Self, force: bool = False, *, include_timeline: bool = True
    ) -> list[JsonObject]:
        """Rebuild changed inputs and return any state update to publish."""
        if not self.build_lock.acquire(blocking=False):
            return []
        try:
            self._roots, self._externals = watch_inputs(
                self.directory, self._roots, self._externals
            )
            token = metadata_token(self.directory, self._roots, self._externals)
            lease_keys = tuple(sorted(self._leases.keys()))
            if (
                not force
                and self._token == token
                and self._timeline == include_timeline
                and (self._lease_retry is None or self._lease_retry == lease_keys)
            ):
                return []
            self._lease_retry = None
            with self.lock:
                self.building = True
                self.attempted_id = None
                self.revision += 1
            inputs = None
            try:
                inputs = capture_inputs(self.directory)
                self._roots = inputs.config.roots
                # A failed build retains its complete attempted dependency identity.
                self.attempted_id = inputs.signature
                candidate = (
                    compile_inputs(inputs, include_timeline=include_timeline)
                    if self.raster_target is None
                    else compile_inputs(
                        inputs,
                        raster_target=self.raster_target,
                        include_timeline=include_timeline,
                    )
                )
                with candidate.publication_guard(), self.lock:
                    held = sum(item.bytes for item in self._leases.values())
                    if held + candidate.bytes > inputs.config.leased_bytes:
                        self._lease_retry = tuple(sorted(self._leases.keys()))
                        raise ValueError(
                            "Captured builds exceed leased byte budget. Release streams or raise scene_build.leased_bytes"
                        )
                    self.current = candidate
                    self._timeline = include_timeline
                    self._leases[id(candidate)] = candidate
                    self.errors, self.logs = {}, candidate.logs
                    self.revision += 1
            except (
                ValueError,
                OSError,
                KeyError,
                TypeError,
                AttributeError,
                RecursionError,
            ) as error:
                if isinstance(error, BuildFailure):
                    detail = error.errors
                else:
                    diagnostic: JsonObject = {
                        "scene_file": "project.json",
                        "line": None,
                        "message": str(error),
                    }
                    if isinstance(error, MissingMedia):
                        diagnostic["kind"] = "missing_media"
                    detail = {"project": diagnostic}
                with self.lock:
                    self.errors = dict(detail)
                    self.logs = error.logs if isinstance(error, BuildFailure) else ""
                    self.revision += 1
            finally:
                with self.lock:
                    self.building = False
                    # Keep the failed observation so the next watch tick skips identical inputs.
                    self._timeline = include_timeline
                self._token = token
            return [{"type": "scene_state", **self.state()}]
        finally:
            self.build_lock.release()

    def state(self: Self) -> JsonObject:
        """Return the current preview state and the latest build diagnostics."""
        with self.lock:
            build = self.current
            return {
                "revision": self.revision,
                "scenes": build.preview_scenes() if build else [],
                "shared_engine": build.engine if build else None,
                "errors": json.loads(encoded(self.errors)),
                "build": {
                    "id": build.id if build else None,
                    "current": bool(build and not self.errors and not self.building),
                    "building": self.building,
                },
                "project": {
                    key: value
                    for key, value in json.loads(encoded(build.project)).items()
                    if key != "history"
                }
                if build
                else None,
            }

    def acquire(self: Self, expected: str | None = None) -> PublishedBuild:
        """Return the current build, checking the requested generation when supplied."""
        with self.lock:
            build = self.current
            if build is None:
                raise ValueError("No successful scene set is available")
            if expected is not None and expected != build.id:
                raise ValueError("Preview generation changed. Refresh the complete scene set")
        return build

    @contextmanager
    def borrow(self: Self, expected: str | None = None) -> Iterator[PublishedBuild]:
        """Keep an acquired build alive for the duration of the operation."""
        yield self.acquire(expected)


@contextmanager
def export_build(
    directory: Path,
    *,
    raster_target: _RasterTargetFactory | None = None,
    include_timeline: bool = True,
) -> Iterator[PublishedBuild]:
    """Compile the current project and hold its inputs for an export."""
    registry = CodeRegistry(directory, raster_target=raster_target)
    registry.refresh(force=True, include_timeline=include_timeline)
    if registry.errors:
        raise BuildFailure(registry.errors, registry.attempted_id, registry.logs)
    with registry.borrow() as build:
        try:
            build.assert_current()
            yield build
        finally:
            # A traceback can keep the build alive long after the export failed.
            if build.inputs.storage is not None:
                build.inputs.storage.cleanup()
