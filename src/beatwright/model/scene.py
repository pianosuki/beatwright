"""Draw scene records shared by authors, the compiler, the renderer and the runtime."""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Iterator
from dataclasses import dataclass
from fractions import Fraction
from typing import Any, Self, cast

from beatwright.model import JsonObject
from beatwright.model.affine import Space
from beatwright.model.composition import Composition, composition_roots
from beatwright.model.ir.curves import identifier
from beatwright.model.ir.signals import Ref

MAX_PLAN_BYTES = 8 * 1024 * 1024

FORMAT = "beatwright.draw_scene"
VERSION = 1
VERSION_WITH_DRAWABLE_WINDOWS = 2
VERSION_WITH_AFFINE_DRAWABLES = 3
VERSION_WITH_COMPOSITION = 4
VERSION_WITH_TEXT_RUNS = 5
MAX_DRAWABLES = 64


_HEX = re.compile(r"#[0-9a-f]{6}\Z")
_SHA = re.compile(r"[0-9a-f]{64}\Z")
_ASSET_REF = re.compile(r"sha256:[0-9a-f]{64}\Z")


class DrawSceneError(ValueError):
    """The experimental draw contract rejected a scene or sampled frame."""


def _source_draw_id(path: tuple[str, ...]) -> str:
    encoded = "a" + "".join(
        f"_{len(part.encode('utf-8'))}_{part.encode('utf-8').hex()}" for part in path
    )
    if len(path) == 1:
        return path[0] if not path[0].startswith("@bw/") else "@bw/global/" + encoded
    return "@bw/instance/" + encoded


def _canonical(value: object) -> str:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def _reject_json_constant(value: str) -> None:
    raise DrawSceneError(f"Nonfinite JSON number {value!r}")


def _strict_json(payload: str | bytes) -> object:
    def unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result = {}
        for key, value in pairs:
            if key in result:
                raise DrawSceneError(f"Duplicate JSON field {key!r}")
            result[key] = value
        return result

    return json.loads(payload, object_pairs_hook=unique, parse_constant=_reject_json_constant)


