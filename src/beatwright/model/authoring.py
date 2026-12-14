"""Immutable records for authoring scenes."""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from typing import Literal, Self, cast

from beatwright.model.animation import (
    AuthorInstant,
    Curve,
    Number,
    Step,
    Transform,
    Tween,
    _as_curve,
    _check_curve,
    _check_paint,
    _same_scope,
    _scope,
    _time,
    _value,
)
from beatwright.model.composition import CanvasRect
from beatwright.model.curves import Color
from beatwright.model.curves.values import number
from beatwright.model.geometry import PathCommand, PathGeometry, PathPoints
from beatwright.model.ir.curves import identifier
from beatwright.model.temporal import Duration, Instant, LocalInstant, Unit
from beatwright.model.text import TextRequest


class SceneRecord:
    """Base class for the authoring root that compilation accepts."""


type SceneNode = Rect | Image | Path | Text | Group | PlacedClip
type _CommandPair = tuple[str, PathPoints]


def _check_pooled_opacity(
    label: str,
    identifier: str | None,
    windows: tuple[tuple[AuthorInstant, AuthorInstant], ...],
    opacity: object,
) -> None:
    """Require an opacity curve segment to stay inside one pooled window.

    The compiler can apply visibility steps exactly when each segment stays inside one window.
    """
    if not windows or type(opacity) is not Curve:
        return
    bounds = [(_time(window[0], "window"), _time(window[1], "window")) for window in windows]
    for segment in opacity.segments:
        start = _time(segment.start if isinstance(segment, Tween) else segment.at, "Segment")
        end = _time(segment.end if isinstance(segment, Tween) else segment.at, "Segment")
        for first, last in bounds:
            if first <= start and end <= last:
                break
        else:
            name = f"{label} {identifier!r}" if identifier is not None else label
            raise ValueError(
                f"{name} opacity segment at {start}..{end} ms crosses a pooled window "
                "edge. Keep each segment inside one window so the handover gate is exact"
            )


def _pool_windows(
    label: str,
    during: object,
    pooled: tuple[tuple[AuthorInstant, AuthorInstant], ...],
    *,
    identifier: str | None = None,
) -> tuple[
    tuple[AuthorInstant, AuthorInstant], tuple[tuple[AuthorInstant, AuthorInstant], ...], str
]:
    """Normalize a drawable's primary window, remaining windows and scope.

    ``during`` accepts one window or a list. When reconstructing a drawable, pass the first
    window as ``during`` and the remaining windows as ``pooled``. A pooled drawable uses one
    sprite for all its windows and stays invisible between them. The windows must share a
    clock, be in ascending order, and be disjoint.
    """
    name = f"{label} {identifier!r}" if identifier is not None else label
    if _is_instant(during) and len(during) == 2:  # type: ignore[arg-type]
        primary = (during[0], during[1])  # type: ignore[index]
        if pooled:
            _check_disjoint_windows(name, primary, pooled)
            scope = _same_scope(
                tuple(part for window in (primary, *pooled) for part in window),
                f"{label} window",
            )
            return primary, tuple(pooled), scope
        scope = _check_window(label, primary, identifier=identifier)
        return primary, (), scope
    if not isinstance(during, (tuple, list)) or len(during) < 2:
        raise TypeError(f"{name} during requires a window or a list of windows")
    windows: list[tuple[AuthorInstant, AuthorInstant]] = []
    for entry in during:
        if type(entry) not in (tuple, list) or len(entry) != 2 or not _is_instant(entry):
            raise TypeError(f"{name} during requires a window or a list of windows")
        windows.append((entry[0], entry[1]))
    scope = _same_scope(tuple(part for window in windows for part in window), f"{label} window")
    primary, pooled = windows[0], tuple(windows[1:])
    _check_disjoint_windows(name, primary, pooled)
    return primary, pooled, scope


def _check_disjoint_windows(
    name: str,
    primary: tuple[AuthorInstant, AuthorInstant],
    pooled: tuple[tuple[AuthorInstant, AuthorInstant], ...],
) -> None:
    resolved = [
        (_time(window[0], f"{name} start"), _time(window[1], f"{name} end"))
        for window in (primary, *pooled)
    ]
    for index, (start, end) in enumerate(resolved):
        if end <= start:
            raise ValueError(f"{name} window {index} requires a positive lifetime")
        if index and start <= resolved[index - 1][1]:
            raise ValueError(
                f"{name} window {index} must start after window {index - 1} ends. "
                "The compiler builds the handover's opacity gate from disjoint windows"
            )


