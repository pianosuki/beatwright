"""Prepare captured ordered scenes before sampling their typed raster operators."""

from __future__ import annotations

import hashlib
import json
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from fractions import Fraction
from itertools import product
from math import prod
from types import ModuleType
from typing import Self, cast

from beatwright.model import JsonObject
from beatwright.model.affine import Affine, AffineError
from beatwright.model.encoding import encoded
from beatwright.model.temporal import Side
from beatwright.render.images import image_encoded_size
from beatwright.runtime.engine import CancellationToken, RasterOwner, RasterPublication
from beatwright.runtime.path_binding import (
    PATH_PROFILE,
    PATH_REGISTRATION,
    CapturedPath,
    capture_path,
)
from beatwright.runtime.publication import PublishedBuild
from beatwright.runtime.raster_adapter import (
    MAX_NODES,
    UPSTREAM_PROFILE,
    AdapterRefusal,
    AlphaPaint,
    BackingGrid,
    Group,
    Rectangle,
    Request,
    _adapt_sampled_frames,
    _identity,
    backing_grid,
    check_profile,
    descriptor_wire,
)
from beatwright.runtime.scene import (
    VERSION_WITH_COMPOSITION,
    AffineDrawable,
    DrawSceneError,
    ImageAsset,
    NativeDrawSession,
    ValidatedDrawScene,
    _exact,
    _f64_bits,
    _rational,
    _read_rational,
    _time_fields,
    _window_visible,
)
from beatwright.runtime.text_binding import (
    CapturedCoverage,
    CapturedText,
    bind_coverage,
    capture_text,
)

type _StaticValue = float | tuple[float, ...] | Affine

_MAP_FIELDS = ("a", "b", "c", "d", "tx", "ty")
# Preflight uses the same raster limits as browser playback.
_PREVIEW_RASTER_BYTES = 8 * 1024 * 1024
_PREVIEW_RASTER_WORK = 100_000_000
_MAX_PLAN_VISITS = 8192
_MAX_MAP_CHAIN = 32
_MAX_ALTERNATIVES = 48
_MAX_PREFLIGHT_CASES = 64
_MAX_PREFLIGHT_NODES = 8192
_MAX_NATIVE_SAMPLES = 128
_MAX_SAMPLE_VISITS = 131_072
_MAX_MOTION_RECEIPT_BYTES = 128 * 1024
_MAX_ALPHA_CAPTURES = 16
_MAX_ALPHA_COVERAGE_BYTES = 256 * 1024
_MAX_ALPHA_PNG_BYTES = 2 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class SceneIdentity:
    """Hashes and canvas identity for one member of a raster proof."""

    entry: str
    scene_id: str
    version: int
    manifest_sha256: str
    plan_sha256: str
    snapshot_sha256: str
    canvas: tuple[str, int, int]


@dataclass(frozen=True, slots=True)
class _Row:
    window: tuple[Fraction, Fraction]
    sample_json: bytes
    cuts: tuple[Fraction, ...] = ()
    maps: tuple[bytes, ...] = ()

    def sample(
        self: Self, time: Fraction, side: Side | None, state: int | None = None
    ) -> JsonObject:
        value = cast(JsonObject, json.loads(self.sample_json))
        if state is None:
            search = bisect_left if side is Side.LEFT else bisect_right
            state = search(self.cuts, time)
        if state:
            value["map"] = json.loads(self.maps[state - 1])
        return value


@dataclass(frozen=True, slots=True)
class _Pass:
    first: int
    end: int
    sample_json: bytes


@dataclass(frozen=True, slots=True)
class _Membership:
    rows: tuple[_Row, ...]
    passes: tuple[_Pass, ...]
    constant_rgb_rows: frozenset[str]
    moving: bool
    plan_visits: int

    def frame(
        self: Self,
        time: Fraction,
        side: Side | None,
        *,
        whole: bool = False,
        states: Mapping[int, int] | None = None,
    ) -> JsonObject:
        active = [
            i
            for i, row in enumerate(self.rows)
            if whole or _window_visible(*row.window, time, side)
        ]
        # Prefix membership counts preserve preorder and avoid scanning all
        # active rows once for each nested pass.
        counts = [0] * (len(self.rows) + 1)
        for index in active:
            counts[index + 1] = 1
        for index in range(len(self.rows)):
            counts[index + 1] += counts[index]
        passes = []
        for group in self.passes:
            first, end = counts[group.first], counts[group.end]
            if first < end:
                passes.append(dict(json.loads(group.sample_json), first=first, end=end))
        return {
            **_time_fields(time),
            "side": None if side is None else side.value,
            "composition_profile": UPSTREAM_PROFILE,
            "drawables": [
                self.rows[i].sample(time, side, (states or {}).get(i, 0) if whole else None)
                for i in active
            ],
            "passes": passes,
        }


@dataclass(frozen=True, slots=True)
class _MovingMap:
    binding: str
    chain: tuple[tuple[JsonObject, tuple[_StaticValue, ...], int], ...] = ()

    def at_position(self: Self, position: tuple[float, float]) -> Affine:
        value: _StaticValue = position
        for item, fixed, index in self.chain:
            operands = list(fixed)
            operands[index] = value
            value = _static_value(item, operands)
        return cast("Affine", value)


