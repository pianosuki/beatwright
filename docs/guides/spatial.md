# Animate a wireframe

Move a camera past a tiling and export the projected lines as osu! sprites. This
one-second project needs no music or map.

## Create the project

[Install Beatwright](install.md) with the engine and editor. In an empty
directory, install Geomotif, create the project and import a white pixel.
Beatwright stretches and rotates copies of this pixel to draw each edge.

```sh
uv pip install "geomotif==1.4.0"
beatwright init wire --bpm 120
python -c 'from PIL import Image; Image.new("RGBA", (1, 1), "white").save("pixel.png")'
beatwright import art wire pixel pixel.png --revision current
```

## Move the camera

Save this module as `wire/scenes/disk.py`. The camera moves from x = −1 to x = 1
in two beats. The mesh stays fixed.

```python
from collections.abc import Iterable
from fractions import Fraction

from geomotif.motifs import PoincarePentagons
from geomotif.spatial import Camera, lift

from beatwright.author import BuildContext, Fidelity, Timeline, at_ms
from beatwright.author.spatial import ScreenEdge, wireframe


def build_timeline(ctx: BuildContext) -> Timeline:
    start = at_ms(0)
    beat = ctx.offset_beats(start, 1)
    end = ctx.offset_beats(start, 2)
    world = lift(PoincarePentagons(cutoff=0.7, subdivisions=2).build())

    def project(ms: Fraction) -> Iterable[ScreenEdge]:
        x = 2 * float(ms / end.resolve()) - 1
        return Camera(eye=(x, 0.2, -3), focal=700).edges(world)

    lines = wireframe(
        "disk",
        canvas=ctx.canvas,
        pixel=ctx.asset("pixel"),
        during=(start, end),
        project=project,
        width=0.009,
        step_ms=40,
        fidelity=Fidelity(anchors=(beat,)),
    )
    return Timeline(ctx.canvas, lines)
```

## Compile and preview

```sh
beatwright project timeline wire scenes.disk --revision current
beatwright timeline compile wire --revision current
beatwright preview wire
```

Open the printed URL and press **Play**. Scrub between the first and last
frames. The camera stays aimed at the center of the tiling while the shapes
along the rim change with the viewing angle. Stop the preview with Ctrl+C.

If compilation exceeds the six-second limit, retry after other builds finish. If
the same project still needs longer,
[check its compile times](optimize.md#time-a-timeline-edit) before increasing
the limit.

## Export the sprites

```sh
beatwright build osu wire --output wire/build/osu
beatwright check compare-timeline wire wire/build/osu --at-ms 0 --at-ms 500 --at-ms 999 --json
```

The report compares the exported sprites with the compiled timeline. Check for
unmatched sprites and the largest corner displacement. Use
[motion fitting](motion-fitting.md) to reduce the number of commands, or
[render connected paths](paths.md) for video with continuously tapered lines.

To halve the camera travel, replace `2 * float(ms / end.resolve()) - 1` with
`float(ms / end.resolve()) - 0.5`. Compile again and preview the change. Use the
original camera for the motion fitting exercise.

## Bring your own geometry

The callback receives exact milliseconds as a `Fraction`. Return an iterable of
`(path_index, edge_index, start, end)`. Indices are nonnegative integers. An
endpoint is `(x, y, depth, scale)`. The image plane is centered, y points up,
and depth and scale must be positive. Scale gives logical pixels per world unit.
Beatwright moves the origin to the canvas center and flips y once.

Keep each edge's identity through a camera move, including when another edge
disappears. A missing or zero-length edge ends its current image at the sample.
The last visible pose holds until that instant. A reappearance starts a new
image. This avoids sweeping a stray line across a hole in the drawing.

Beatwright draws edges in source path and segment order. Remove hidden edges in
your projection function or use
[depth testing](projection.md#let-a-pier-hide-a-cable) for the video renderer.

## Leave a trail behind a moving point

A moving camera changes where you see the whole trail. Sample the point in world
space, then project the entire path with the camera at the current instant. In
`wire/scenes/disk.py`, replace `project` with the functions below. Keep the
existing imports and place the new imports at the top of the file.

```python
from math import cos, sin

from geomotif.spatial import Design3, Path3

from beatwright.author import ms
from beatwright.author.spatial import trail


def position(t: Fraction) -> tuple[float, float, float]:
    angle = float(t / 180)
    return cos(angle), sin(angle), float(t / 1000)


def project(t: Fraction) -> Iterable[ScreenEdge]:
    points = trail(position, now=t, start=start, span=ms(665), segments=16)
    eye = (float(t / 1200), 0.2, -3)
    return Camera(eye=eye, focal=700).edges(Design3((Path3(points),)))
```

The newest point comes first. Before birth the path is empty. While the trail
grows, repeated copies of the first point keep the edge numbers stable. Each
edge covers exactly 665/16 milliseconds once the trail reaches full length.

To dim the older parts, use the
[sampling example](motion-fitting.md#refit-without-moving-the-camera) with this
projection. Replace the two calls to `capture.images` with this block inside
`build_timeline`.

```python
from dataclasses import replace

lines = tuple(
    replace(stroke.image, opacity=(1 - stroke.edge / 16) ** 2)
    for stroke in capture.strokes("trail", pixel=pixel, fit="corridor", fit_px=0.35)
)
```

Each stroke carries its source `path`, `edge` and taper `piece`. If a stroke
leaves the view and comes back, its images have different lifetimes but share
these indices. For a timed flash, pass its peak to `effects.sample` in `anchors`
so the fitted opacity curve keeps that value. Protect the same time in
`Fidelity.anchors` if the line also changes direction there.