def _is_instant(during: object) -> bool:
    return isinstance(during, (tuple, list)) and all(
        isinstance(part, (Instant, LocalInstant)) for part in during
    )


def _check_window(
    label: str,
    during: tuple[AuthorInstant, AuthorInstant],
    *,
    identifier: str | None = None,
) -> str:
    """Resolve a drawable window and require a positive duration.

    The scene path can draw from any instant, including before zero. The compiled timeline's
    delivery clock starts at zero.
    """
    start, end = _time(during[0], f"{label} start"), _time(during[1], f"{label} end")
    name = f"{label} {identifier!r}" if identifier is not None else label
    if end <= start:
        raise ValueError(f"{name} requires a positive window")
    return _same_scope(during, f"{label} window")


def _coerce_properties(item: object, *names: str) -> None:
    """Accept a lone tween or step wherever a property curve is accepted."""
    for name in names:
        value = getattr(item, name)
        coerced = _as_curve(value)
        if coerced is not value:
            object.__setattr__(item, name, coerced)


MAX_AUTHOR_NODES = 1024
MAX_CLIP_DEPTH = 16


@dataclass(frozen=True, slots=True)
class Isolation:
    """Clip to explicit canvas bounds and fade the completed subtree once."""

    bounds: CanvasRect
    opacity: Number | Curve | Tween | Step = 1

    def __post_init__(self: Self) -> None:
        _coerce_properties(self, "opacity")
        if type(self.bounds) is not CanvasRect:
            raise TypeError("Isolation requires CanvasRect bounds")
        _check_opacity(self.opacity, "Isolation")
        if type(self.opacity) is not Curve:
            object.__setattr__(self, "opacity", number(self.opacity, "Isolation opacity"))


@dataclass(frozen=True, slots=True)
class Canvas:
    """Scene dimensions in logical pixels, independent of delivery resolution."""

    width: int
    height: int
    space: str = "canvas"

    def __post_init__(self: Self) -> None:
        for name in ("width", "height"):
            value = getattr(self, name)
            if type(value) is not int or not 1 <= value <= 16_384:
                raise ValueError(f"Canvas {name} must be an integer in [1, 16384]")
        identifier(self.space)

    @property
    def center(self: Self) -> tuple[float, float]:
        """Return the midpoint in canvas coordinates, including half pixels."""
        return self.width / 2, self.height / 2


@dataclass(frozen=True, slots=True)
class Rect:
    """A filled rectangle centered on its transform during a time window."""

    id: str
    during: tuple[AuthorInstant, AuthorInstant]
    width: float
    height: float
    fill: str | Color | Curve | Tween | Step
    transform: Transform = dataclass_field(default_factory=Transform)
    opacity: Number | Curve | Tween | Step = 1
    order: int = 0

    tint: Color | Curve | Tween | Step | None = None

    def __post_init__(self: Self) -> None:
        _coerce_properties(self, "fill", "opacity", "tint")
        identifier(self.id)
        if type(self.during) not in (tuple, list) or len(self.during) != 2:
            raise TypeError("Rect during requires two author instants")
        scope = _check_window("Rect", self.during, identifier=self.id)
        object.__setattr__(self, "during", tuple(self.during))
        for field in ("width", "height"):
            value = number(getattr(self, field), f"Rect {field}")
            if value <= 0:
                raise ValueError(f"Rect {field} must be positive")
            object.__setattr__(self, field, value)
        if type(self.fill) is Color or type(self.fill) is Curve:
            _check_paint(self.fill, "Rect fill")
        elif type(self.fill) is not str or re.fullmatch(r"#[0-9a-f]{6}", self.fill) is None:
            raise ValueError("Rect fill requires lowercase #rrggbb or typed paint")
        if type(self.transform) is not Transform:
            raise TypeError("Rect transform requires Transform")
        if type(self.opacity) is Curve:
            _check_curve(self.opacity, "scalar")
        else:
            alpha = _value(self.opacity, "scalar").value
            if not 0 <= alpha <= 1:
                raise ValueError("Rect opacity must be in [0,1]")
            object.__setattr__(self, "opacity", alpha)
        if type(self.order) is not int:
            raise TypeError("Rect order requires an integer")
        if self.tint is not None:
            _check_paint(self.tint, "Tint", tint=True)
        _check_property_scopes(self, scope)