@dataclass(slots=True)
class _PlanBudget:
    visits: int = 0
    alternatives: int = 0

    def visit(self: Self, count: int) -> None:
        self.visits += count
        if self.visits > _MAX_PLAN_VISITS:
            raise AdapterRefusal("raster preparation plan visit limit exceeded")

    def alternative(self: Self) -> None:
        self.alternatives += 1
        if self.alternatives > _MAX_ALTERNATIVES:
            raise AdapterRefusal("raster preparation alternative limit exceeded")


@dataclass(frozen=True, slots=True)
class _AlphaBinding:
    entry: str
    scene_id: str
    drawable_id: str
    producer_profile: str
    registration: str
    source_sha256: str
    drawable_sha256: str
    png_sha256: str
    sha256: str
    width: int
    height: int

    def source_wire(self: Self) -> dict[str, str | int]:
        return {"sha256": self.sha256, "width": self.width, "height": self.height}


@dataclass(frozen=True, slots=True)
class _TextBinding(_AlphaBinding):
    font_sha256: str


@dataclass(frozen=True, slots=True)
class PreparedRasterScene:
    """A complete structural receipt and a lease on one sealed build generation."""

    build_id: str
    engine_json: bytes
    scenes: tuple[SceneIdentity, ...]
    grid: BackingGrid
    profile: str
    identity: str
    _receipt: bytes = field(repr=False)
    _membership: tuple[_Membership, ...] = field(repr=False)
    _alpha: tuple[_AlphaBinding, ...] = field(repr=False)
    _build: object = field(repr=False, compare=False)
    _sessions: tuple[NativeDrawSession, ...] = field(repr=False, compare=False)

    @property
    def receipt_json(self: Self) -> bytes:
        """Return the canonical receipt for the admitted scene set."""
        return self._receipt


@dataclass(frozen=True, slots=True)
class SampledRasterSnapshot:
    """Verified identity and membership metadata for the compiled generation."""

    preparation: PreparedRasterScene
    descriptor: Request
    identity: str

    @property
    def build_id(self: Self) -> str:
        """Return the generation that owns the sampled operators."""
        return self.preparation.build_id

    @property
    def engine_json(self: Self) -> bytes:
        """Return the evaluator identity frozen during preparation."""
        return self.preparation.engine_json

    @property
    def scenes(self: Self) -> tuple[SceneIdentity, ...]:
        """Return the source scene identities behind the snapshot."""
        return self.preparation.scenes


def preparation_wire(preparation: PreparedRasterScene) -> JsonObject:
    """Return detached identity and membership metadata for the prepared generation."""
    if type(preparation) is not PreparedRasterScene:
        raise TypeError("raster preparation requires a PreparedRasterScene")
    return dict(json.loads(preparation.receipt_json), identity=preparation.identity)


def request_command(snapshot: SampledRasterSnapshot) -> bytes:
    """Serialize captured operators to the shared Rust boundary without resampling."""
    if type(snapshot) is not SampledRasterSnapshot:
        raise TypeError("raster binding requires a SampledRasterSnapshot")
    return _descriptor_command(snapshot.descriptor)


def _descriptor_command(descriptor: Request, handles: dict[str, str] | None = None) -> bytes:
    wire = descriptor_wire(descriptor)

    def geometry(values: Sequence[int]) -> dict[str, int]:
        x, y, width, height = values
        return {"x": x, "y": y, "width": width, "height": height, "stride": width * 4}

    width, height = descriptor.backing_size
    grid = descriptor.grid.wire()

    def layer(item: JsonObject) -> JsonObject:
        if item["kind"] == "rectangle":
            return {
                "type": "rectangle",
                "opacity": item["opacity"],
                "clip": None,
                "identity": item["source_identity"],
                "grid": grid,
                "edges": item["logical_edges_f64_bits"],
                "rgba": item["rgba"],
                "destination": geometry(item["destination"]),
            }
        if item["kind"] == "alpha":
            source = item["source_identity"]
            return {
                "type": "alpha",
                "opacity": item["opacity"],
                "clip": None,
                "alpha": source if handles is None else handles[source],
                "paint": item["paint"],
                "translation": item["translation"],
                "destination": geometry(item["destination"]),
            }
        return {
            "type": "group",
            "opacity": item["opacity"],
            "clip": geometry(item["clip"]),
            "children": [layer(child) for child in item["children"]],
        }

    return encoded(
        {
            "version": 1,
            "op": "request",
            "profile": "straight-encoded-v1",
            "geometry": geometry((0, 0, width, height)),
            "layers": [layer(item) for frame in wire["frames"] for item in frame["layers"]],
        }
    )


@dataclass(frozen=True, slots=True)
class BoundRasterRequest:
    """Keep the request handle and its observation alive until a session retains it."""

    handle: str
    snapshot: SampledRasterSnapshot
    _publication: object = field(repr=False, compare=False)


def _alpha_ids(descriptor: Request) -> tuple[str, ...]:
    def visit(layers: Iterable[Rectangle | AlphaPaint | Group]) -> Iterator[str]:
        for layer in layers:
            if isinstance(layer, AlphaPaint):
                yield layer.sha256
            elif isinstance(layer, Group):
                yield from visit(layer.children)

    return tuple(
        dict.fromkeys(visit(layer for frame in descriptor.frames for layer in frame.layers))
    )


def snapshot_coverage_sources(snapshot: SampledRasterSnapshot) -> tuple[JsonObject, ...]:
    """List the coverage records referenced by the sampled raster operators."""
    if type(snapshot) is not SampledRasterSnapshot:
        raise TypeError("raster binding requires a SampledRasterSnapshot")
    sources = {item.sha256: item for item in snapshot.preparation._alpha}
    return tuple(sources[digest].source_wire() for digest in _alpha_ids(snapshot.descriptor))


