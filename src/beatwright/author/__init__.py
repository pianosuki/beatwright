"""Write music-synchronized scenes with immutable Python values."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from fractions import Fraction
from typing import Self

from beatwright.author.context import BuildContext, Cue
from beatwright.model.animation import _LOCAL_MS as _LOCAL_MS
from beatwright.model.animation import (
    AuthorInstant as AuthorInstant,
)
from beatwright.model.animation import Curve as Curve
from beatwright.model.animation import Number as Number
from beatwright.model.animation import PropertyValue as PropertyValue
from beatwright.model.animation import Step as Step
from beatwright.model.animation import Transform as Transform
from beatwright.model.animation import Tween as Tween
from beatwright.model.animation import VectorInput as VectorInput
from beatwright.model.animation import _check_curve as _check_curve
from beatwright.model.animation import _check_paint as _check_paint
from beatwright.model.animation import _normalize as _normalize
from beatwright.model.animation import _same_scope as _same_scope
from beatwright.model.animation import _scope as _scope
from beatwright.model.animation import _signature as _signature
from beatwright.model.animation import _time as _time
from beatwright.model.animation import _value as _value
from beatwright.model.animation import srgb as srgb
from beatwright.model.authoring import MAX_AUTHOR_NODES as MAX_AUTHOR_NODES
from beatwright.model.authoring import MAX_CLIP_DEPTH as MAX_CLIP_DEPTH
from beatwright.model.authoring import MAX_TIMELINE_ITEMS as MAX_TIMELINE_ITEMS
from beatwright.model.authoring import Canvas as Canvas
from beatwright.model.authoring import Clip as Clip
from beatwright.model.authoring import Fidelity as Fidelity
from beatwright.model.authoring import Group as Group
from beatwright.model.authoring import Image as Image
from beatwright.model.authoring import Isolation as Isolation
from beatwright.model.authoring import Path as Path
from beatwright.model.authoring import PlacedClip as PlacedClip
from beatwright.model.authoring import Rect as Rect
from beatwright.model.authoring import ReferenceText as ReferenceText
from beatwright.model.authoring import SceneNode as SceneNode
from beatwright.model.authoring import SceneRecord as SceneRecord
from beatwright.model.authoring import Text as Text
from beatwright.model.authoring import TextSpan as TextSpan
from beatwright.model.authoring import Timeline as Timeline
from beatwright.model.authoring import _check_items as _check_items
from beatwright.model.authoring import _check_opacity as _check_opacity
from beatwright.model.authoring import _check_property_scopes as _check_property_scopes
from beatwright.model.authoring import _CommandPair as _CommandPair
from beatwright.model.authoring import _draw_id as _draw_id
from beatwright.model.authoring import _id as _id
from beatwright.model.authoring import _needs_composition as _needs_composition
from beatwright.model.authoring import _ordered as _ordered
from beatwright.model.authoring import walk_path_geometries as walk_path_geometries
from beatwright.model.composition import ENCODED_PROFILE, CanvasRect, Composition
from beatwright.model.context import DataValue as DataValue
from beatwright.model.curves import Color, ColorSpace, Ease, SourceSpan, deg, rad
from beatwright.model.ir.curves import identifier
from beatwright.model.temporal import Duration, Instant, LocalInstant, at_ms, ms
from beatwright.model.text import (
    _SHA256_REF as _SHA256_REF,
)
from beatwright.model.text import (
    PreparedText as PreparedText,
)
from beatwright.model.text import (
    TextRequest as TextRequest,
)
from beatwright.model.text import (
    _TextFields as _TextFields,
)
from beatwright.render.geometry import PathGeometry as PathGeometry
from beatwright.render.reference_text import (
    PreparedReferenceText as PreparedReferenceText,
)
from beatwright.render.reference_text import ReferenceTextRequest as ReferenceTextRequest
from beatwright.render.scene import DrawScene, ImageAsset
from beatwright.render.text_density import TextRasterTarget as TextRasterTarget
from beatwright.render.text_density import TextSampling as TextSampling

SRGB_COMPOSITION = ENCODED_PROFILE


def lms(value: int | str | Fraction) -> LocalInstant:
    """Return elapsed milliseconds relative to the start of a placed clip."""
    return _LOCAL_MS.at(value)


def tween(
    start: AuthorInstant,
    end: AuthorInstant,
    from_value: PropertyValue,
    to_value: PropertyValue,
    ease: Ease = Ease.LINEAR,
    *,
    source: SourceSpan | None = None,
) -> Tween:
    """Interpolate between two values on the project clock or a clip clock."""
    return Tween(start, end, from_value, to_value, ease, source)


def step(at: AuthorInstant, value: PropertyValue, *, source: SourceSpan | None = None) -> Step:
    """Set a property's value at a single global or clip-local instant."""
    return Step(at, value, source)