@dataclass(frozen=True, slots=True)
class Fidelity:
    """Acceptable delivery deviation for one drawable or a whole timeline.

    The combined fit shares the pixel allowance across moving tracks.
    The per-track fit gives each track its own allowance, so a corner can
    move farther. Locked records keep every command. Anchors protect
    authored instants from being dropped.
    """

    pixel_tolerance: float = 1.15
    opacity_tolerance: float = 0.002
    locked: bool = False
    anchors: tuple[AuthorInstant, ...] = ()
    motion_budget: Literal["combined", "per_track"] = dataclass_field(
        default="combined", kw_only=True
    )
    time_tolerance_ms: float = dataclass_field(default=0.0, kw_only=True)

    def __post_init__(self: Self) -> None:
        for name, limit in (("pixel_tolerance", 64.0), ("opacity_tolerance", 1.0)):
            value = number(getattr(self, name), f"Fidelity {name}")
            if not 0 < value <= limit:
                raise ValueError(f"Fidelity {name} must be in (0, {limit:g}]")
            object.__setattr__(self, name, value)
        tolerance = number(self.time_tolerance_ms, "Fidelity time_tolerance_ms")
        if not 0 <= tolerance <= 0.5:
            raise ValueError("Fidelity time_tolerance_ms must be in [0, 0.5]")
        object.__setattr__(self, "time_tolerance_ms", tolerance)
        if type(self.locked) is not bool:
            raise TypeError("Fidelity locked requires bool")
        if type(self.motion_budget) is not str or self.motion_budget not in (
            "combined",
            "per_track",
        ):
            raise ValueError("Fidelity motion_budget must be combined or per_track")
        anchors = tuple(self.anchors)
        if any(_scope(anchor) != "global" for anchor in anchors):
            raise TypeError("Fidelity anchors require at_ms(...) times")
        object.__setattr__(self, "anchors", anchors)


@dataclass(frozen=True, slots=True)
class Image:
    """A timed image sized in logical pixels and bound to a captured asset."""

    id: str
    during: tuple[AuthorInstant, AuthorInstant]
    width: float
    height: float
    asset: str
    transform: Transform = dataclass_field(default_factory=Transform)
    opacity: Number | Curve | Tween | Step = 1
    order: int = 0
    windows: tuple[tuple[AuthorInstant, AuthorInstant], ...] = ()

    tint: Color | Curve | Tween | Step | None = None
    fidelity: Fidelity | None = None

    def __post_init__(self: Self) -> None:
        _coerce_properties(self, "opacity", "tint")
        identifier(self.id)
        if type(self.during) not in (tuple, list) or len(self.during) != 2:
            raise TypeError("Image during requires two author instants")
        primary, pooled, scope = _pool_windows(
            "Image", self.during, self.windows, identifier=self.id
        )
        object.__setattr__(self, "during", primary)
        object.__setattr__(self, "windows", pooled)
        if pooled:
            _check_pooled_opacity("Image", self.id, (primary, *pooled), self.opacity)
        for name in ("width", "height"):
            value = number(getattr(self, name), f"Image {name}")
            if value <= 0:
                raise ValueError(f"Image {name} must be positive")
            object.__setattr__(self, name, value)
        if (
            type(self.asset) is not str
            or not self.asset.startswith("sha256:")
            or len(self.asset) != 71
            or any(c not in "0123456789abcdef" for c in self.asset[7:])
        ):
            raise ValueError("Image asset requires ctx.asset() sha256 reference")
        if type(self.transform) is not Transform:
            raise TypeError("Image transform requires Transform")
        _check_opacity(self.opacity, "Image")
        if type(self.opacity) is not Curve:
            object.__setattr__(self, "opacity", number(self.opacity, "Image opacity"))
        if type(self.order) is not int:
            raise TypeError("Image order requires an integer")
        if self.tint is not None:
            _check_paint(self.tint, "Tint", tint=True)
        if self.fidelity is not None and type(self.fidelity) is not Fidelity:
            raise TypeError("Image fidelity requires Fidelity")
        _check_property_scopes(self, scope)