def _publish_request(
    owner: RasterOwner,
    publication: RasterPublication,
    descriptor: Request,
    captures: Mapping[str, CapturedText | CapturedPath],
    *,
    token: CancellationToken | None = None,
) -> bytes:
    handles = {}
    bound = []
    try:
        for digest in _alpha_ids(descriptor):
            coverage = bind_coverage(owner, captures[digest], 0, token=token)
            bound.append(coverage)
            handles[f"alpha8:{digest}"] = coverage.handle
        command = _descriptor_command(descriptor, handles)
        if token is None:
            return publication.command(command)
        return publication.command(command, token=token)
    finally:
        for coverage in reversed(bound):
            coverage._publication.abort()


def bind_snapshot(
    owner: RasterOwner, snapshot: SampledRasterSnapshot, *, token: CancellationToken | None = None
) -> BoundRasterRequest:
    """Publish a sampled request and its referenced coverage to a native raster owner."""
    from beatwright.runtime.engine import engine_identity, native_module

    native = native_module()
    if type(owner) is not native.RasterOwner:
        raise TypeError("raster binding requires the current native RasterOwner")
    if type(snapshot) is not SampledRasterSnapshot:
        raise TypeError("raster binding requires a SampledRasterSnapshot")
    if json.loads(snapshot.engine_json) != engine_identity():
        raise AdapterRefusal("sampled raster engine identity is stale")
    publication = owner._publication()
    try:
        captures = {
            digest: _prepared_capture(snapshot.preparation, digest, token=token)
            for digest in _alpha_ids(snapshot.descriptor)
        }
        reply = _publish_request(owner, publication, snapshot.descriptor, captures, token=token)
        decoded = json.loads(reply)
        return BoundRasterRequest(decoded["handle"], snapshot, publication)
    except BaseException as failure:
        try:
            publication.abort()
        except BaseException:
            # Preserve the triggering failure even when exception notes cannot allocate.
            try:  # noqa: SIM105
                failure.add_note(
                    "Unpublished raster request cleanup failed. Close the raster owner."
                )
            except BaseException:
                pass
        raise


def _constant_value(wire: JsonObject) -> _StaticValue:
    kind = wire["type"]

    def bits(field: str) -> float:
        return _f64_bits(wire[field], f"Raster preparation {kind}.{field}")

    if kind == "scalar":
        return bits("bits")
    if kind == "angle":
        return bits("radians")
    if kind == "vec2":
        return bits("x"), bits("y")
    if kind == "map":
        return Affine(*(bits(k) for k in _MAP_FIELDS))
    if kind == "color" and wire["space"] == "encoded_srgb":
        return tuple(bits(k) for k in "rgba")
    raise AdapterRefusal("unsupported constant in raster preparation")


def _static_value(instruction: JsonObject, operands: Sequence[_StaticValue]) -> _StaticValue:
    op = instruction["op"]
    if op == "constant_v1":
        return _constant_value(instruction["constant"])
    if op == "affine_components_v1":
        position = cast("tuple[float, float]", operands[0])
        pivot = cast("tuple[float, float]", operands[1])
        angle = cast("float", operands[2])
        shear = cast("tuple[float, float]", operands[3])
        scale = cast("tuple[float, float]", operands[4])
        if angle != 0 or shear != (0, 0) or min(scale) <= 0:
            raise AdapterRefusal("rectangle preparation requires positive axis-aligned components")
        # The admitted angle is zero, where libm and host sine/cosine agree.
        return Affine.components(
            position=position, pivot=pivot, angle_radians=angle, shear=shear, scale=scale
        )
    if op == "affine_coefficients_v1":
        return Affine(*(cast("float", operand) for operand in operands))
    if op == "affine_compose_v1":
        parent = cast("Affine", operands[0])
        child = cast("Affine", operands[1])
        return parent.compose(child)
    if op == "scalar_math_v1" and instruction["operator"] == "multiply":
        return cast("float", operands[0]) * cast("float", operands[1])
    if op == "color_multiply_v1":
        channels = cast("tuple[tuple[float, ...], tuple[float, ...]]", tuple(operands))
        return tuple(a * b for a, b in zip(*channels, strict=True))
    raise AdapterRefusal(f"raster preparation cannot prove static supported values for {op}")


def _plan_outputs(
    scene: ValidatedDrawScene, budget: _PlanBudget
) -> tuple[JsonObject, dict[str, _StaticValue | _MovingMap], frozenset[str]]:
    plan = json.loads(scene.plan)
    instructions = plan["instructions"]
    budget.visit(len(instructions))
    by_id = {item["id"]: item["slot"] for item in instructions}
    needed = set()
    pending = [by_id[name] for name in scene.output_ids]
    while pending:
        slot = pending.pop()
        if slot not in needed:
            needed.add(slot)
            operands = instructions[slot]["operands"]
            budget.visit(len(operands))
            pending.extend(operand["slot"] for operand in operands)
    values: dict[int, _StaticValue | _MovingMap] = {}
    for slot in sorted(needed):
        item = instructions[slot]
        try:
            values[slot] = _plan_value(item, tuple(values[o["slot"]] for o in item["operands"]))
        except AffineError as error:
            raise AdapterRefusal("rectangle preparation map is not finite") from error
    return (
        plan,
        {name: values[by_id[name]] for name in scene.output_ids},
        frozenset(
            name for name in scene.output_ids if instructions[by_id[name]]["op"] == "constant_v1"
        ),
    )