def _sha(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _exact(value: object, label: str) -> Fraction:
    if type(value) is float:
        if not math.isfinite(value):
            raise DrawSceneError(f"{label} must be finite")
        return Fraction.from_float(value)
    if isinstance(value, bool) or not isinstance(value, (int, str, Fraction)):
        raise DrawSceneError(f"{label} requires an exact number or finite float")
    try:
        result = Fraction(value)
    except (ValueError, ZeroDivisionError) as error:
        raise DrawSceneError(f"{label} requires a finite rational") from error
    if max(result.numerator.bit_length(), result.denominator.bit_length()) > 4096:
        raise DrawSceneError(f"{label} exceeds exact query limit")
    return result


def _positive_number(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise DrawSceneError(f"{label} must be finite and positive")
    if not math.isfinite(value) or value <= 0:
        raise DrawSceneError(f"{label} must be finite and positive")
    return float(value)


@dataclass(frozen=True, slots=True)
class Rect:
    """A rectangle with signal-driven position and opacity."""

    id: str
    center_ref: Ref
    opacity_ref: Ref
    width: float
    height: float
    fill: str
    exact_window: tuple[Fraction | int | str | float, Fraction | int | str | float] | None = None

    def __post_init__(self: Self) -> None:
        identifier(self.id)
        if type(self.center_ref) is not Ref or type(self.opacity_ref) is not Ref:
            raise DrawSceneError("Rect bindings require Ref records")
        object.__setattr__(self, "width", _positive_number(self.width, "Rect width"))
        object.__setattr__(self, "height", _positive_number(self.height, "Rect height"))
        if type(self.fill) is not str or _HEX.fullmatch(self.fill) is None:
            raise DrawSceneError("Rect fill requires lowercase #rrggbb")
        if self.exact_window is not None:
            if type(self.exact_window) is not tuple or len(self.exact_window) != 2:
                raise DrawSceneError("Rect exact window requires a start/end tuple")
            start = _exact(self.exact_window[0], "Rect start")
            end = _exact(self.exact_window[1], "Rect end")
            if start >= end:
                raise DrawSceneError("Rect window must have positive duration")
            object.__setattr__(self, "exact_window", (start, end))


@dataclass(frozen=True, slots=True)
class ImageAsset:
    """The content reference, hash, and decoded dimensions of a captured image."""

    source_ref: str
    capture_sha256: str
    pixel_width: int
    pixel_height: int

    def __post_init__(self: Self) -> None:
        if type(self.source_ref) is not str or _ASSET_REF.fullmatch(self.source_ref) is None:
            raise DrawSceneError("Image source_ref requires sha256:<lowercase digest>")
        if type(self.capture_sha256) is not str or _SHA.fullmatch(self.capture_sha256) is None:
            raise DrawSceneError("Image capture_sha256 requires a lowercase digest")
        for name in ("pixel_width", "pixel_height"):
            value = getattr(self, name)
            if type(value) is not int or not 1 <= value <= 16_384:
                raise DrawSceneError(f"Image {name} must be an integer in [1, 16384]")
        if self.pixel_width * self.pixel_height > 4 * 1024 * 1024:
            raise DrawSceneError("Image exceeds 4 Mi pixel decoded limit")


@dataclass(frozen=True, slots=True)
class AffineDrawable:
    """A drawable whose transform maps its local geometry to the canvas."""

    id: str
    kind: str
    map_ref: Ref
    opacity_ref: Ref
    local_space: str
    width: float
    height: float
    exact_window: tuple[Fraction | int | str | float, Fraction | int | str | float]
    source_path: tuple[str, ...]
    fill: str | None = None
    asset: ImageAsset | None = None
    color_ref: Ref | None = None
    text_run: Any = None
    paint_refs: tuple[Ref, ...] = ()

    def __post_init__(self: Self) -> None:
        identifier(self.id)
        if self.kind not in ("rect", "image", "text"):
            raise DrawSceneError("Affine drawable kind must be rect, image or text")
        if type(self.map_ref) is not Ref or type(self.opacity_ref) is not Ref:
            raise DrawSceneError("Affine drawable bindings require Ref records")
        identifier(self.local_space)
        object.__setattr__(self, "width", _positive_number(self.width, "Drawable width"))
        object.__setattr__(self, "height", _positive_number(self.height, "Drawable height"))
        if type(self.exact_window) is not tuple or len(self.exact_window) != 2:
            raise DrawSceneError("Affine drawable requires exact window")
        start, end = (_exact(v, "Drawable window") for v in self.exact_window)
        if start >= end:
            raise DrawSceneError("Affine drawable window must have positive duration")
        object.__setattr__(self, "exact_window", (start, end))
        path = tuple(self.source_path)
        if not path or any(type(part) is not str for part in path):
            raise DrawSceneError("Affine drawable requires a source path")
        for part in path:
            identifier(part)
        object.__setattr__(self, "source_path", path)
        if self.id != _source_draw_id(path):
            raise DrawSceneError("Affine drawable ID disagrees with source path")
        if self.color_ref is not None and type(self.color_ref) is not Ref:
            raise DrawSceneError("Drawable color requires Ref")
        from beatwright.model.text_runs import TextRun

        if type(self.paint_refs) is not tuple or any(
            type(ref) is not Ref for ref in self.paint_refs
        ):
            raise DrawSceneError("Text paint_refs require a tuple of Ref records")
        if self.kind == "text":
            if (
                type(self.text_run) is not TextRun
                or self.fill is not None
                or self.asset is not None
                or self.color_ref is not None
                or len(self.paint_refs) != len(self.text_run.active_slots)
            ):
                raise DrawSceneError("Text requires a TextRun and dense paint refs")
        elif self.text_run is not None or self.paint_refs:
            raise DrawSceneError("Only text drawables may carry a TextRun or paint refs")
        elif self.kind == "rect":
            if self.color_ref is not None:
                if self.fill is not None or self.asset is not None:
                    raise DrawSceneError(
                        "A painted rect requires color_ref and forbids fill and asset"
                    )
            elif (
                type(self.fill) is not str
                or _HEX.fullmatch(self.fill) is None
                or self.asset is not None
            ):
                raise DrawSceneError("Affine rect requires fill and no asset")
        elif type(self.asset) is not ImageAsset or self.fill is not None:
            raise DrawSceneError("Affine image requires ImageAsset and no fill")


def drawable_bindings(drawable: Rect | AffineDrawable) -> Iterator[tuple[Ref, str]]:
    """Yield ordered, typed evaluator bindings for one drawable."""
    if isinstance(drawable, AffineDrawable):
        yield drawable.map_ref, "map"
        yield drawable.opacity_ref, "scalar"
        if drawable.color_ref is not None:
            yield drawable.color_ref, "color"
        for ref in drawable.paint_refs:
            yield ref, "color"
    else:
        yield drawable.center_ref, "point"
        yield drawable.opacity_ref, "scalar"


def _drawable_refs(drawable: Rect | AffineDrawable) -> tuple[Ref, ...]:
    return tuple(ref for ref, _ in drawable_bindings(drawable))


@dataclass(frozen=True, slots=True)
class ValidatedDrawScene:
    """Immutable admitted wire snapshot, independent of an author process."""

    raw: str
    id: str
    name: str
    canvas: Space
    canvas_width: int
    canvas_height: int
    start_ms: Fraction
    end_ms: Fraction
    rects: tuple[Rect | AffineDrawable, ...]
    plan: str
    author_sha256: str
    plan_sha256: str
    digest: str
    version: int = VERSION
    composition: Composition | None = None

    def dumps(self: Self) -> str:
        """Return the verified canonical scene JSON."""
        return self.raw

    def to_dict(self: Self) -> JsonObject:
        """Decode a fresh copy of the verified snapshot."""
        return cast(JsonObject, json.loads(self.raw))

    @property
    def output_ids(self: Self) -> tuple[str, ...]:
        """List the evaluator outputs required by the verified drawables."""
        return (
            composition_roots(self.rects, self.composition.passes)
            if self.composition is not None
            else tuple(dict.fromkeys(ref.id for rect in self.rects for ref in _drawable_refs(rect)))
        )


def _rational(value: Fraction) -> dict[str, str]:
    return {"numerator": str(value.numerator), "denominator": str(value.denominator)}