@dataclass(frozen=True, slots=True)
class Path:
    """A centered vector viewport painted with one fill or stroke ink."""

    id: str
    during: tuple[AuthorInstant, AuthorInstant]
    width: float
    height: float
    commands: tuple[PathCommand | _CommandPair, ...] | list[PathCommand | _CommandPair]
    ink: Color | Curve | Tween | Step
    stroke_width: float = 0
    transform: Transform = dataclass_field(default_factory=Transform)
    opacity: Number | Curve | Tween | Step = 1
    order: int = 0
    tint: Color | Curve | Tween | Step | None = None

    def __post_init__(self: Self) -> None:
        _coerce_properties(self, "opacity", "ink", "tint")
        from beatwright.model.geometry import normalize_path

        identifier(self.id)
        if type(self.during) not in (tuple, list) or len(self.during) != 2:
            raise TypeError("Path during requires two author instants")
        scope = _check_window("Path", self.during, identifier=self.id)
        object.__setattr__(self, "during", tuple(self.during))
        commands = self.commands
        if type(commands) not in (tuple, list) or not 2 <= len(commands) <= 256:
            raise ValueError("Paths need 2..256 commands")
        element = normalize_path(
            self.width,
            self.height,
            [
                {"op": command[0], "points": command[1]}
                if isinstance(command, tuple) and type(command) is tuple and len(command) == 2
                else cast("PathCommand", command)
                for command in commands
            ],
            self.stroke_width,
        )
        object.__setattr__(
            self,
            "commands",
            tuple(
                (command["op"], tuple(command["points"])) for command in element["path_commands"]
            ),
        )
        for name in ("width", "height", "stroke_width"):
            object.__setattr__(self, name, element[name])
        if type(self.transform) is not Transform:
            raise TypeError("Path transform requires Transform")
        _check_opacity(self.opacity, "Path")
        if type(self.opacity) is not Curve:
            object.__setattr__(self, "opacity", number(self.opacity, "Path opacity"))
        if type(self.order) is not int:
            raise TypeError("Path order requires an integer")
        _check_paint(self.ink, "Path ink")
        if self.tint is not None:
            _check_paint(self.tint, "Tint", tint=True)
        _check_property_scopes(self, scope)

    def _geometry(self: Self) -> PathGeometry:
        commands = cast(tuple[_CommandPair, ...], self.commands)
        return {
            "width": self.width,
            "height": self.height,
            "path_commands": [{"op": op, "points": list(points)} for op, points in commands],
            "path_fill": self.stroke_width == 0,
            "stroke_width": self.stroke_width,
        }


@dataclass(frozen=True, slots=True)
class TextSpan:
    """Paint a half-open codepoint range of the exact SHA-256-bound wording."""

    source_sha256: str
    start: int
    end: int
    paint: Color | Curve | Tween | Step

    def __post_init__(self: Self) -> None:
        _coerce_properties(self, "paint")
        if type(self.source_sha256) is not str or not re.fullmatch(
            "[0-9a-f]{64}", self.source_sha256
        ):
            raise ValueError("TextSpan requires the lowercase SHA-256 of the UTF-8 wording")
        if (
            type(self.start) is not int
            or type(self.end) is not int
            or not 0 <= self.start < self.end
        ):
            raise ValueError("TextSpan requires a nonempty half-open codepoint range")
        if type(self.paint) not in (Color, Curve):
            raise TypeError("TextSpan paint requires Color or Curve")
        _check_paint(self.paint, "TextSpan")


@dataclass(frozen=True, slots=True, kw_only=True)
class ReferenceText:
    """Select reference_outline_v1 shaping and reference_glyph_paint_v1 compositing."""

    spans: tuple[TextSpan, ...] = ()
    features: tuple[tuple[str, int], ...] = ()

    def __post_init__(self: Self) -> None:
        from beatwright.model.paint import MAX_SPANS
        from beatwright.model.text import reference_features

        if (
            type(self.spans) not in (tuple, list)
            or len(self.spans) > MAX_SPANS
            or any(type(span) is not TextSpan for span in self.spans)
        ):
            raise ValueError(f"ReferenceText requires at most {MAX_SPANS} TextSpan records")
        object.__setattr__(self, "spans", tuple(self.spans))
        object.__setattr__(self, "features", reference_features(self.features))