def _plan_value(
    item: JsonObject, operands: Sequence[_StaticValue | _MovingMap]
) -> _StaticValue | _MovingMap:
    op = item["op"]
    if op == "binding_read_v1" and item["type"]["kind"] == "vec2" and not operands:
        return _MovingMap(item["binding"])
    dynamic = [(i, operand) for i, operand in enumerate(operands) if type(operand) is _MovingMap]
    if not dynamic:
        return _static_value(item, cast("Sequence[_StaticValue]", operands))
    if len(dynamic) == 1:
        index, motion = dynamic[0]
        if (
            (op == "affine_components_v1" and index == 0 and not motion.chain)
            or (op == "affine_compose_v1" and motion.chain)
        ) and len(motion.chain) < _MAX_MAP_CHAIN:
            fixed = cast(
                "tuple[_StaticValue, ...]",
                tuple(None if i == index else value for i, value in enumerate(operands)),
            )
            return _MovingMap(motion.binding, (*motion.chain, (item, fixed, index)))
    raise AdapterRefusal(f"raster preparation cannot prove static supported values for {op}")


def _affine_rows(scene: ValidatedDrawScene) -> tuple[AffineDrawable, ...]:
    """Return the whole-scene rows, which version 4 always serialises as affine."""
    if any(not isinstance(row, AffineDrawable) for row in scene.rects):
        raise AdapterRefusal("raster preparation requires affine drawables")
    return cast("tuple[AffineDrawable, ...]", scene.rects)


def _row_asset(row: AffineDrawable) -> ImageAsset:
    """Return the capture asset that an image row's post-init already required."""
    asset = row.asset
    if asset is None:
        raise AdapterRefusal("image drawable requires a captured asset")
    return asset


def _motion_map(
    motion: _MovingMap,
    row: AffineDrawable,
    tables: Sequence[dict[str, JsonObject]],
    budget: _PlanBudget,
) -> tuple[Affine, tuple[Fraction, ...], tuple[bytes, ...]]:
    bindings, clocks, curves, domains = tables
    binding = bindings[motion.binding]
    clock_key = binding.get("clock")
    clock = clocks.get(clock_key) if isinstance(clock_key, str) else None
    curve = curves[binding["curve"]]
    if not motion.chain or clock is None or binding.get("view") is not None:
        raise AdapterRefusal("rectangle translation requires a placed Vec2 curve")
    if curve.get("tweens") or not curve["steps"]:
        raise AdapterRefusal("raster preparation cannot prove static or step-only translation")

    def rational(source: JsonObject, key: str) -> Fraction:
        return _read_rational(source[key], f"Raster translation {key}")

    origin = rational(clock, "start_ms")
    finish = rational(clock, "end_ms")
    duration = rational(clock, "duration")
    start, end = cast("tuple[Fraction, Fraction]", row.exact_window)
    if (
        domains[curve["domain"]]["unit"] != "milliseconds"
        or domains[clock["destination_domain"]]["unit"] != "milliseconds"
        or clock.get("unit") not in (None, "milliseconds")
        or clock.get("tempo") is not None
        or clock["source_domain"] != curve["domain"]
        or not origin <= start < end <= finish
        or finish - origin != duration
        or rational(clock, "source_start") != 0
        or rational(clock, "source_rate") != 1
        or rational(clock, "source_extent") != duration
        or clock["start_side"] != "right"
        or clock["end_side"] != "right"
    ):
        raise AdapterRefusal("rectangle translation requires a forward identity millisecond clock")
    budget.visit(len(curve["steps"]))
    position = _constant_value(curve["default"])
    cuts, positions = [], []
    steps = [(rational(step, "start"), step["value"]) for step in curve["steps"]]
    for local, value in sorted(steps, key=lambda step: step[0]):
        cut = origin + local
        if cut <= start:
            position = _constant_value(value)
        elif cut < end:
            budget.alternative()
            cuts.append(_exact(cut, "Raster translation cut"))
            positions.append(_constant_value(value))
    budget.visit((1 + len(cuts)) * len(motion.chain))
    try:
        return (
            motion.at_position(cast("tuple[float, float]", position)),
            tuple(cuts),
            tuple(
                encoded(asdict(motion.at_position(cast("tuple[float, float]", pos))))
                for pos in positions
            ),
        )
    except AffineError as error:
        raise AdapterRefusal("rectangle preparation map is not finite") from error


