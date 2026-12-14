# Fidelity

Delivery may simplify a scene. `Fidelity` states how far the result may move
from the authored path.

```python
Fidelity(
    pixel_tolerance=1.15,
    opacity_tolerance=0.002,
    locked=False,
    anchors=(),
)
```

Attach a `Fidelity` to an `Image` or a `Text`, or give a `Timeline` a default.
`pixel_tolerance` is in logical pixels and must be in `(0, 64]`.
`opacity_tolerance` is in alpha and must be in `(0, 1]`. `locked` disables
simplification and keeps every command. Use `at_ms(...)` to supply `anchors`,
the authored instants the adapter must keep.

The osu! adapter fits contiguous linear runs and shares the logical pixel
allowance across moving position, scale and rotation tracks. Rotation uses arc
length to preserve full revolutions with coincident endpoints. Check rounding
and texture sampling separately. Equal policies share a class even when pooled
images have different visibility windows. During delivery the adapter protects
the boundaries of each image's own windows. Recompile older manifests that
exceed the class limit.

## Beats between milliseconds

A triplet at 96 BPM puts its second note at 208⅓ ms. Keep the exact beat when
authoring. For a compiled sprite timeline you can let the osu! writer move
command times by up to half a millisecond.

```python
from fractions import Fraction

from beatwright.author import Fidelity, at_ms

policy = Fidelity(
    anchors=(at_ms(Fraction(625, 3)),),
    time_tolerance_ms=0.5,
)
```

The default time tolerance is zero. The timeline stores each anchor as an
integer or a numerator and denominator. Preview and video keep the exact curve.
The sprite writer rounds to the nearest absolute millisecond and rounds ties to
the even tick. It rejects times that move beyond the tolerance or two distinct
times within a sprite that land on the same tick. The collision check includes
keys in different tracks, protected anchors and window edges. Sprite lifetimes
and pooled window boundaries still need integer times.

The delivery manifest reports `worst_time_error_ms` when any time moved.
`locked=True` keeps every command and still honors an explicit time tolerance.
Check fast motion in the delivered storyboard. A small shift in time can move a
fast edge by several pixels even when its saved endpoint is exact.

## Reproduce a per-track fit

`Fidelity(motion_budget="per_track")` gives each moving channel its own
allowance. The Empress uses it to preserve its original commands. Translation
gets the full tolerance after conversion to osu! coordinates. The scale and
rotation tests use eight ninths of the logical tolerance at a corner. Rotation
measures the chord and keeps a split if an error would pass half a revolution.
Anchors still apply. The combined displacement can exceed `pixel_tolerance` when
several channels move at once. Leave the default `motion_budget="combined"` for
a shared bound.

The Empress uses these tolerances.

| Class    | `pixel_tolerance` |
| -------- | ----------------- |
| Hero     | 0.4               |
| General  | 1.15              |
| Particle | 2.0               |

Use these values with the per-track fit to reproduce the original storyboard's
motion tolerances.

## Delivery budget

Use `estimate` before a build. The osu! estimate reports sprites, commands,
projected bytes and the busiest instant with the number of active sprites
(`peak_concurrency`). The video estimate reports the exact frame count, the
projected size and the sample used for that projection. Sprites can share
textures, so asset size depends on the number and size of distinct images. 7 457
sprites of one texture still write 7 457 declarations, each with its own
commands.

A compiled timeline carries the authored `Fidelity` per drawable or as the
timeline default. The anchor bound follows the declared `pixel_tolerance`, and
`estimate` reports the delivery's worst anchor residual.

## osu! adapter limits

The adapter uses direct storyboard commands where it can. A static overlapping
layer or clipped region may need a PNG, which adds to asset size. Moving groups,
fractional times and color effects beyond the supported command set can cause a
refusal.

The plan names the scene and operation for each refusal it can determine and
lists them under `issues`. Preview and video use the full native scene.
`--direct-only` refuses treatments that need a static raster. Direct commands
still use osu!'s coordinate system and numeric precision.

`--budget-bytes` bounds the projected mapset size, including the original media,
for `build` and `estimate`. The osu! `estimate` measures actual delivery bytes
by building a disposable export.

## What a scale means

The osu! stage is 640 by 480 osu! pixels. The Beatwright canvas is 960 by 540
logical units. One osu! pixel spans exactly 9/8 logical units, so the osu! stage
covers 720 by 540 logical units. The writer converts sprite sizes and positions
to osu! pixels. At an osu! scale of 1, each texture pixel covers 9/8 logical
units. The osu! `R` command rotates clockwise in radians.

## Timeline path rules

The direct timeline path works on images and binds each curve to its drawable's
exact window. `timeline compile` rejects a property curve that leaves that
window. The declared tolerance sets the anchor bound. The path supports
position, scale and rotation about the sprite centre. Pivot and shear fall
outside that command set.

Give an `Image` the logical width and height you want on the canvas. The writer
folds each dimension into the corresponding scale track before fitting motion
and checking rounding. For a 960 by 540 texture that fills the canvas, use
`width=960, height=540`. A unit transform becomes an osu! scale of 8/9 on each
axis. Artwork already sized at 9/8 of its pixel dimensions keeps its original
scale keys.

## Colour

The osu! adapter writes 8-bit channels. It rounds a direct scene tint to the
nearest channel value and rejects a compiled-timeline tint that is off the 8-bit
grid. The playback track rounds each drawable's colour to 8-bit RGBA, so the
preview can play a timeline with tints between 8-bit values. Author 8-bit sRGB
colours when the same scene must match across preview and osu!.

## Compiled timelines

A compiled sprite timeline uses images. The compiler shapes text with native
libraries and bakes it into a glyph raster at osu! density. It positions the
raster by its glyph-box center. One drawn pixel spans exactly 9/8 logical units.
The scale track applies the authored font size. A registered timeline takes
precedence over the scene build. A native path timeline supports preview and
video. Use `wireframe` to build a sprite timeline from the same camera for osu!
delivery.

Verification warns when the decoded-artwork set exceeds the advisory and can
still publish it. Each PNG must fit within 16 MiB and 4 Mi-pixels. The
[environment reference](environment.md) lists the variables that set the
advisory.
