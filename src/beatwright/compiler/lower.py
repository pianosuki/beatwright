"""Lower authored scenes into validated evaluator programs."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import replace
from fractions import Fraction
from typing import TYPE_CHECKING, Self, cast

from beatwright.compiler.contracts import LowerableScene
from beatwright.model import JsonObject
from beatwright.model.affine import Point, Space
from beatwright.model.animation import (
    Curve,
    PropertyValue,
    Step,
    Tween,
    VectorInput,
    _signature,
    _time,
    _value,
    srgb,
)
from beatwright.model.authoring import (
    MAX_AUTHOR_NODES,
    MAX_CLIP_DEPTH,
    Clip,
    Group,
    Image,
    Path,
    PlacedClip,
    Rect,
    SceneNode,
    Text,
    _draw_id,
    _id,
    _ordered,
)
from beatwright.model.composition import (
    Composition,
    IsolationPass,
    pass_identity,
)
from beatwright.model.curves import Angle, Color, Scalar, Vec2
from beatwright.model.curves import Curve as EngineCurve
from beatwright.model.curves import Step as EngineStep
from beatwright.model.curves import Tween as EngineTween
from beatwright.model.curves.core import CurveConflict
from beatwright.model.curves.diagnostics import rational_text
from beatwright.model.curves.values import Value, number
from beatwright.model.ir.clocks import ClockView, PlacedBinding, Placement
from beatwright.model.ir.curves import CurveEntry, DocumentConflict
from beatwright.model.ir.signals import (
    Arithmetic,
    BindingRead,
    ColorMultiply,
    Components,
    Compose,
    Constant,
    EvaluationProgram,
    Kind,
    Ref,
    ScalarMath,
    Signal,
    Spatial,
)
from beatwright.model.temporal import (
    ClipClock,
    ClockDomain,
    LocalInstant,
    Unit,
    at_ms,
    ms,
)
from beatwright.model.text import PreparedText, TextRequest
from beatwright.render.text_density import (
    StretchBound,
    TextRasterTarget,
    TextSampling,
    transform_stretch,
)
from beatwright.runtime.scene import AffineDrawable, DrawScene, ImageAsset
from beatwright.runtime.scene import Rect as DrawRect

if TYPE_CHECKING:
    from beatwright.render.geometry import PathGeometry
    from beatwright.render.reference_text import PreparedReferenceText, ReferenceTextRequest


def _scale_vec2_spec(spec: object, factor: tuple[float, float]) -> PropertyValue | Curve:
    """Scale every Vec2 value of a static value or curve by a per-axis factor."""
    if type(spec) is Curve:
        return replace(
            spec,
            default=_scaled_vec2(spec.default, factor),
            segments=tuple(_scaled_segment(segment, factor) for segment in spec.segments),
        )
    if type(spec) is tuple and len(spec) == 2:
        return (spec[0] * factor[0], spec[1] * factor[1])
    raise TypeError("Transform scale requires a vector value or a curve")


def _scaled_segment(segment: Tween | Step, factor: tuple[float, float]) -> Tween | Step:
    if type(segment) is Tween:
        return replace(
            segment,
            from_value=_scaled_vec2(segment.from_value, factor),
            to_value=_scaled_vec2(segment.to_value, factor),
        )
    if type(segment) is Step:
        return replace(segment, value=_scaled_vec2(segment.value, factor))
    raise TypeError("Curve segments require a tween or a step")


def _scaled_vec2(value: PropertyValue, factor: tuple[float, float]) -> PropertyValue:
    if type(value) is tuple and len(value) == 2:
        return (value[0] * factor[0], value[1] * factor[1])
    return value


def _needs_affine(items: tuple[SceneNode, ...]) -> bool:
    pending = [(items, 0)]
    count = 0
    affine = False
    while pending:
        children, depth = pending.pop()
        if depth > MAX_CLIP_DEPTH:
            raise ValueError("Clip/group nesting exceeds 16 ancestors")
        count += len(children)
        if count > MAX_AUTHOR_NODES:
            raise ValueError("Scene expansion exceeds 1024 authored nodes")
        for item in children:
            if type(item) in (Image, Path, Text, Group) or (
                type(item) is Rect and item.transform.uses_affine()
            ):
                affine = True
            if type(item) is PlacedClip:
                pending.append((item.clip.nodes, depth + 1))
            elif type(item) is Group:
                pending.append((item.nodes, depth + 1))
    return affine


def _pooled_opacity(item: Image | Text) -> Curve:
    """Fold a pooled item's visibility windows into its opacity curve.

    Steps preserve authored opacity inside each window and set it to zero outside.
    Each opacity segment lies within one window, so the compiler can combine the curves
    without sampling. Transform curves can move the sprite between visible windows.
    """
    from beatwright.model.animation import Step as AuthoredStep
    from beatwright.model.temporal import at_ms

    lifetimes: list[tuple[Fraction, Fraction]] = [
        (_time(window[0], "Pooled window"), _time(window[1], "Pooled window"))
        for window in (item.during, *item.windows)
    ]
    primary = item.during[0]
    local = isinstance(primary, LocalInstant)
    authored = item.opacity
    segments: list[Tween | Step] = []

    def step(value_ms: Fraction, value: float) -> None:
        # The gate uses the item's clock, either global instants or a clip's local domain.
        at = (
            LocalInstant(cast("LocalInstant", primary).domain, value_ms)
            if local
            else at_ms(value_ms)
        )
        segments.append(AuthoredStep(at, value))

    authored_curve = authored if type(authored) is Curve else None
    inside = [
        (
            segment,
            _time(segment.start if isinstance(segment, Tween) else segment.at, "Pooled opacity"),
            _time(segment.end if isinstance(segment, Tween) else segment.at, "Pooled opacity"),
        )
        for segment in (authored_curve.segments if authored_curve is not None else ())
    ]
    for first, last in lifetimes:
        window_segments = [
            (segment, start, end)
            for segment, start, end in inside
            if first <= start and end <= last
        ]
        if authored_curve is not None:
            # Use the curve default until the first segment in each window.
            if not any(start == first for _, start, _ in window_segments):
                step(first, float(cast("Scalar", authored_curve.default).value))
            segments.extend(segment for segment, _, _ in window_segments)
        else:
            constant = cast("float", authored)
            step(first, float(constant))
        step(last, 0.0)
    return Curve(0.0, tuple(segments))


def _conflict_text(
    label: tuple[str, tuple[str, ...], str, Fraction, bool], conflict: CurveConflict
) -> str:
    """Name the drawable, the property and the times two writers clash."""
    kind, path, prop, shift, absolute = label
    where = repr(path[0]) if len(path) == 1 else repr(path)

    def writer(segment: EngineTween[Value] | EngineStep[Value]) -> str:
        at = rational_text(segment.start.value + shift)
        prefix = "at_ms" if absolute else "clip_ms"
        source = f" at {segment.source}" if segment.source is not None else ""
        return f"{prefix} {at}{source}"

    return (
        f"{kind} {where} {prop}: {conflict.reason}: "
        f"{writer(conflict.first)} conflicts with {writer(conflict.second)}"
    )


class _Lowering:
    def __init__(self: Self, scene: LowerableScene) -> None:
        self.scene = scene
        self.space = Space(scene.canvas.space)
        self.domains: dict[str, ClockDomain] = {}
        self.views: dict[str, ClockView] = {}
        self.placements: dict[str, Placement] = {}
        self.curves: dict[str, CurveEntry[Value]] = {}
        self.curve_labels: dict[str, tuple[str, tuple[str, ...], str, Fraction, bool]] = {}
        self.project_clocks: set[str] = set()
        self.bindings: list[PlacedBinding] = []
        self.signals: list[Signal] = []
        self.drawables: list[DrawRect | AffineDrawable] = []
        self.expanded = 0
        self.definitions: dict[int, str] = {}

    def definition(self: Self, clip: Clip, depth: int = 0) -> str:
        if depth > MAX_CLIP_DEPTH:
            raise ValueError("Clip nesting exceeds 16 ancestors")
        key = id(clip)
        if key not in self.definitions:
            # Child hashes avoid expanding a reused subtree while hashing its parent.
            nodes: list[object] = []
            for node in clip.nodes:
                if type(node) is PlacedClip:
                    nodes.append(
                        [
                            "clip",
                            node.id,
                            _signature(node.at),
                            node.order,
                            self.definition(node.clip, depth + 1),
                        ]
                    )
                else:
                    nodes.append(_signature(node))
            payload = json.dumps(
                ["beatwright.elapsed_clip_definition_v1", _signature(clip.duration), nodes],
                sort_keys=True,
                ensure_ascii=False,
                separators=(",", ":"),
                allow_nan=False,
            )
            self.definitions[key] = hashlib.sha256(payload.encode()).hexdigest()
        return self.definitions[key]

    def clock(
        self: Self, key: str, duration: Fraction, *, absolute: bool = False
    ) -> tuple[ClockDomain, str]:
        """Create or reuse a drawable clock. Set absolute for the project clock."""
        source_id, local_id, view_id = (_id(key, role) for role in ("source", "local", "view"))
        if view_id not in self.views:
            source = ClockDomain(source_id, Unit.MILLISECONDS)
            self.domains[source_id] = source
            self.domains[local_id] = ClockDomain(local_id, Unit.MILLISECONDS)
            self.views[view_id] = ClockView(view_id, source_id, local_id, ClipClock(ms(duration)))
        if absolute:
            self.project_clocks.add(source_id)
        return self.domains[source_id], view_id

    def placement(self: Self, path: tuple[str, ...], view_id: str, origin: Fraction) -> str:
        placement_id = _id("placement", *path)
        self.placements[placement_id] = Placement(placement_id, view_id, at_ms(origin))
        return placement_id

    def bind(
        self: Self,
        item: Rect | Image | Path | Text | Group,
        path: tuple[str, ...],
        definition: str,
        source: ClockDomain,
        placement: str,
        shift: Fraction,
        prop: str,
        spec: Curve,
        kind: str,
        read_id: str,
        definition_path: tuple[str, ...] | None = None,
    ) -> Ref:
        curve_id = _id(
            definition,
            *(definition_path if definition_path is not None else (item.id,)),
            prop,
            "curve",
        )
        if curve_id not in self.curves:
            segments: list[EngineTween[Value] | EngineStep[Value]] = []
            for segment in spec.segments:
                at = (
                    _time(
                        segment.start if isinstance(segment, Tween) else segment.at, "Curve segment"
                    )
                    - shift
                )
                if isinstance(segment, Tween):
                    segments.append(
                        EngineTween(
                            source.at(at),
                            source.at(_time(segment.end, "Curve end") - shift),
                            _value(segment.from_value, kind),
                            _value(segment.to_value, kind),
                            segment.ease,
                            segment.source,
                        )
                    )
                else:
                    segments.append(
                        EngineStep(source.at(at), _value(segment.value, kind), segment.source)
                    )
            self.curves[curve_id] = CurveEntry(
                curve_id, EngineCurve(source, _value(spec.default, kind), tuple(segments))
            )
            self.curve_labels[curve_id] = (
                type(item).__name__,
                path,
                prop,
                shift,
                source.id in self.project_clocks,
            )
        binding_id = _id("binding", *path, prop)
        self.bindings.append(PlacedBinding(binding_id, curve_id, placement))
        self.signals.append(Signal(read_id, BindingRead(binding_id)))
        return Ref(read_id)

    def emit(
        self: Self,
        item: Rect,
        path: tuple[str, ...],
        definition: str,
        source: ClockDomain,
        placement: str,
        shift: Fraction,
        window: tuple[Fraction, Fraction],
    ) -> None:
        center_id, alpha_id = (_id("node", *path, prop) for prop in ("center", "opacity"))
        if isinstance(item.transform.position, Curve):
            pair = self.bind(
                item,
                path,
                definition,
                source,
                placement,
                shift,
                "position",
                item.transform.position,
                "vec2",
                _id("node", *path, "position", "read"),
            )
            self.signals.append(Signal(center_id, Spatial(pair, self.space.id, Kind.POINT)))
        else:
            self.signals.append(
                Signal(
                    center_id,
                    Constant(
                        Point(
                            cast("VectorInput", item.transform.position)[0],
                            cast("VectorInput", item.transform.position)[1],
                            self.space,
                        )
                    ),
                )
            )
        if type(item.opacity) is Curve:
            self.bind(
                item,
                path,
                definition,
                source,
                placement,
                shift,
                "opacity",
                item.opacity,
                "scalar",
                alpha_id,
            )
        else:
            self.signals.append(Signal(alpha_id, Constant(Scalar(cast("float", item.opacity)))))
        if window[0] < window[1]:
            self.drawables.append(
                DrawRect(
                    _draw_id(path),
                    Ref(center_id),
                    Ref(alpha_id),
                    item.width,
                    item.height,
                    cast("str", item.fill),
                    window,
                )
            )

    def walk(
        self: Self,
        items: tuple[SceneNode, ...],
        path: tuple[str, ...] = (),
        origin: Fraction = Fraction(0),
        inherited: tuple[Fraction, Fraction] | None = None,
        definition: str | None = None,
        source: ClockDomain | None = None,
        placement: str | None = None,
        depth: int = 0,
    ) -> None:
        if depth > MAX_CLIP_DEPTH:
            raise ValueError("Clip nesting exceeds 16 ancestors")
        for item in _ordered(items):
            self.expanded += 1
            if self.expanded > MAX_AUTHOR_NODES:
                raise ValueError("Scene expansion exceeds 1024 authored nodes")
            child_path = (*path, item.id)
            if isinstance(item, PlacedClip):
                start = origin + _time(item.at, "Clip placement")
                end = start + item.clip.duration.value
                window = (
                    (start, end)
                    if inherited is None
                    else (max(start, inherited[0]), min(end, inherited[1]))
                )
                key = self.definition(item.clip)
                child_source, view = self.clock(key, item.clip.duration.value)
                placed = self.placement(child_path, view, start)
                self.walk(
                    item.clip.nodes, child_path, start, window, key, child_source, placed, depth + 1
                )
            else:
                if not isinstance(item, Rect):
                    raise ValueError("Draw scene v2 supports rectangles only")
                start, end = (origin + _time(t, "Rect window") for t in item.during)
                window = (
                    (start, end)
                    if inherited is None
                    else (max(start, inherited[0]), min(end, inherited[1]))
                )
                if definition is None:
                    key = _id("global", *child_path)
                    node_source, view = self.clock(key, end - start, absolute=True)
                    placed = self.placement(child_path, view, start)
                    self.emit(item, child_path, key, node_source, placed, start, window)
                else:
                    if source is None or placement is None:
                        raise ValueError(
                            "Nested rectangles require a clip definition and placement"
                        )
                    self.emit(item, child_path, definition, source, placement, Fraction(0), window)

    def build(self: Self) -> DrawScene:
        pending = [(self.scene.items, 0)]
        count = 0
        while pending:
            items, depth = pending.pop()
            if depth > MAX_CLIP_DEPTH:
                raise ValueError("Clip nesting exceeds 16 ancestors")
            count += len(items)
            if count > MAX_AUTHOR_NODES:
                raise ValueError("Scene expansion exceeds 1024 authored nodes")
            pending.extend(
                (item.clip.nodes, depth + 1) for item in items if type(item) is PlacedClip
            )
        self.walk(self.scene.items)
        program = EvaluationProgram(
            _id(self.scene.id, "program"),
            domains=tuple(self.domains.values()),
            curves=tuple(self.curves.values()),
            views=tuple(self.views.values()),
            placements=tuple(self.placements.values()),
            bindings=tuple(self.bindings),
            spaces=(self.space,),
            signals=tuple(self.signals),
        )
        windows = [cast("tuple[Fraction, Fraction]", r.exact_window) for r in self.drawables]
        start = min((w[0] for w in windows), default=Fraction(0))
        end = max((w[1] for w in windows), default=Fraction(0))
        try:
            return DrawScene(
                program,
                self.scene.id,
                self.scene.name if self.scene.name is not None else self.scene.id[:256],
                self.space,
                self.scene.canvas.width,
                self.scene.canvas.height,
                start,
                end,
                tuple(self.drawables),
                version=2,
            )
        except DocumentConflict as error:
            label = self.curve_labels.get(error.curve_id)
            if label is None:
                raise
            raise ValueError(_conflict_text(label, error.conflict)) from error


class _AffineLowering(_Lowering):
    """Flatten authored groups into typed local-to-canvas map roots."""

    def __init__(
        self: Self,
        scene: LowerableScene,
        asset_resolver: Callable[[str], ImageAsset] | None,
        text_resolver: Callable[[TextRequest], PreparedText] | None,
        raster_target: TextRasterTarget | None = None,
        reference_resolver: Callable[[ReferenceTextRequest], PreparedReferenceText] | None = None,
        path_resolver: Callable[[PathGeometry], str] | None = None,
        native_text_dims: bool = False,
    ) -> None:
        super().__init__(scene)
        self.asset_resolver = asset_resolver
        self.text_resolver = text_resolver
        self.reference_resolver = reference_resolver
        self.path_resolver = path_resolver
        self.native_text_dims = native_text_dims
        self.path_sources: list[str] = []
        self.prepared_reference: dict[ReferenceTextRequest, PreparedReferenceText] = {}
        self.reference_sources: dict[str, str] = {}
        self.reference_bindings: list[JsonObject] = []
        self.raster_target = raster_target
        self.compositing = scene.compositing_profile is not None
        self.passes: list[IsolationPass | None] = []
        self.prepared_text: dict[TextRequest, PreparedText] = {}
        self.text_sources: list[str] = []
        self.spaces = {self.space.id: self.space}

    def _prepare_text(
        self: Self, item: Text, path: tuple[str, ...], stretch: StretchBound
    ) -> PreparedText:
        try:
            request = item.request()
            if self.raster_target is not None and item.density == "target":
                request = replace(request, sampling=TextSampling(self.raster_target, stretch))
            return self._prepare_text_value(item, request)
        except Exception as error:
            raise ValueError(f"Text {path!r}: {error}") from error

    def _prepare_text_value(self: Self, item: Text, request: TextRequest) -> PreparedText:
        if self.text_resolver is None:
            raise ValueError(f"Text {item.id!r} requires a text resolver")
        if request not in self.prepared_text:
            prepared = self.text_resolver(request)
            if type(prepared) is not PreparedText or type(prepared.asset) is not ImageAsset:
                raise ValueError(f"Text {item.id!r} resolver returned invalid prepared text")
            for name in ("width", "height"):
                if number(getattr(prepared, name), f"Text {name}") <= 0:
                    raise ValueError(f"Text {item.id!r} resolver returned nonpositive {name}")
            if type(prepared.center) is not tuple or len(prepared.center) != 2:
                raise ValueError(f"Text {item.id!r} resolver returned invalid center")
            for coordinate in prepared.center:
                number(coordinate, "Text center")
            if type(prepared.source_json) is not str:
                raise ValueError(f"Text {item.id!r} resolver returned invalid source JSON")
            try:
                source = json.loads(prepared.source_json)
                canonical = json.dumps(
                    source,
                    sort_keys=True,
                    ensure_ascii=False,
                    separators=(",", ":"),
                    allow_nan=False,
                )
            except (TypeError, ValueError) as error:
                raise ValueError(
                    f"Text {item.id!r} resolver returned invalid source JSON"
                ) from error
            if (
                type(source) is not dict
                or "drawable_id" in source
                or canonical != prepared.source_json
            ):
                raise ValueError(f"Text {item.id!r} resolver returned noncanonical source JSON")
            from beatwright.render.text import validate_prepared_text

            validate_prepared_text(request, prepared)
            self.prepared_text[request] = prepared
        return self.prepared_text[request]

    def _prepare_reference(
        self: Self, item: Text, path: tuple[str, ...], stretch: StretchBound
    ) -> tuple[PreparedReferenceText, list[Color | Curve | Tween | Step]]:
        from beatwright.model.text_runs import PROFILE
        from beatwright.render.outlines import MAX_SLOTS
        from beatwright.render.outlines import SourceSpan as PaintSpan
        from beatwright.render.reference_text import PreparedReferenceText, ReferenceTextRequest
        from beatwright.render.text_density import density_demand

        try:
            if self.reference_resolver is None:
                raise ValueError("reference text requires a reference resolver")
            target = self.raster_target or TextRasterTarget.canvas(
                self.scene.canvas.width, self.scene.canvas.height
            )
            demand = density_demand(item.font_size, stretch, target)
            reference = item.reference
            if reference is None:
                raise ValueError("Reference text requires reference wording")
            paints = [item.ink if item.ink is not None else srgb("#ffffff")]
            spans = []
            for span in reference.spans:
                if span.paint not in paints:
                    paints.append(span.paint)
                    if len(paints) > MAX_SLOTS:
                        raise ValueError(f"Reference text exceeds {MAX_SLOTS} distinct paint slots")
                spans.append(
                    PaintSpan(span.source_sha256, span.start, span.end, paints.index(span.paint))
                )
            request = ReferenceTextRequest(
                wording=item.request(),
                paint_profile=PROFILE,
                pixel_em=demand.bucket_em,
                spans=tuple(spans),
                features=reference.features,
                sampling=TextSampling(target, stretch),
            )
            if request not in self.prepared_reference:
                prepared = self.reference_resolver(request)
                if (
                    type(prepared) is not PreparedReferenceText
                    or prepared.request != request
                    or prepared.run.pixel_em != request.pixel_em
                    or prepared.run.font_size != item.font_size
                    or any(slot >= len(paints) for slot in prepared.run.active_slots)
                ):
                    raise ValueError("Reference resolver returned mismatched prepared text")
                self.prepared_reference[request] = prepared
            return self.prepared_reference[request], paints
        except Exception as error:
            raise ValueError(f"Text {path!r}: {error}") from error

    def _center_map(
        self: Self,
        path: tuple[str, ...],
        local_space: Space,
        world: Ref,
        center: tuple[float, float],
    ) -> tuple[Space, Ref]:
        image_space = Space(_id("space", *path, "image_center"))
        if image_space.id in self.spaces:
            raise ValueError(
                f"Generated image space {image_space.id!r} collides with a declared space"
            )
        self.spaces[image_space.id] = image_space
        refs = {}
        for name, value in (
            ("position", Vec2(*center)),
            ("pivot", Vec2(0, 0)),
            ("rotation", Angle(0)),
            ("shear", Vec2(0, 0)),
            ("scale", Vec2(1, 1)),
        ):
            signal_id = _id("node", *path, "image_center", name)
            self.signals.append(Signal(signal_id, Constant(value)))
            refs[name] = Ref(signal_id)
        map_id = _id("node", *path, "image_center", "map")
        self.signals.append(
            Signal(
                map_id,
                Components(
                    image_space.id,
                    local_space.id,
                    refs["position"],
                    refs["pivot"],
                    refs["rotation"],
                    refs["shear"],
                    refs["scale"],
                ),
            )
        )
        world_id = _id("node", *path, "image_world_map")
        self.signals.append(Signal(world_id, Compose(world, Ref(map_id))))
        return image_space, Ref(world_id)

    def _source_property(
        self: Self,
        item: Rect | Image | Path | Text | Group,
        path: tuple[str, ...],
        definition: str,
        source: ClockDomain,
        placement: str,
        shift: Fraction,
        name: str,
        spec: PropertyValue | str | Curve | Tween | Step,
        kind: str,
        definition_path: tuple[str, ...],
    ) -> Ref:
        signal_id = _id("node", *path, name)
        if type(spec) is Curve:
            return self.bind(
                item,
                path,
                definition,
                source,
                placement,
                shift,
                name,
                spec,
                kind,
                signal_id,
                definition_path,
            )
        self.signals.append(Signal(signal_id, Constant(_value(spec, kind))))
        return Ref(signal_id)

    def _multiply_color(
        self: Self, path: tuple[str, ...], name: str, left: Ref | None, right: Ref | None
    ) -> Ref | None:
        if left is None:
            return right
        if right is None:
            return left
        signal_id = _id("node", *path, name)
        self.signals.append(Signal(signal_id, ColorMultiply(left, right)))
        return Ref(signal_id)

    def _property(
        self: Self,
        item: Rect | Image | Path | Text | Group,
        path: tuple[str, ...],
        definition: str,
        source: ClockDomain,
        placement: str,
        shift: Fraction,
        name: str,
        kind: str,
        definition_path: tuple[str, ...],
    ) -> Ref:
        spec = getattr(item.transform, name) if name != "opacity" else item.opacity
        if name == "opacity" and isinstance(item, (Image, Text)) and item.windows:
            spec = _pooled_opacity(item)
        return self._property_spec(
            spec,
            item,
            path,
            definition,
            source,
            placement,
            shift,
            name,
            kind,
            definition_path,
        )

    def _property_spec(
        self: Self,
        spec: PropertyValue | str | Curve | Tween | Step,
        item: Rect | Image | Path | Text | Group,
        path: tuple[str, ...],
        definition: str,
        source: ClockDomain,
        placement: str,
        shift: Fraction,
        name: str,
        kind: str,
        definition_path: tuple[str, ...],
    ) -> Ref:
        signal_id = _id("node", *path, name)
        if type(spec) is Curve:
            return self.bind(
                item,
                path,
                definition,
                source,
                placement,
                shift,
                name,
                spec,
                kind,
                signal_id,
                definition_path,
            )
        value = _value(spec, kind)
        self.signals.append(Signal(signal_id, Constant(value)))
        return Ref(signal_id)

    def _transform(
        self: Self,
        item: Rect | Image | Path | Text | Group,
        path: tuple[str, ...],
        definition: str,
        source: ClockDomain,
        placement: str,
        shift: Fraction,
        definition_path: tuple[str, ...],
        parent_space: Space,
        parent_map: Ref | None,
        parent_opacity: Ref | None,
        parent_stretch: StretchBound | None = None,
    ) -> tuple[Space, Ref, Ref]:
        stretch = StretchBound() if parent_stretch is None else parent_stretch
        local_space = Space(_id("space", *path))
        if local_space.id in self.spaces:
            raise ValueError(
                f"Generated local space {local_space.id!r} collides with a declared space"
            )
        self.spaces[local_space.id] = local_space
        native_scale: tuple[float, float] | None = None
        if self.native_text_dims and type(item) is Text:
            # For native-dimension text, center the glyph box at the authored position. Apply
            # the authored font size through the scale track so one drawn pixel spans exactly
            # 9/8 logical units.
            prepared = self._prepare_text(item, path, stretch)
            native_scale = (
                prepared.width / (prepared.asset.pixel_width * 9 / 8),
                prepared.height / (prepared.asset.pixel_height * 9 / 8),
            )
        properties = {
            name: self._property_spec(
                _scale_vec2_spec(item.transform.scale, native_scale)
                if name == "scale" and native_scale is not None
                else getattr(item.transform, name),
                item,
                path,
                definition,
                source,
                placement,
                shift,
                name,
                kind,
                definition_path,
            )
            for name, kind in (
                ("position", "vec2"),
                ("pivot", "vec2"),
                ("rotation", "angle"),
                ("shear", "vec2"),
                ("scale", "vec2"),
            )
        }
        local_id = _id("node", *path, "local_map")
        self.signals.append(
            Signal(
                local_id,
                Components(
                    local_space.id,
                    parent_space.id,
                    properties["position"],
                    properties["pivot"],
                    properties["rotation"],
                    properties["shear"],
                    properties["scale"],
                ),
            )
        )
        world = Ref(local_id)
        if parent_map is not None:
            world_id = _id("node", *path, "world_map")
            self.signals.append(Signal(world_id, Compose(parent_map, world)))
            world = Ref(world_id)
        alpha = self._property(
            item, path, definition, source, placement, shift, "opacity", "scalar", definition_path
        )
        if parent_opacity is not None:
            alpha_id = _id("node", *path, "world_opacity")
            self.signals.append(
                Signal(alpha_id, ScalarMath(Arithmetic.MULTIPLY, parent_opacity, alpha))
            )
            alpha = Ref(alpha_id)
        return local_space, world, alpha

    def walk(
        self: Self,
        items: tuple[SceneNode, ...],
        path: tuple[str, ...] = (),
        origin: Fraction = Fraction(0),
        inherited: tuple[Fraction, Fraction] | None = None,
        definition: str | None = None,
        source: ClockDomain | None = None,
        placement: str | None = None,
        depth: int = 0,
        parent_space: Space | None = None,
        parent_map: Ref | None = None,
        parent_opacity: Ref | None = None,
        definition_path: tuple[str, ...] = (),
        source_shift: Fraction = Fraction(0),
        parent_stretch: StretchBound | None = None,
        parent_tint: Ref | None = None,
        parent_pass: str | None = None,
    ) -> None:
        if depth > MAX_CLIP_DEPTH:
            raise ValueError("Clip/group nesting exceeds 16 ancestors")
        parent_space = self.space if parent_space is None else parent_space
        parent_stretch = StretchBound() if parent_stretch is None else parent_stretch
        for item in _ordered(items):
            self.expanded += 1
            if self.expanded > MAX_AUTHOR_NODES:
                raise ValueError("Scene expansion exceeds 1024 authored nodes")
            child_path = (*path, item.id)
            if isinstance(item, PlacedClip):
                start = origin + _time(item.at, "Clip placement")
                end = start + item.clip.duration.value
                window = (
                    (start, end)
                    if inherited is None
                    else (max(start, inherited[0]), min(end, inherited[1]))
                )
                key = self.definition(item.clip)
                child_source, view = self.clock(key, item.clip.duration.value)
                placed = self.placement(child_path, view, start)
                self.walk(
                    item.clip.nodes,
                    child_path,
                    start,
                    window,
                    key,
                    child_source,
                    placed,
                    depth + 1,
                    parent_space,
                    parent_map,
                    parent_opacity,
                    (),
                    Fraction(0),
                    parent_stretch,
                    parent_tint,
                    parent_pass,
                )
                continue
            # A pooled drawable spans the full window list. Opacity hides it between windows.
            windows = (item.during, *getattr(item, "windows", ()))
            start, end = (
                origin + _time(windows[0][0], "Drawable window"),
                origin + _time(windows[-1][1], "Drawable window"),
            )
            window = (
                (start, end)
                if inherited is None
                else (max(start, inherited[0]), min(end, inherited[1]))
            )
            if definition is None:
                key = _id("global", *child_path)
                node_source, view = self.clock(key, end - start, absolute=True)
                placed = self.placement(child_path, view, start)
                shift = start
            else:
                if source is None or placement is None:
                    raise ValueError("Nested drawables require a clip definition and placement")
                key, node_source, placed, shift = definition, source, placement, source_shift
            relative = (*definition_path, item.id)
            stretch = transform_stretch(item.transform, parent_stretch)
            local_space, world, alpha = self._transform(
                item,
                child_path,
                key,
                node_source,
                placed,
                shift,
                relative,
                parent_space,
                parent_map,
                parent_opacity,
                parent_stretch,
            )
            tint = parent_tint
            if self.compositing and item.tint is not None:
                own_tint = self._source_property(
                    item,
                    child_path,
                    key,
                    node_source,
                    placed,
                    shift,
                    "tint",
                    item.tint,
                    "color",
                    relative,
                )
                tint = self._multiply_color(child_path, "world_tint", parent_tint, own_tint)
            if isinstance(item, Group):
                pass_index = None
                child_pass = parent_pass
                isolation = item.isolation
                own_pass = None
                if self.compositing and isolation is not None:
                    pass_index = len(self.passes)
                    own_pass = pass_identity(child_path)
                    child_pass = own_pass
                    self.passes.append(None)
                    first = len(self.drawables)
                    pass_alpha = self._source_property(
                        item,
                        child_path,
                        key,
                        node_source,
                        placed,
                        shift,
                        "isolation_opacity",
                        isolation.opacity,
                        "scalar",
                        relative,
                    )
                self.walk(
                    item.nodes,
                    child_path,
                    origin,
                    window,
                    key,
                    node_source,
                    placed,
                    depth + 1,
                    local_space,
                    world,
                    alpha,
                    relative,
                    shift,
                    stretch,
                    tint,
                    child_pass,
                )
                if (
                    pass_index is not None
                    and own_pass is not None
                    and isolation is not None
                    and first < len(self.drawables)
                ):
                    self.passes[pass_index] = IsolationPass(
                        own_pass,
                        child_path,
                        parent_pass,
                        first,
                        len(self.drawables),
                        pass_alpha,
                        isolation.bounds,
                    )
                continue
            asset = None
            if type(item) is Image:
                if self.asset_resolver is None:
                    raise ValueError(f"Image {item.id!r} requires an asset resolver")
                asset = self.asset_resolver(item.asset)
                if type(asset) is not ImageAsset or asset.source_ref != item.asset:
                    raise ValueError(
                        f"Image {item.id!r} resolver returned mismatched asset metadata"
                    )
            if type(item) is Path and window[0] < window[1]:
                from beatwright.runtime.scene import _canonical, _strict_json

                if self.path_resolver is None:
                    raise ValueError(f"Path {item.id!r} requires a path resolver")
                path_source = _strict_json(self.path_resolver(item._geometry()))
                if type(path_source) is not dict:
                    raise ValueError("Path resolver requires a captured source record")
                from beatwright.render.paths import path_geometry

                if path_geometry(path_source) != item._geometry():
                    raise ValueError("Path resolver geometry differs from authored Path")
                asset = ImageAsset(**path_source["asset"])
                path_source["drawable_id"] = _draw_id(child_path)
                self.path_sources.append(_canonical(path_source))
            if type(item) is Text and item.reference is not None:
                reference, paints = self._prepare_reference(item, child_path, stretch)
                if window[0] < window[1]:
                    refs = []
                    for slot in reference.run.active_slots:
                        paint = self._source_property(
                            item,
                            child_path,
                            key,
                            node_source,
                            placed,
                            shift,
                            f"ink_{slot}",
                            paints[slot],
                            "color",
                            relative,
                        )
                        refs.append(
                            self._multiply_color(child_path, f"paint_color_{slot}", tint, paint)
                        )
                    drawable_id = _draw_id(child_path)
                    self.drawables.append(
                        AffineDrawable(
                            drawable_id,
                            "text",
                            world,
                            alpha,
                            local_space.id,
                            reference.layout.width,
                            reference.layout.height,
                            window,
                            child_path,
                            paint_refs=tuple(ref for ref in refs if ref is not None),
                            text_run=reference.run,
                        )
                    )
                    self.reference_sources[reference.source_sha256] = reference.source_json
                    self.reference_bindings.append(
                        {"drawable_id": drawable_id, "source_sha256": reference.source_sha256}
                    )
                continue
            if type(item) is Text:
                prepared = self._prepare_text(item, child_path, stretch)
                asset = prepared.asset
                if not self.native_text_dims:
                    local_space, world = self._center_map(
                        child_path, local_space, world, prepared.center
                    )
            color_ref = None
            if self.compositing:
                if isinstance(item, Rect):
                    paint_spec = item.fill
                elif isinstance(item, (Text, Path)) and item.ink is not None:
                    paint_spec = item.ink
                else:
                    paint_spec = srgb("#ffffff")
                paint_ref = self._source_property(
                    item,
                    child_path,
                    key,
                    node_source,
                    placed,
                    shift,
                    "fill" if isinstance(item, Rect) else "ink",
                    paint_spec,
                    "color",
                    relative,
                )
                color_ref = self._multiply_color(child_path, "paint_color", tint, paint_ref)
            if window[0] < window[1]:
                if type(item) is Text:
                    text_source = json.loads(prepared.source_json)
                    text_source["drawable_id"] = _draw_id(child_path)
                    self.text_sources.append(
                        json.dumps(
                            text_source,
                            sort_keys=True,
                            ensure_ascii=False,
                            separators=(",", ":"),
                            allow_nan=False,
                        )
                    )
                self.drawables.append(
                    AffineDrawable(
                        _draw_id(child_path),
                        "image" if type(item) in (Image, Path, Text) else "rect",
                        world,
                        alpha,
                        local_space.id,
                        (
                            prepared.width
                            if not self.native_text_dims
                            else prepared.asset.pixel_width * 9 / 8
                        )
                        if isinstance(item, Text)
                        else item.width,
                        (
                            prepared.height
                            if not self.native_text_dims
                            else prepared.asset.pixel_height * 9 / 8
                        )
                        if isinstance(item, Text)
                        else item.height,
                        window,
                        child_path,
                        cast("str", item.fill)
                        if isinstance(item, Rect) and not self.compositing
                        else None,
                        asset,
                        color_ref,
                    )
                )

    def build(self: Self) -> DrawScene:
        pending: list[tuple[tuple[SceneNode, ...], int]] = [(self.scene.items, 0)]
        count = 0
        while pending:
            items, depth = pending.pop()
            if depth > MAX_CLIP_DEPTH:
                raise ValueError("Clip/group nesting exceeds 16 ancestors")
            count += len(items)
            if count > MAX_AUTHOR_NODES:
                raise ValueError("Scene expansion exceeds 1024 authored nodes")
            for node in items:
                if isinstance(node, PlacedClip):
                    pending.append((node.clip.nodes, depth + 1))
                elif isinstance(node, Group):
                    pending.append((node.nodes, depth + 1))
        self.walk(self.scene.items)
        profile = self.scene.compositing_profile
        program = EvaluationProgram(
            _id(self.scene.id, "program"),
            domains=tuple(self.domains.values()),
            curves=tuple(self.curves.values()),
            views=tuple(self.views.values()),
            placements=tuple(self.placements.values()),
            bindings=tuple(self.bindings),
            spaces=tuple(self.spaces.values()),
            signals=tuple(self.signals),
        )
        windows = [cast("tuple[Fraction, Fraction]", r.exact_window) for r in self.drawables]
        start = min((w[0] for w in windows), default=Fraction(0))
        end = max((w[1] for w in windows), default=Fraction(0))
        try:
            return DrawScene(
                program,
                self.scene.id,
                self.scene.name if self.scene.name is not None else self.scene.id[:256],
                self.space,
                self.scene.canvas.width,
                self.scene.canvas.height,
                start,
                end,
                tuple(self.drawables),
                version=5 if self.reference_bindings else (4 if self.compositing else 3),
                reference_sources={
                    "version": 1,
                    "sources": self.reference_sources,
                    "bindings": self.reference_bindings,
                }
                if self.reference_bindings
                else None,
                text_sources=tuple(self.text_sources),
                path_sources=tuple(self.path_sources),
                composition=Composition(profile, tuple(p for p in self.passes if p is not None))
                if profile is not None
                else None,
            )
        except DocumentConflict as error:
            label = self.curve_labels.get(error.curve_id)
            if label is None:
                raise
            raise ValueError(_conflict_text(label, error.conflict)) from error