def _prepare_membership(scene: ValidatedDrawScene, budget: _PlanBudget) -> _Membership:
    before = budget.visits
    plan, outputs, constant_outputs = _plan_outputs(scene, budget)
    tables = []
    for name in ("bindings", "clocks", "curves", "domains"):
        records = plan[name]
        budget.visit(len(records))
        tables.append({item["id"]: item for item in records})
    rows = []
    moving = False
    for row in _affine_rows(scene):
        transform = outputs[row.map_ref.id]
        cuts: tuple[Fraction, ...] = ()
        maps: tuple[bytes, ...] = ()
        if isinstance(transform, _MovingMap):
            if row.kind == "image":
                raise AdapterRefusal("registered coverage requires a static map")
            moving = True
            try:
                transform, cuts, maps = _motion_map(transform, row, tables, budget)
            except DrawSceneError as error:
                raise AdapterRefusal(str(error)) from error
        if not isinstance(transform, Affine):
            raise AdapterRefusal("map roots require an affine transform")
        if row.color_ref is None:
            raise AdapterRefusal("raster preparation requires an explicit drawable color")
        wire = {
            "id": row.id,
            "kind": row.kind,
            "map": asdict(transform),
            "source_space": row.local_space,
            "destination_space": scene.canvas.id,
            "width": row.width,
            "height": row.height,
            "opacity": outputs[row.opacity_ref.id],
            "source_path": list(row.source_path),
            "color": dict(
                zip(
                    "rgba",
                    cast("tuple[float, ...]", outputs[row.color_ref.id]),
                    strict=True,
                ),
                space="encoded_srgb",
            ),
        }
        if row.kind == "image":
            wire["asset"] = asdict(_row_asset(row))
        rows.append(
            _Row(cast("tuple[Fraction, Fraction]", row.exact_window), encoded(wire), cuts, maps)
        )
    composition = scene.composition
    if composition is None:
        raise AdapterRefusal("raster preparation requires a composition")
    passes = []
    for group in composition.passes:
        wire = group.to_dict()
        del wire["opacity_ref"]
        wire["opacity"] = outputs[group.opacity_ref.id]
        passes.append(_Pass(group.first, group.end, encoded(wire)))
    constant_rgb_rows = frozenset(
        row.id
        for row in _affine_rows(scene)
        if row.color_ref is not None and row.color_ref.id in constant_outputs
    )
    return _Membership(
        tuple(rows), tuple(passes), constant_rgb_rows, moving, budget.visits - before
    )


def _scene_identities(
    build: PublishedBuild, engine_json: bytes
) -> tuple[tuple[SceneIdentity, ...], tuple[NativeDrawSession, ...]]:
    draws = build.draw_resources.draws if build.draw_resources is not None else {}
    if not draws or len(draws) > 4 or len(draws) != len(build._draw_sessions):
        raise AdapterRefusal("one to four validated shared-engine scenes required")
    if tuple(draws) != build._scene_order:
        raise AdapterRefusal("validated scenes disagree with published scene order")
    logical = None
    scenes, sessions = [], []
    for entry, scene in draws.items():
        if scene.version != VERSION_WITH_COMPOSITION:
            raise AdapterRefusal("raster preparation requires whole-scene version 4")
        if any(
            row.kind not in ("rect", "image") or row.color_ref is None
            for row in _affine_rows(scene)
        ):
            raise AdapterRefusal(
                "raster preparation requires rectangles or verified registered text or paths"
            )
        canvas = (scene.canvas.id, scene.canvas_width, scene.canvas_height)
        if logical is None:
            logical = canvas
        elif logical != canvas:
            raise AdapterRefusal("raster preparation requires identical logical canvases")
        session = build._draw_sessions.get(scene.id)
        if (
            type(session) is not NativeDrawSession
            or session.scene != scene
            or encoded(session.identity["bundle"]) != engine_json
        ):
            raise AdapterRefusal("native session disagrees with published scene or engine snapshot")
        scenes.append(
            SceneIdentity(
                entry,
                _identity(scene.id, "scene identity"),
                scene.version,
                scene.digest,
                scene.plan_sha256,
                hashlib.sha256(scene.raw.encode("utf-8")).hexdigest(),
                canvas,
            )
        )
        sessions.append(session)
    return tuple(scenes), tuple(sessions)


def _capture_alpha(
    build: PublishedBuild,
    scene: SceneIdentity,
    drawable_id: str,
    png_limit: int,
    *,
    path: bool,
    token: CancellationToken | None = None,
) -> tuple[_AlphaBinding, CapturedText | CapturedPath]:
    capture_source, label = (capture_path, "path") if path else (capture_text, "text")
    try:
        capture = capture_source(
            build, scene.entry, drawable_id, token=token, registered_png_limit=png_limit
        )
    except AdapterRefusal:
        raise
    except (OSError, ValueError) as error:
        raise AdapterRefusal(
            f"registered {label} capture could not be verified: {error}"
        ) from error
    if (
        capture.build_id != build.id
        or capture.engine_json != build._engine_json
        or capture.entry != scene.entry
        or capture.scene_id != scene.scene_id
        or capture.snapshot_sha256 != scene.snapshot_sha256
        or capture.manifest_sha256 != scene.manifest_sha256
        or capture.plan_sha256 != scene.plan_sha256
        or capture.drawable_id != drawable_id
        or len(capture.planes) != 1
    ):
        raise AdapterRefusal(f"registered {label} capture differs from prepared build identity")
    source = json.loads(capture.source_json)
    plane = capture.planes[0]
    binding_type = _AlphaBinding if path else _TextBinding
    binding = binding_type(
        capture.entry,
        capture.scene_id,
        capture.drawable_id,
        capture.profile,
        PATH_REGISTRATION if path else source["density"]["registration"],
        hashlib.sha256(capture.source_json.encode("utf-8")).hexdigest(),
        hashlib.sha256(capture.drawable_json.encode("utf-8")).hexdigest(),
        plane.encoded_sha256,
        plane.sha256,
        plane.width,
        plane.height,
        **({} if path else {"font_sha256": source["font_sha256"]}),
    )
    return binding, capture