@dataclass(frozen=True, slots=True)
class Text:
    """A staged line of text from a literal or a project cue."""

    id: str
    during: tuple[AuthorInstant, AuthorInstant]
    text: str | None = None
    cue_text_id: str | None = None
    font: str | None = None
    font_size: Number = 48
    direction: str = "auto"
    language: str | None = None
    fallback_fonts: tuple[str, ...] = ()
    transform: Transform = dataclass_field(default_factory=Transform)
    opacity: Number | Curve | Tween | Step = 1
    order: int = 0
    windows: tuple[tuple[AuthorInstant, AuthorInstant], ...] = ()

    ink: Color | Curve | Tween | Step | None = None
    tint: Color | Curve | Tween | Step | None = None
    reference: ReferenceText | None = None
    fidelity: Fidelity | None = None
    outline: Number = 0
    density: str = "target"
    raster_scale: Number = 0

    def __post_init__(self: Self) -> None:
        _coerce_properties(self, "opacity", "ink", "tint")
        identifier(self.id)
        if self.reference is not None and type(self.reference) is not ReferenceText:
            raise TypeError("Text reference requires ReferenceText")
        if type(self.during) not in (tuple, list) or len(self.during) != 2:
            raise TypeError("Text during requires two author instants")
        primary, pooled, scope = _pool_windows(
            "Text", self.during, self.windows, identifier=self.id
        )
        object.__setattr__(self, "during", primary)
        object.__setattr__(self, "windows", pooled)
        if pooled:
            _check_pooled_opacity("Text", self.id, (primary, *pooled), self.opacity)
        request = self.request()
        object.__setattr__(self, "font_size", request.font_size)
        object.__setattr__(self, "fallback_fonts", request.fallback_fonts)
        if type(self.transform) is not Transform:
            raise TypeError("Text transform requires Transform")
        _check_opacity(self.opacity, "Text")
        if type(self.opacity) is not Curve:
            object.__setattr__(self, "opacity", number(self.opacity, "Text opacity"))
        if type(self.order) is not int:
            raise TypeError("Text order requires an integer")
        if self.tint is not None:
            _check_paint(self.tint, "Tint", tint=True)
        if self.ink is not None:
            _check_paint(self.ink, "Text ink")
        if self.fidelity is not None and type(self.fidelity) is not Fidelity:
            raise TypeError("Text fidelity requires Fidelity")
        if type(self.outline) not in (int, float) or not 0 <= self.outline <= 0.1:
            raise ValueError("Text outline must be in 0..0.1 em")
        if self.density not in ("target", "native"):
            raise ValueError("Text density must be 'target' or 'native'")
        if type(self.raster_scale) not in (int, float) or self.raster_scale < 0:
            raise ValueError("Text raster_scale must be a nonnegative number")
        _check_property_scopes(self, scope)

    def request(self: Self) -> TextRequest:
        """Extract the wording and font inputs used to shape this line."""
        return TextRequest(
            self.text,
            self.cue_text_id,
            self.font,
            self.font_size,
            self.direction,
            self.language,
            self.fallback_fonts,
            outline=self.outline,
            raster_em=None
            if not self.raster_scale
            else max(1, round(float(self.font_size) * float(self.raster_scale))),
        )


@dataclass(frozen=True, slots=True)
class Group:
    """Apply one transform and time window to a subtree of scene nodes."""

    id: str
    during: tuple[AuthorInstant, AuthorInstant]
    nodes: tuple[SceneNode, ...]
    transform: Transform = dataclass_field(default_factory=Transform)
    opacity: Number | Curve | Tween | Step = 1
    order: int = 0

    tint: Color | Curve | Tween | Step | None = None
    isolation: Isolation | None = None

    def __post_init__(self: Self) -> None:
        _coerce_properties(self, "opacity", "tint")
        identifier(self.id)
        if type(self.during) not in (tuple, list) or len(self.during) != 2:
            raise TypeError("Group during requires two author instants")
        scope = _check_window("Group", self.during, identifier=self.id)
        object.__setattr__(self, "during", tuple(self.during))
        if type(self.transform) is not Transform:
            raise TypeError("Group transform requires Transform")
        _check_opacity(self.opacity, "Group")
        if type(self.opacity) is not Curve:
            object.__setattr__(self, "opacity", number(self.opacity, "Group opacity"))
        if type(self.order) is not int:
            raise TypeError("Group order requires an integer")
        nodes = tuple(self.nodes)
        _check_items(nodes, scope, "Group")
        object.__setattr__(self, "nodes", nodes)
        if self.tint is not None:
            _check_paint(self.tint, "Tint", tint=True)
        if self.isolation is not None and type(self.isolation) is not Isolation:
            raise TypeError("Group isolation requires Isolation")
        _check_property_scopes(self, scope)


