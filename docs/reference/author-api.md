# Authoring API

Import these names from `beatwright.author`. For examples of motion and timing,
see [Authoring](../guides/authoring.md). To export a project, use the
[Python build API](build-api.md).

## `MAX_AUTHOR_NODES`

```python
MAX_AUTHOR_NODES = 1024
```

## `MAX_CLIP_DEPTH`

```python
MAX_CLIP_DEPTH = 16
```

## `MAX_TIMELINE_ITEMS`

```python
MAX_TIMELINE_ITEMS = 16384
```

## `SRGB_COMPOSITION`

```python
SRGB_COMPOSITION = 'encoded_srgb_source_over_v1'
```

## `AuthorInstant`

```python
AuthorInstant = Instant | LocalInstant
```

## `BuildContext`

```python
BuildContext
```

Project inputs available to the scene's `build` function.

## `Canvas`

```python
Canvas(width: int, height: int, space: str = 'canvas') -> None
```

Scene dimensions in logical pixels, independent of delivery resolution.

## `CanvasRect`

```python
CanvasRect(x: int, y: int, width: int, height: int) -> None
```

An explicit half-open clip rectangle in canvas coordinates, before output fit.

## `Clip`

```python
Clip(duration: Duration, nodes: tuple[SceneNode, ...]) -> None
```

Reusable elapsed-time definition with nodes that placement leaves unchanged.

## `Color`

```python
Color(r: float, g: float, b: float, a: float, space: ColorSpace) -> None
```

Straight RGBA channels in [0, 1] with an explicit RGB color space.

## `ColorSpace`

```python
ColorSpace.LINEAR_SRGB
ColorSpace.ENCODED_SRGB
```

Interpret RGB channels as linear-light or encoded sRGB values.

## `Cue`

```python
Cue(id: str, text: str, onset: Instant, release: Instant) -> None
```

Text and timing from the captured project.

## `Curve`

```python
Curve(default: PropertyValue, segments: tuple[Tween | Step, ...] = ()) -> None
```

A property default and its changes on a single clock.

## `DataValue`

```python
DataValue = bool | int | float | str | tuple[DataValue, ...] | collections.abc.Mapping[str, DataValue] | None
```

## `DrawScene`

```python
DrawScene(
    program: EvaluationProgram,
    id: str,
    name: str,
    canvas: Space,
    canvas_width: int,
    canvas_height: int,
    start_ms: Fraction | int | str | float,
    end_ms: Fraction | int | str | float,
    rects: tuple[Rect | AffineDrawable, ...],
    version: int = 1,
    text_sources: tuple[str, ...] = (),
    composition: Composition | None = None,
    reference_sources: dict[str, object] | None = None,
    path_sources: tuple[str, ...] = ()
) -> None
```

A compiled scene with its evaluator plan and drawable bindings.

## `Duration`

```python
Duration(value: Fraction, unit: Unit) -> None
```

A signed distance in one unit, independent of any starting instant.

## `Ease`

```python
Ease.LINEAR
Ease.OUT_QUAD
Ease.IN_QUINT
Ease.OUT_QUINT
Ease.IN_OUT_SINE
```

Versioned interpolation curves shared with the evaluator.

## `Fidelity`

```python
Fidelity(
    pixel_tolerance: float = 1.15,
    opacity_tolerance: float = 0.002,
    locked: bool = False,
    anchors: tuple[AuthorInstant, ...] = (),
    *,
    motion_budget: Literal['combined', 'per_track'] = 'combined',
    time_tolerance_ms: float = 0.0
) -> None
```

Acceptable delivery deviation for one drawable or a whole timeline.

## `Group`

```python
Group(
    id: str,
    during: tuple[AuthorInstant, AuthorInstant],
    nodes: tuple[SceneNode, ...],
    transform: Transform = <factory>,
    opacity: Number | Curve | Tween | Step = 1,
    order: int = 0,
    tint: Color | Curve | Tween | Step | None = None,
    isolation: Isolation | None = None
) -> None
```

Apply one transform and time window to a subtree of scene nodes.

## `Image`

```python
Image(
    id: str,
    during: tuple[AuthorInstant, AuthorInstant],
    width: float,
    height: float,
    asset: str,
    transform: Transform = <factory>,
    opacity: Number | Curve | Tween | Step = 1,
    order: int = 0,
    windows: tuple[tuple[AuthorInstant, AuthorInstant], ...] = (),
    tint: Color | Curve | Tween | Step | None = None,
    fidelity: Fidelity | None = None
) -> None
```