def _capture_alpha_rows(
    build: PublishedBuild,
    scenes: tuple[SceneIdentity, ...],
    sessions: tuple[NativeDrawSession, ...],
) -> tuple[tuple[_AlphaBinding, ...], dict[str, CapturedText | CapturedPath]]:
    rows = [
        (scene, row)
        for scene, session in zip(scenes, sessions, strict=True)
        for row in _affine_rows(session.scene)
        if row.kind == "image"
    ]
    if len(rows) > _MAX_ALPHA_CAPTURES:
        raise AdapterRefusal("raster preparation coverage capture count limit exceeded")
    if sum(_row_asset(row).pixel_width * _row_asset(row).pixel_height for _, row in rows) > (
        _MAX_ALPHA_COVERAGE_BYTES
    ):
        raise AdapterRefusal("raster preparation coverage byte limit exceeded")
    # Charge every row before decoding, including inactive rows and duplicate
    # sources. Each decode can overlap one PNG/BytesIO copy, two RGBA buffers
    # and one extracted plane. Only unique Alpha8 planes survive the loop.
    # Owner ingress then overlaps the Python plane with the Rust-owned plane.
    path_rows = {(item[0], item[4]) for item in build._verified_path_relations}
    text_rows = {(item[0], item[4]) for item in build._verified_text_relations}
    known_rows = path_rows | text_rows
    ambiguous_rows = path_rows & text_rows
    for scene, row in rows:
        key = scene.entry, row.id
        if key in ambiguous_rows:
            raise AdapterRefusal("registered coverage has multiple verified producers")
        if key not in known_rows:
            raise AdapterRefusal("published coverage producer relationship was not verified")
    allowance = _MAX_ALPHA_PNG_BYTES
    try:
        png_sizes = [
            image_encoded_size(build.root, _row_asset(row).capture_sha256) for _, row in rows
        ]
    except (OSError, ValueError) as error:
        raise AdapterRefusal(
            f"registered coverage capture could not be verified: {error}"
        ) from error
    if sum(png_sizes) > allowance:
        raise AdapterRefusal("raster preparation coverage encoded byte limit exceeded")
    captures: dict[str, CapturedText | CapturedPath] = {}
    bindings: list[_AlphaBinding] = []
    for (scene, row), png_size in zip(rows, png_sizes, strict=True):
        binding, capture = _capture_alpha(
            build, scene, row.id, png_size, path=(scene.entry, row.id) in path_rows
        )
        plane = capture.planes[0]
        if plane.encoded_bytes != png_size:
            raise AdapterRefusal("registered coverage encoded size changed during capture")
        previous = captures.setdefault(binding.sha256, capture).planes[0]
        if (previous.width, previous.height) != (plane.width, plane.height):
            raise AdapterRefusal("prepared Alpha8 identity has conflicting dimensions")
        bindings.append(binding)
    return tuple(bindings), captures


def _prepared_capture(
    preparation: PreparedRasterScene, sha256: str, *, token: CancellationToken | None = None
) -> CapturedText | CapturedPath:
    build = preparation._build
    if (
        not isinstance(build, PublishedBuild)
        or build.id != preparation.build_id
        or build._engine_json != (preparation.engine_json)
    ):
        raise AdapterRefusal("prepared coverage build identity is stale")
    records = [item for item in preparation._alpha if item.sha256 == sha256]
    if not records:
        raise KeyError(sha256)
    scenes = {item.entry: item for item in preparation.scenes}
    allowance = _MAX_ALPHA_PNG_BYTES
    representative = None
    for expected in records:
        binding, captured = _capture_alpha(
            build,
            scenes[expected.entry],
            expected.drawable_id,
            allowance,
            path=expected.producer_profile == PATH_PROFILE,
            token=token,
        )
        if binding != expected:
            raise AdapterRefusal("registered coverage differs from prepared identity")
        allowance -= captured.planes[0].encoded_bytes
        if representative is None:
            representative = captured
    assert representative is not None
    return representative


def prepared_coverage(
    preparation: PreparedRasterScene, sha256: str, *, token: CancellationToken | None = None
) -> CapturedCoverage:
    """Recheck one logical source against the held build without retaining coverage bytes."""
    from beatwright.runtime.engine import engine_identity

    if type(preparation) is not PreparedRasterScene or type(sha256) is not str:
        raise TypeError("prepared coverage requires a PreparedRasterScene and source digest")
    if preparation.engine_json != encoded(engine_identity()):
        raise AdapterRefusal("prepared coverage engine identity is stale")
    return _prepared_capture(preparation, sha256, token=token).planes[0]


def _adapt(
    frames: Sequence[JsonObject],
    build_id: str,
    scenes: tuple[SceneIdentity, ...],
    grid: BackingGrid,
    profile: str,
    membership: tuple[_Membership, ...],
    alpha: tuple[_AlphaBinding, ...] = (),
) -> Request:
    return _adapt_sampled_frames(
        frames,
        build_id=build_id,
        scene_ids=tuple(item.scene_id for item in scenes),
        logical_size=grid.logical,
        backing_size=grid.backing,
        profile=profile,
        grid=grid,
        constant_rgb_rows=tuple(member.constant_rgb_rows for member in membership),
        alpha_rows=tuple(
            {item.drawable_id: item for item in alpha if item.entry == scene.entry}
            for scene in scenes
        ),
    )


def _preflight(
    native: ModuleType,
    descriptor: Request,
    captures: dict[str, CapturedText | CapturedPath] | None = None,
) -> None:
    domain = native.ResourceDomain(
        1, 1, 1, 1, 1, sampler_bytes=_PREVIEW_RASTER_BYTES, sampler_work=_PREVIEW_RASTER_WORK
    )
    try:
        with native.RasterOwner(domain) as owner:
            # Creating the request runs Rust's structural and resource checks.
            # Release the request without rendering a frame.
            if captures:
                publication = owner._publication()
                try:
                    _publish_request(owner, publication, descriptor, captures)
                finally:
                    publication.abort()
            else:
                owner.command(_descriptor_command(descriptor))
    except (native.RequestError, native.CancelledError) as error:
        raise AdapterRefusal(f"whole-scene raster request admission refused: {error}") from error