def _check_opacity(value: Number | Curve | Tween | Step, label: str) -> None:
    if type(value) is Curve:
        _check_curve(value, "scalar", f"{label} opacity")
    elif not 0 <= _value(value, "scalar", f"{label} opacity").value <= 1:
        raise ValueError(f"{label} opacity must be in [0,1]")


def _check_property_scopes(item: Rect | Image | Path | Text | Group, scope: str) -> None:
    for name in ("position", "pivot", "rotation", "shear", "scale"):
        spec = getattr(item.transform, name)
        if type(spec) is Curve and spec.segments:
            segment = spec.segments[0]
            if _scope(segment.start if isinstance(segment, Tween) else segment.at) != scope:
                raise TypeError(
                    f"{type(item).__name__} {item.id!r} {name} curve and window require the same time scope"
                )
    spec = item.opacity
    if type(spec) is Curve and spec.segments:
        segment = spec.segments[0]
        if _scope(segment.start if isinstance(segment, Tween) else segment.at) != scope:
            raise TypeError(
                f"{type(item).__name__} {item.id!r} opacity curve and window require the same time scope"
            )
    extra = [(name, getattr(item, name, None)) for name in ("fill", "ink", "tint")]
    if type(item) is Text and item.reference is not None:
        extra.extend(("span paint", span.paint) for span in item.reference.spans)
    isolation = getattr(item, "isolation", None)
    if isolation is not None:
        extra.append(("isolation opacity", isolation.opacity))
    for name, spec in extra:
        if type(spec) is Curve and spec.segments:
            seg = spec.segments[0]
            if _scope(seg.start if isinstance(seg, Tween) else seg.at) != scope:
                raise TypeError(
                    f"{type(item).__name__} {item.id!r} {name} curve and window require the same time scope"
                )


def _id(*parts: str) -> str:
    return "a" + "".join(
        f"_{len(part.encode('utf-8'))}_{part.encode('utf-8').hex()}" for part in parts
    )


@dataclass(frozen=True, slots=True)
class Clip:
    """Reusable elapsed-time definition with nodes that placement leaves unchanged."""

    duration: Duration
    nodes: tuple[SceneNode, ...]

    def __post_init__(self: Self) -> None:
        if type(self.duration) is not Duration or self.duration.unit is not Unit.MILLISECONDS:
            raise TypeError("Clip duration requires ms(...). Musical clips are not implemented yet")
        if (
            max(
                self.duration.value.numerator.bit_length(),
                self.duration.value.denominator.bit_length(),
            )
            > 4096
        ):
            raise ValueError("Clip duration exceeds the 4096-bit exact time limit")
        if self.duration.value <= 0:
            raise ValueError("Clip duration must be positive")
        nodes = tuple(self.nodes)
        _check_items(nodes, "local", "Clip")
        object.__setattr__(self, "nodes", nodes)

    def place(self: Self, *, id: str, at: AuthorInstant, order: int = 0) -> PlacedClip:
        """Place the clip on the parent clock without changing its local times."""
        return PlacedClip(self, id, at, order)


@dataclass(frozen=True, slots=True)
class PlacedClip:
    """A clip instance with its own sibling ID, start, and draw order."""

    clip: Clip
    id: str
    at: AuthorInstant
    order: int = 0

    def __post_init__(self: Self) -> None:
        if type(self.clip) is not Clip:
            raise TypeError("Clip placement requires Clip")
        identifier(self.id)
        _time(self.at, "Clip placement")
        if type(self.order) is not int:
            raise TypeError("Clip order requires an integer")