A timed image sized in logical pixels and bound to a captured asset.

## `ImageAsset`

```python
ImageAsset(
    source_ref: str,
    capture_sha256: str,
    pixel_width: int,
    pixel_height: int
) -> None
```

The content reference, hash, and decoded dimensions of a captured image.

## `Instant`

```python
Instant(anchor_ms: Fraction, offsets: tuple[Duration, ...] = ()) -> None
```

Global millisecond anchor followed by ordered, unsimplified offsets.

## `Isolation`

```python
Isolation(bounds: CanvasRect, opacity: Number | Curve | Tween | Step = 1) -> None
```

Clip to explicit canvas bounds and fade the completed subtree once.

## `LocalInstant`

```python
LocalInstant(domain: ClockDomain, value: Fraction) -> None
```

A position tied to one local clock domain.

## `Number`

```python
Number = int | float
```

## `Path`

```python
Path(
    id: str,
    during: tuple[AuthorInstant, AuthorInstant],
    width: float,
    height: float,
    commands: tuple[PathCommand | _CommandPair, ...] | list[PathCommand | _CommandPair],
    ink: Color | Curve | Tween | Step,
    stroke_width: float = 0,
    transform: Transform = <factory>,
    opacity: Number | Curve | Tween | Step = 1,
    order: int = 0,
    tint: Color | Curve | Tween | Step | None = None
) -> None
```

A centered vector viewport painted with one fill or stroke ink.

## `PathGeometry`

```python
PathGeometry
```

Centered viewport, normalized commands, and fill or stroke geometry.

## `PlacedClip`

```python
PlacedClip(clip: Clip, id: str, at: AuthorInstant, order: int = 0) -> None
```

A clip instance with its own sibling ID, start, and draw order.

## `PreparedReferenceText`

```python
PreparedReferenceText(
    run: TextRun,
    source_json: str,
    captured_masks: tuple[CapturedTextMask, ...],
    layout: ReferenceLayout,
    request: ReferenceTextRequest
) -> None
```

A shaped run, verified masks, and the record needed to reproduce it.

## `PreparedText`

```python
PreparedText(
    asset: ImageAsset,
    width: float,
    height: float,
    center: tuple[float, float],
    source_json: str
) -> None
```

A resolved image and its logical bounds relative to the text baseline.

## `PropertyValue`

```python
PropertyValue = int | float | tuple[int | float, int | float] | list[int | float] | Angle | Color
```

## `Rect`

```python
Rect(
    id: str,
    during: tuple[AuthorInstant, AuthorInstant],
    width: float,
    height: float,
    fill: str | Color | Curve | Tween | Step,
    transform: Transform = <factory>,
    opacity: Number | Curve | Tween | Step = 1,
    order: int = 0,
    tint: Color | Curve | Tween | Step | None = None
) -> None
```

A filled rectangle centered on its transform during a time window.

## `ReferenceText`

```python
ReferenceText(
    *,
    spans: tuple[TextSpan, ...] = (),
    features: tuple[tuple[str, int], ...] = ()
) -> None
```

Select reference_outline_v1 shaping and reference_glyph_paint_v1 compositing.

## `ReferenceTextRequest`

```python
ReferenceTextRequest(
    *,
    wording: TextRequest,
    paint_profile: str,
    pixel_em: int,
    spans: tuple[SourceSpan, ...] = (),
    features: tuple[tuple[str, int], ...] = (),
    default_slot: int = 0,
    sampling: TextSampling | None = None
) -> None
```

Wording, shaping options, and paint spans for one reference capture.

## `Scene`

```python
Scene(
    id: str,
    canvas: Canvas,
    items: tuple[SceneNode, ...],
    name: str | None = None,
    compositing_profile: str | None = None
) -> None
```

A canvas and ordered visual nodes on the project's global clock.

## `SceneNode`

```python
SceneNode = Rect | Image | Path | Text | Group | PlacedClip
```

## `SourceSpan`

```python
SourceSpan(path: str, line: int, column: int | None = None) -> None
```

A project-relative file location for author-facing diagnostics.

## `Step`

```python
Step(
    at: AuthorInstant,
    value: PropertyValue,
    source: SourceSpan | None = None
) -> None
```

Replace a property value at an exact instant.

## `Text`