def _checked_frame(
    member: _Membership,
    session: NativeDrawSession,
    time: Fraction,
    side: Side | None,
    token: CancellationToken | None = None,
) -> dict[str, object]:
    frame = session.sample(time, side=side, token=token)
    expected = member.frame(time, side)
    try:
        matches = encoded(frame) == encoded(expected)
    except TypeError, ValueError:
        matches = False
    if not matches:
        raise AdapterRefusal("sampled raster membership or values disagree with preparation")
    return frame


def _rectangle_wires(layers: Iterable[JsonObject]) -> dict[str, JsonObject]:
    return {
        leaf["provenance"]["item_id"]: leaf
        for item in layers
        for leaf in (
            _rectangle_wires(item["children"]).values() if item["kind"] == "group" else (item,)
        )
    }


def _prove_motion(
    receipt: JsonObject,
    membership: tuple[_Membership, ...],
    sessions: tuple[NativeDrawSession, ...],
    adapt: Callable[[Sequence[JsonObject]], Request],
    preflight: Callable[[Request], None],
) -> None:
    # Each possible all-member case is admitted independently. This includes
    # combinations that never appear together at a real query.
    moving = [
        (scene_index, row_index, row)
        for scene_index, member in enumerate(membership)
        for row_index, row in enumerate(member.rows)
        if row.cuts
    ]
    cuts = sorted(
        {time for member in membership for row in member.rows for time in (*row.window, *row.cuts)}
    )
    # A step selects the same state throughout each open interval. At each
    # cut Left selects the preceding state, Right and omitted select the next.
    complete_cases = prod(len(row.cuts) + 1 for _, _, row in moving)
    query_cases = len(cuts) * 2
    preflights = complete_cases + query_cases
    if (
        preflights > _MAX_PREFLIGHT_CASES
        or preflights * sum(len(item.rows) + len(item.passes) for item in membership)
        > _MAX_PREFLIGHT_NODES
        or query_cases * len(sessions) > _MAX_NATIVE_SAMPLES
        or query_cases * sum(member.plan_visits for member in membership) > _MAX_SAMPLE_VISITS
    ):
        raise AdapterRefusal("raster preparation aggregate finite-state work limit exceeded")

    base_wires = [_rectangle_wires(item["operators"]) for item in receipt["membership"]]
    records = []

    def escaped_size(value: object) -> int:
        return len(json.dumps(value, ensure_ascii=True, separators=(",", ":")))

    allowance = escaped_size(receipt)
    for scene_index, row_index, row in moving:
        row_id = receipt["membership"][scene_index]["rows"][row_index]["id"]
        base_bytes = escaped_size(base_wires[scene_index][row_id])
        # Operator identity, path and fixed-width edge encodings stay fixed.
        # Allow extra digits in the destination and the enclosing JSON syntax.
        allowance += escaped_size(row_id) + 96
        allowance += sum(
            base_bytes + len(encoded(_rational(cut))) + len(map_json) + 96
            for cut, map_json in zip(row.cuts, row.maps, strict=True)
        )
        record = {"id": row_id, "states": []}
        receipt["membership"][scene_index].setdefault("alternatives", []).append(record)
        records.append(record)
    if allowance > _MAX_MOTION_RECEIPT_BYTES:
        raise AdapterRefusal("raster preparation finite-state receipt byte limit exceeded")

    for combination in product(*(range(1 + len(row.cuts)) for _, _, row in moving)):
        changed = [index for index, state in enumerate(combination) if state]
        if not changed:
            continue  # The baseline was admitted by the caller.
        by_scene: list[dict[int, int]] = [{} for _ in membership]
        for index in changed:
            scene_index, row_index, _ = moving[index]
            by_scene[scene_index][row_index] = combination[index]
        descriptor = adapt(
            [
                member.frame(Fraction(0), None, whole=True, states=states)
                for member, states in zip(membership, by_scene, strict=True)
            ]
        )
        preflight(descriptor)
        if len(changed) == 1:
            index = changed[0]
            scene_index, _, row = moving[index]
            state = combination[index] - 1
            record = records[index]
            layers = descriptor_wire(descriptor)["frames"][scene_index]["layers"]
            record["states"].append(
                {
                    "cut": _rational(row.cuts[state]),
                    "map": json.loads(row.maps[state]),
                    "operator": _rectangle_wires(layers)[record["id"]],
                }
            )

    for cut in cuts:
        for side in (Side.LEFT, Side.RIGHT):
            try:
                frames = [
                    _checked_frame(member, session, cut, side)
                    for member, session in zip(membership, sessions, strict=True)
                ]
            except DrawSceneError as error:
                raise AdapterRefusal(
                    f"native raster preparation sample refused: {error}"
                ) from error
            preflight(adapt(frames))