def curve(default: PropertyValue, segments: tuple[Tween | Step, ...] = ()) -> Curve:
    """Combine a default value with segments of the same type."""
    return Curve(default, segments)


@dataclass(frozen=True, slots=True)
class Scene(SceneRecord):
    """A canvas and ordered visual nodes on the project's global clock."""

    id: str
    canvas: Canvas
    items: tuple[SceneNode, ...]
    name: str | None = None
    compositing_profile: str | None = None

    def __post_init__(self: Self) -> None:
        identifier(self.id)
        if type(self.canvas) is not Canvas:
            raise TypeError("Scene canvas requires Canvas")
        items = tuple(self.items)
        _check_items(items, "global", "Scene")
        if self.name is not None and (
            type(self.name) is not str or not self.name.strip() or len(self.name) > 256
        ):
            raise ValueError("Scene name requires nonempty text up to 256 characters")
        object.__setattr__(self, "items", items)
        if self.compositing_profile is not None:
            Composition(self.compositing_profile)
        elif _needs_composition(items):
            raise ValueError(
                "Paint, tint and isolated passes require an explicit Scene compositing_profile"
            )

    def lower(
        self: Self,
        *,
        asset_resolver: Callable[[str], ImageAsset] | None = None,
        text_resolver: Callable[[TextRequest], PreparedText] | None = None,
        raster_target: TextRasterTarget | None = None,
        reference_resolver: Callable[[ReferenceTextRequest], PreparedReferenceText] | None = None,
        path_resolver: Callable[[PathGeometry], str] | None = None,
        native_text_dims: bool = False,
    ) -> DrawScene:
        """Compile the scene, resolving assets and shaping text for the selected target."""
        from beatwright.compiler.contracts import lower_scene

        if type(native_text_dims) is not bool:
            raise TypeError("native_text_dims requires bool")
        if raster_target is not None and (
            type(raster_target) is not TextRasterTarget
            or (raster_target.canvas_width, raster_target.canvas_height)
            != (self.canvas.width, self.canvas.height)
        ):
            raise ValueError("Text raster target must match the scene canvas")
        return lower_scene(
            self,
            asset_resolver=asset_resolver,
            text_resolver=text_resolver,
            raster_target=raster_target,
            reference_resolver=reference_resolver,
            path_resolver=path_resolver,
            native_text_dims=native_text_dims,
        )


__all__ = [
    "MAX_AUTHOR_NODES",
    "MAX_CLIP_DEPTH",
    "MAX_TIMELINE_ITEMS",
    "SRGB_COMPOSITION",
    "AuthorInstant",
    "BuildContext",
    "Canvas",
    "CanvasRect",
    "Clip",
    "Color",
    "ColorSpace",
    "Cue",
    "Curve",
    "DataValue",
    "DrawScene",
    "Duration",
    "Ease",
    "Fidelity",
    "Group",
    "Image",
    "ImageAsset",
    "Instant",
    "Isolation",
    "LocalInstant",
    "Number",
    "Path",
    "PathGeometry",
    "PlacedClip",
    "PreparedReferenceText",
    "PreparedText",
    "PropertyValue",
    "Rect",
    "ReferenceText",
    "ReferenceTextRequest",
    "Scene",
    "SceneNode",
    "SourceSpan",
    "Step",
    "Text",
    "TextRasterTarget",
    "TextRequest",
    "TextSampling",
    "TextSpan",
    "Timeline",
    "Transform",
    "Tween",
    "VectorInput",
    "at_ms",
    "curve",
    "deg",
    "lms",
    "ms",
    "rad",
    "srgb",
    "step",
    "tween",
]


def authored_path_geometries(scene: Scene) -> Iterator[PathGeometry]:
    """Walk a scene and its placed clips to collect path geometry before capture."""
    if type(scene) is not Scene:
        return
    yield from walk_path_geometries(scene.items)