```python
Text(
    id: str,
    during: tuple[AuthorInstant, AuthorInstant],
    text: str | None = None,
    cue_text_id: str | None = None,
    font: str | None = None,
    font_size: Number = 48,
    direction: str = 'auto',
    language: str | None = None,
    fallback_fonts: tuple[str, ...] = (),
    transform: Transform = <factory>,
    opacity: Number | Curve | Tween | Step = 1,
    order: int = 0,
    windows: tuple[tuple[AuthorInstant, AuthorInstant], ...] = (),
    ink: Color | Curve | Tween | Step | None = None,
    tint: Color | Curve | Tween | Step | None = None,
    reference: ReferenceText | None = None,
    fidelity: Fidelity | None = None,
    outline: Number = 0,
    density: str = 'target',
    raster_scale: Number = 0
) -> None
```

A staged line of text from a literal or a project cue.

## `TextRasterTarget`

```python
TextRasterTarget(
    kind: str,
    canvas_width: int,
    canvas_height: int,
    output_width: int | None = None,
    output_height: int | None = None
) -> None
```

Projection used for preparation. Output dimensions are pixels for video only.

## `TextRequest`

```python
TextRequest(
    text: str | None,
    cue_text_id: str | None,
    font: str | None,
    font_size: float,
    direction: str,
    language: str | None,
    fallback_fonts: tuple[str, ...],
    sampling: TextSampling | None = None,
    outline: float = 0,
    raster_em: int | None = None
) -> None
```

Placement-independent wording and shaping inputs for a text resolver.

## `TextSampling`

```python
TextSampling(target: TextRasterTarget, stretch: StretchBound) -> None
```

The delivery target and maximum authored stretch for text sampling.

## `TextSpan`

```python
TextSpan(
    source_sha256: str,
    start: int,
    end: int,
    paint: Color | Curve | Tween | Step
) -> None
```

Paint a half-open codepoint range of the exact SHA-256-bound wording.

## `Timeline`

```python
Timeline(
    canvas: Canvas,
    items: tuple[Image | Text, ...],
    fidelity: Fidelity | None = None
) -> None
```

A flat authored timeline compiled into paged image-only scenes.

## `Transform`

```python
Transform(
    position: VectorInput | Curve | Tween | Step = (0, 0),
    pivot: VectorInput | Curve | Tween | Step = (0, 0),
    rotation: Angle | Curve | Tween | Step = <factory>,
    shear: VectorInput | Curve | Tween | Step = (0, 0),
    scale: VectorInput | Curve | Tween | Step = (1, 1)
) -> None
```

Position and affine motion, with constants or curves for each component.

## `Tween`

```python
Tween(
    start: AuthorInstant,
    end: AuthorInstant,
    from_value: PropertyValue,
    to_value: PropertyValue,
    ease: Ease = <Ease.LINEAR: 'linear_v1'>,
    source: SourceSpan | None = None
) -> None
```

Interpolate between two like-typed values over a positive interval.

## `VectorInput`

```python
VectorInput = tuple[int | float, int | float] | list[int | float]
```

## `at_ms`

```python
at_ms(value: Exact) -> Instant
```

Anchor an instant to exact milliseconds on the project clock.

## `curve`

```python
curve(default: PropertyValue, segments: tuple[Tween | Step, ...] = ()) -> Curve
```

Combine a default value with segments of the same type.

## `deg`

```python
deg(value: float) -> Angle
```

Convert degrees to a rotation without wrapping full turns.

## `lms`

```python
lms(value: int | str | Fraction) -> LocalInstant
```

Return elapsed milliseconds relative to the start of a placed clip.

## `ms`

```python
ms(value: Exact) -> Duration
```

Create an exact millisecond duration.

## `rad`

```python
rad(value: float) -> Angle
```

Create a rotation from radians.

## `srgb`

```python
srgb(value: str, *, alpha: Number = 1) -> Color
```

Construct encoded-sRGB paint from a six-digit hex literal.

## `step`

```python
step(
    at: AuthorInstant,
    value: PropertyValue,
    *,
    source: SourceSpan | None = None
) -> Step
```

Set a property's value at a single global or clip-local instant.

## `tween`

```python
tween(
    start: AuthorInstant,
    end: AuthorInstant,
    from_value: PropertyValue,
    to_value: PropertyValue,
    ease: Ease = <Ease.LINEAR: 'linear_v1'>,
    *,
    source: SourceSpan | None = None
) -> Tween
```

Interpolate between two values on the project clock or a clip clock.