def prepare_build(
    build: PublishedBuild,
    *,
    backing_size: tuple[int, int],
    profile: str,
    css_size: tuple[float, float] | None = None,
    dpr: float = 1.0,
) -> PreparedRasterScene:
    """Admit complete static or finite step-state scenes on one backing grid."""
    from beatwright.runtime.engine import engine_identity
    from beatwright.runtime.publication import PublishedBuild

    if not isinstance(build, PublishedBuild):
        raise TypeError("raster preparation requires a PublishedBuild")
    check_profile(profile)
    with build._draw_lock:
        engine = build._engine_json
        if engine != encoded(engine_identity()):
            raise AdapterRefusal("published raster engine identity is stale")
        scenes, sessions = _scene_identities(build, engine)
        grid = backing_grid(scenes[0].canvas[1:], backing_size, css=css_size, dpr=dpr)
        count = sum(
            len(s.scene.rects)
            + len(s.scene.composition.passes if s.scene.composition is not None else ())
            for s in sessions
        )
        if count > MAX_NODES:
            raise AdapterRefusal("operator node limit exceeded in complete scene set")
        budget = _PlanBudget()
        membership = tuple(_prepare_membership(s.scene, budget) for s in sessions)
        alpha, captures = _capture_alpha_rows(build, scenes, sessions)

        def adapt(frames: Sequence[JsonObject]) -> Request:
            return _adapt(frames, build.id, scenes, grid, profile, membership, alpha)

        def preflight(descriptor: Request) -> None:
            if captures:
                _preflight(sessions[0].native, descriptor, captures)
            else:
                _preflight(sessions[0].native, descriptor)

        # Admit every drawable's baseline geometry, paint and clips, including
        # rows inactive at the next query, before any native scene sampling.
        complete = [item.frame(Fraction(0), None, whole=True) for item in membership]
        descriptor = adapt(complete)
        preflight(descriptor)
        structural = descriptor_wire(descriptor)
        receipt_data = {
            "build_id": build.id,
            "engine": json.loads(engine),
            "grid": grid.wire(),
            "profile": profile,
            "scenes": [asdict(item) for item in scenes],
            "membership": [
                {
                    "rows": [
                        {"window": [_rational(v) for v in row.window], **wire_row}
                        for row, wire_row in zip(item.rows, frame["drawables"], strict=True)
                    ],
                    "passes": frame["passes"],
                    "operators": operators["layers"],
                }
                for item, frame, operators in zip(
                    membership, complete, structural["frames"], strict=True
                )
            ],
        }
        if alpha:
            receipt_data["alpha_sources"] = [
                item.source_wire()
                for item in {binding.sha256: binding for binding in alpha}.values()
            ]
            receipt_data["alpha_bindings"] = [asdict(binding) for binding in alpha]
        moving = any(item.moving for item in membership)
        if moving:
            _prove_motion(receipt_data, membership, sessions, adapt, preflight)
        receipt = encoded(receipt_data)
        if moving and len(receipt) > _MAX_MOTION_RECEIPT_BYTES:
            raise AdapterRefusal("raster preparation finite-state receipt byte limit exceeded")
        return PreparedRasterScene(
            build.id,
            engine,
            scenes,
            grid,
            profile,
            hashlib.sha256(receipt).hexdigest(),
            receipt,
            membership,
            alpha,
            build,
            sessions,
        )


def sample_prepared(
    preparation: PreparedRasterScene,
    time_ms: Fraction | str | float,
    *,
    side: Side | None = None,
    token: CancellationToken | None = None,
) -> SampledRasterSnapshot:
    """Sample the held generation and check exact projected membership and values."""
    from beatwright.runtime.engine import engine_identity

    if type(preparation) is not PreparedRasterScene:
        raise TypeError("raster sampling requires a PreparedRasterScene")
    time = _exact(time_ms, "Frame time")
    if side is not None and type(side) is not Side:
        raise TypeError("Frame side requires Side or None")
    build = preparation._build
    if not isinstance(build, PublishedBuild):
        raise AdapterRefusal("prepared raster build was not a published generation")
    with build._draw_lock:
        if build.id != preparation.build_id or preparation.engine_json != encoded(
            engine_identity()
        ):
            raise AdapterRefusal("prepared raster build or engine identity is stale")
        if build._engine_json != preparation.engine_json or any(
            build._draw_sessions.get(item.scene_id) is not session
            or session.scene != build.draw_resources.draws[item.entry]
            or encoded(session.identity["bundle"]) != preparation.engine_json
            for item, session in zip(preparation.scenes, preparation._sessions, strict=True)
        ):
            raise AdapterRefusal("prepared raster sessions disagree with held build")
        frames = [
            _checked_frame(member, session, time, side, token)
            for member, session in zip(preparation._membership, preparation._sessions, strict=True)
        ]
        descriptor = _adapt(
            frames,
            preparation.build_id,
            preparation.scenes,
            preparation.grid,
            preparation.profile,
            preparation._membership,
            preparation._alpha,
        )
        identity = hashlib.sha256(
            encoded(
                {"preparation": preparation.identity, "descriptor": descriptor_wire(descriptor)}
            )
        ).hexdigest()
        return SampledRasterSnapshot(preparation, descriptor, identity)


def capture_build(
    build: PublishedBuild,
    time_ms: Fraction | str | float,
    *,
    backing_size: tuple[int, int],
    profile: str,
    side: Side | None = None,
) -> SampledRasterSnapshot:
    """Capture a raster request on a grid with one backing pixel per logical unit."""
    prepared = prepare_build(build, backing_size=backing_size, profile=profile)
    if prepared.grid.backing != prepared.grid.logical:
        raise AdapterRefusal("positive integral unit backing grid required")
    return sample_prepared(prepared, time_ms, side=side)