def _check_items(items: tuple[SceneNode, ...], scope: str, label: str) -> None:
    if any(type(item) not in (Rect, Image, Path, Text, Group, PlacedClip) for item in items):
        raise TypeError(f"{label} items require Rect, Image, Path, Text, Group or placed Clip")
    if len({item.id for item in items}) != len(items):
        raise ValueError(f"{label} item IDs must be unique")
    for item in items:
        time = item.at if isinstance(item, PlacedClip) else item.during[0]
        if _scope(time) != scope:
            syntax = "lms" if scope == "local" else "at_ms"
            raise TypeError(f"{label} item {item.id!r} requires {syntax}(...) times")


def _ordered(items: tuple[SceneNode, ...]) -> tuple[SceneNode, ...]:
    return tuple(
        item for _, item in sorted(enumerate(items), key=lambda pair: (pair[1].order, pair[0]))
    )


def _draw_id(path: tuple[str, ...]) -> str:
    # Reserved spellings are escaped consistently, even without a colliding sibling.
    if len(path) == 1:
        return path[0] if not path[0].startswith("@bw/") else "@bw/global/" + _id(*path)
    return "@bw/instance/" + _id(*path)


def _needs_composition(items: tuple[SceneNode, ...]) -> bool:
    pending = list(items)
    count = 0
    while pending:
        item = pending.pop()
        count += 1
        if count > MAX_AUTHOR_NODES:
            raise ValueError("Scene expansion exceeds 1024 authored nodes")
        if (
            getattr(item, "tint", None) is not None
            or getattr(item, "ink", None) is not None
            or getattr(item, "isolation", None) is not None
            or (type(item) is Text and item.reference is not None)
            or (type(item) is Rect and type(item.fill) is not str)
        ):
            return True
        if type(item) is Group:
            pending.extend(item.nodes)
        if type(item) is PlacedClip:
            pending.extend(item.clip.nodes)
    return False


def walk_path_geometries(items: Sequence[SceneNode]) -> Iterator[PathGeometry]:
    """Walk authored nodes and their placed clips to collect path geometry."""
    pending = [(items, 0)]
    count = 0
    while pending:
        items, depth = pending.pop()
        count += len(items)
        if depth > MAX_CLIP_DEPTH or count > MAX_AUTHOR_NODES:
            raise ValueError("Path preparation exceeds the authored graph limit")
        for item in items:
            if type(item) is Path:
                yield item._geometry()
            elif type(item) is Group:
                pending.append((item.nodes, depth + 1))
            elif type(item) is PlacedClip:
                pending.append((item.clip.nodes, depth + 1))


MAX_TIMELINE_ITEMS = 16384


@dataclass(frozen=True, slots=True)
class Timeline:
    """A flat authored timeline compiled into paged image-only scenes.

    The authored-node limit applies to Scene. The compiler pages a Timeline under delivery
    budgets. Draw order sorts by ``order`` then list position. The compiler shapes text natively
    and bakes it into a captured image.
    """

    canvas: Canvas
    items: tuple[Image | Text, ...]
    fidelity: Fidelity | None = None

    def __post_init__(self: Self) -> None:
        if type(self.canvas) is not Canvas:
            raise TypeError("Timeline canvas requires Canvas")
        if self.fidelity is not None and type(self.fidelity) is not Fidelity:
            raise TypeError("Timeline fidelity requires Fidelity")
        if type(self.items) not in (tuple, list) or len(self.items) > MAX_TIMELINE_ITEMS:
            raise ValueError(f"Timeline requires at most {MAX_TIMELINE_ITEMS} items")
        items = tuple(self.items)
        if any(type(item) not in (Image, Text) for item in items):
            raise TypeError("Timeline items require Image or Text drawables")
        if len({item.id for item in items}) != len(items):
            raise ValueError("Timeline item IDs must be unique")
        for item in items:
            if _scope(item.during[0]) != "global":
                raise TypeError(f"Timeline item {item.id!r} requires at_ms(...) times")
            if type(getattr(item, "order", 0)) is not int:
                raise TypeError(f"Timeline item {item.id!r} requires an integer order")
            if type(item) is Text:
                if item.reference is not None:
                    raise ValueError(
                        f"Timeline item {item.id!r}: reference text cannot bake to a page image"
                    )
                if item.ink is not None and type(item.ink) is not Color:
                    raise ValueError(
                        f"Timeline item {item.id!r}: baked text ink requires a static color"
                    )
        object.__setattr__(self, "items", items)
