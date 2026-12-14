"""Compiled draw scene construction over the shared scene records."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Self, cast

from beatwright.model import JsonObject
from beatwright.model.affine import Space
from beatwright.model.composition import (
    Composition,
    composition_roots,
    surface_admission,
    validate_composition,
)
from beatwright.model.ir.curves import identifier
from beatwright.model.ir.kernel_fixture import lower_fixture_with_identity
from beatwright.model.ir.signals import EvaluationProgram, Kind, PreparedProgram
from beatwright.model.scene import (
    _ASSET_REF as _ASSET_REF,
)
from beatwright.model.scene import (
    _HEX as _HEX,
)
from beatwright.model.scene import (
    _SHA as _SHA,
)
from beatwright.model.scene import (
    FORMAT as FORMAT,
)
from beatwright.model.scene import (
    MAX_DRAWABLES as MAX_DRAWABLES,
)
from beatwright.model.scene import (
    MAX_PLAN_BYTES as MAX_PLAN_BYTES,
)
from beatwright.model.scene import (
    VERSION as VERSION,
)
from beatwright.model.scene import (
    VERSION_WITH_AFFINE_DRAWABLES as VERSION_WITH_AFFINE_DRAWABLES,
)
from beatwright.model.scene import (
    VERSION_WITH_COMPOSITION as VERSION_WITH_COMPOSITION,
)
from beatwright.model.scene import (
    VERSION_WITH_DRAWABLE_WINDOWS as VERSION_WITH_DRAWABLE_WINDOWS,
)
from beatwright.model.scene import (
    VERSION_WITH_TEXT_RUNS as VERSION_WITH_TEXT_RUNS,
)
from beatwright.model.scene import (
    AffineDrawable as AffineDrawable,
)
from beatwright.model.scene import (
    DrawSceneError as DrawSceneError,
)
from beatwright.model.scene import (
    ImageAsset as ImageAsset,
)
from beatwright.model.scene import (
    Rect as Rect,
)
from beatwright.model.scene import (
    ValidatedDrawScene as ValidatedDrawScene,
)
from beatwright.model.scene import (
    _canonical as _canonical,
)
from beatwright.model.scene import (
    _drawable_refs as _drawable_refs,
)
from beatwright.model.scene import (
    _exact as _exact,
)
from beatwright.model.scene import (
    _positive_number as _positive_number,
)
from beatwright.model.scene import (
    _rational as _rational,
)
from beatwright.model.scene import (
    _reject_json_constant as _reject_json_constant,
)
from beatwright.model.scene import (
    _sha as _sha,
)
from beatwright.model.scene import (
    _source_draw_id as _source_draw_id,
)
from beatwright.model.scene import (
    _strict_json as _strict_json,
)
from beatwright.model.scene import (
    drawable_bindings as drawable_bindings,
)


def _drawable_data(drawable: Rect | AffineDrawable, version: int) -> dict[str, object]:
    if version in (VERSION_WITH_AFFINE_DRAWABLES, VERSION_WITH_COMPOSITION, VERSION_WITH_TEXT_RUNS):
        assert type(drawable) is AffineDrawable
        window = cast("tuple[Fraction, Fraction]", drawable.exact_window)
        row = {
            "id": drawable.id,
            "kind": drawable.kind,
            "map_ref": drawable.map_ref.id,
            "opacity_ref": drawable.opacity_ref.id,
            "local_space": drawable.local_space,
            "width": drawable.width,
            "height": drawable.height,
            "exact_window": {
                "start": _rational(window[0]),
                "end": _rational(window[1]),
            },
            "source_path": list(drawable.source_path),
        }
        if version >= VERSION_WITH_COMPOSITION and drawable.kind != "text":
            assert drawable.color_ref is not None
            row["color_ref"] = drawable.color_ref.id
        if drawable.kind == "text":
            row["text_run"] = drawable.text_run.to_dict()
            row["paint_refs"] = [ref.id for ref in drawable.paint_refs]
        if drawable.kind == "rect":
            if version < VERSION_WITH_COMPOSITION:
                row["fill"] = drawable.fill
        elif drawable.kind == "image":
            assert drawable.asset is not None
            row["asset"] = {
                "source_ref": drawable.asset.source_ref,
                "capture_sha256": drawable.asset.capture_sha256,
                "pixel_width": drawable.asset.pixel_width,
                "pixel_height": drawable.asset.pixel_height,
            }
        return row
    assert type(drawable) is Rect
    row = {
        "id": drawable.id,
        "kind": "rect",
        "center_ref": drawable.center_ref.id,
        "opacity_ref": drawable.opacity_ref.id,
        "width": drawable.width,
        "height": drawable.height,
        "fill": drawable.fill,
    }
    if version == VERSION_WITH_DRAWABLE_WINDOWS:
        rect_window = cast("tuple[Fraction, Fraction]", drawable.exact_window)
        row["exact_window"] = {
            "start": _rational(rect_window[0]),
            "end": _rational(rect_window[1]),
        }
    return row


@dataclass(frozen=True, slots=True)
class DrawScene:
    """A compiled scene with its evaluator plan and drawable bindings."""

    program: EvaluationProgram
    id: str
    name: str
    canvas: Space
    canvas_width: int
    canvas_height: int
    start_ms: Fraction | int | str | float
    end_ms: Fraction | int | str | float
    rects: tuple[Rect | AffineDrawable, ...]
    version: int = VERSION
    text_sources: tuple[str, ...] = ()
    composition: Composition | None = None
    reference_sources: dict[str, object] | None = None
    path_sources: tuple[str, ...] = ()
    _plan: str = field(init=False, repr=False)
    _snapshot: str = field(init=False, repr=False)

    def __post_init__(self: Self) -> None:
        if type(self.program) is not EvaluationProgram:
            raise DrawSceneError("DrawScene requires an EvaluationProgram")
        identifier(self.id)
        if type(self.name) is not str or not self.name.strip() or len(self.name) > 256:
            raise DrawSceneError("Scene name requires nonempty text up to 256 characters")
        if type(self.canvas) is not Space or self.canvas not in self.program.spaces:
            raise DrawSceneError("Scene canvas must be a declared program space")
        for name in ("canvas_width", "canvas_height"):
            value = getattr(self, name)
            if type(value) is not int or not 1 <= value <= 16_384:
                raise DrawSceneError(f"{name} must be an integer in [1, 16384]")
        start = _exact(self.start_ms, "Scene start")
        end = _exact(self.end_ms, "Scene end")
        if type(self.version) is not int or self.version not in (
            VERSION,
            VERSION_WITH_DRAWABLE_WINDOWS,
            VERSION_WITH_AFFINE_DRAWABLES,
            VERSION_WITH_COMPOSITION,
            VERSION_WITH_TEXT_RUNS,
        ):
            raise DrawSceneError("Unsupported draw scene version")
        object.__setattr__(self, "start_ms", start)
        object.__setattr__(self, "end_ms", end)
        rects = tuple(self.rects)
        expected_type = AffineDrawable if self.version >= VERSION_WITH_AFFINE_DRAWABLES else Rect
        if len(rects) > MAX_DRAWABLES or any(type(rect) is not expected_type for rect in rects):
            raise DrawSceneError("Scene supports at most 64 version-compatible drawables")
        if len({rect.id for rect in rects}) != len(rects):
            raise DrawSceneError("Scene drawable IDs must be unique")
        if self.version == VERSION:
            if start >= end:
                raise DrawSceneError("Scene window must have positive duration")
            if any(rect.exact_window is not None for rect in rects):
                raise DrawSceneError("Draw scene v1 cannot contain drawable exact windows")
        else:
            if any(rect.exact_window is None for rect in rects):
                raise DrawSceneError("Draw scene v2 requires every drawable exact window")
            windows = [cast("tuple[Fraction, Fraction]", rect.exact_window) for rect in rects]
            expected = (
                (min(w[0] for w in windows), max(w[1] for w in windows))
                if windows
                else (Fraction(0), Fraction(0))
            )
            if (start, end) != expected:
                raise DrawSceneError("Scene window must match drawable envelope")
        if self.version >= VERSION_WITH_COMPOSITION:
            if type(self.composition) is not Composition or any(
                isinstance(r, AffineDrawable) and r.kind != "text" and r.color_ref is None
                for r in rects
            ):
                raise DrawSceneError("Draw v4 requires explicit composition and drawable colors")
            validate_composition(
                self.composition.to_dict(), [_drawable_data(r, self.version) for r in rects]
            )
            surface_admission(self.canvas_width, self.canvas_height, self.composition.passes)
        elif self.composition is not None or any(
            type(r) is AffineDrawable and r.color_ref is not None for r in rects
        ):
            raise DrawSceneError("Composition requires draw scene v4")
        if self.version == VERSION_WITH_TEXT_RUNS and not any(
            getattr(r, "kind", None) == "text" for r in rects
        ):
            raise DrawSceneError("Draw scene v5 requires a text run")
        if self.reference_sources is not None and self.version != VERSION_WITH_TEXT_RUNS:
            raise DrawSceneError("Reference sources require draw scene v5")
        if self.version != VERSION_WITH_TEXT_RUNS and any(
            getattr(r, "kind", None) == "text" for r in rects
        ):
            raise DrawSceneError("Text runs require draw scene v5")
        object.__setattr__(self, "rects", rects)
        prepared = self.program.prepare()
        _validate_bindings(prepared, self.canvas.id, rects)
        if self.composition is not None:
            for p in self.composition.passes:
                if (
                    prepared.types.get(p.opacity_ref.id) is None
                    or prepared.types[p.opacity_ref.id].kind is not Kind.SCALAR
                ):
                    raise DrawSceneError("Pass opacity requires scalar root")
                q = prepared.queries[p.opacity_ref.id]
                if q is not None and q.local_domain is not None:
                    raise DrawSceneError("Pass opacity requires global query")
        plan, author_sha = lower_fixture_with_identity(prepared)
        if len(plan.encode("utf-8")) > MAX_PLAN_BYTES:
            raise DrawSceneError("Scene plan exceeds 8 MiB experimental limit")
        object.__setattr__(self, "_plan", plan)
        plan_sha = _sha(plan.encode("utf-8"))
        data: JsonObject = {
            "format": FORMAT,
            "version": self.version,
            "id": self.id,
            "name": self.name,
            "start_ms": float(start),
            "end_ms": float(end),
            "exact_window": {"start": _rational(start), "end": _rational(end)},
            "canvas": {
                "width": self.canvas_width,
                "height": self.canvas_height,
                "space": self.canvas.id,
            },
            "plan": plan,
            "author_sha256": author_sha,
            "plan_sha256": plan_sha,
            "drawables": [_drawable_data(rect, self.version) for rect in rects],
            "outputs": list(composition_roots(rects, self.composition.passes))
            if self.composition is not None
            else list(dict.fromkeys(ref.id for rect in rects for ref in _drawable_refs(rect))),
        }
        if self.composition is not None:
            data["composition"] = self.composition.to_dict()
        data["manifest"] = _canonical({key: value for key, value in data.items() if key != "plan"})
        data["digest"] = _sha(data["manifest"].encode("utf-8"))
        sources = tuple(self.text_sources)
        if sources:
            from beatwright.render.text import validate_text_sources

            sidecar = {"version": 1, "records": [_strict_json(source) for source in sources]}
            validate_text_sources(sidecar, data["drawables"])
            data["text_sources"] = sidecar
        path_sources = tuple(self.path_sources)
        if path_sources:
            from beatwright.render.paths import validate_path_sources

            sidecar = {"version": 1, "records": [_strict_json(source) for source in path_sources]}
            validate_path_sources(sidecar, data["drawables"], data.get("text_sources"))
            data["path_sources"] = sidecar
        if self.reference_sources is not None:
            from beatwright.render.reference_sources import validate_reference_sources

            data["reference_sources"] = validate_reference_sources(
                self.reference_sources, data["drawables"]
            )
        elif any(r.kind == "text" for r in rects if type(r) is AffineDrawable):
            raise DrawSceneError("Text rows require reference sources")
        object.__setattr__(self, "text_sources", sources)
        object.__setattr__(self, "path_sources", path_sources)
        object.__setattr__(self, "_snapshot", _canonical(data))

    def dumps(self: Self) -> str:
        """Return the canonical scene snapshot as JSON."""
        return self._snapshot

    def to_dict(self: Self) -> JsonObject:
        """Decode a fresh copy of the scene snapshot."""
        return cast(JsonObject, json.loads(self._snapshot))

    @property
    def digest(self: Self) -> str:
        """Return the content digest recorded in the scene snapshot."""
        return cast("str", json.loads(self._snapshot)["digest"])

    @property
    def plan(self: Self) -> str:
        """Return the canonical JSON plan consumed by the evaluator."""
        return self._plan

    @property
    def output_ids(self: Self) -> tuple[str, ...]:
        """List evaluator outputs in drawable and compositing order."""
        return (
            composition_roots(self.rects, self.composition.passes)
            if self.composition is not None
            else tuple(dict.fromkeys(ref.id for rect in self.rects for ref in _drawable_refs(rect)))
        )


def _validate_bindings(
    program: PreparedProgram, canvas_space: str, rects: tuple[Rect | AffineDrawable, ...]
) -> None:
    for rect in rects:
        if isinstance(rect, AffineDrawable):
            expected_map = program.types.get(rect.map_ref.id)
            if expected_map is None or (
                expected_map.kind is not Kind.MAP
                or expected_map.source != rect.local_space
                or expected_map.destination != canvas_space
            ):
                raise DrawSceneError(f"Drawable {rect.id!r} map requires local-to-canvas type")
            actual_alpha = program.types.get(rect.opacity_ref.id)
            if actual_alpha is None or actual_alpha.kind is not Kind.SCALAR:
                raise DrawSceneError(f"Drawable {rect.id!r} opacity requires scalar type")
            for color_ref in (ref for ref, kind in drawable_bindings(rect) if kind == "color"):
                from beatwright.model.curves import ColorSpace

                color_type = program.types.get(color_ref.id)
                if (
                    color_type is None
                    or color_type.kind is not Kind.COLOR
                    or color_type.color_space is not ColorSpace.ENCODED_SRGB
                ):
                    raise DrawSceneError("Composition colors require encoded-sRGB roots")
            for ref in _drawable_refs(rect):
                query = program.queries[ref.id]
                if query is not None and query.local_domain is not None:
                    raise DrawSceneError(f"Drawable {rect.id!r} requires global query roots")
            continue
        for ref, expected, label in (
            (rect.center_ref, Kind.POINT, "center"),
            (rect.opacity_ref, Kind.SCALAR, "opacity"),
        ):
            actual = program.types.get(ref.id)
            if actual is None:
                raise DrawSceneError(
                    f"Rect {rect.id!r} {label} references unknown signal {ref.id!r}"
                )
            if actual.kind is not expected or (
                expected is Kind.POINT and actual.source != canvas_space
            ):
                raise DrawSceneError(
                    f"Rect {rect.id!r} {label} requires {expected.value} in canvas space"
                )
            query = program.queries[ref.id]
            if query is not None and query.local_domain is not None:
                raise DrawSceneError(f"Rect {rect.id!r} {label} cannot use a local-only query")
