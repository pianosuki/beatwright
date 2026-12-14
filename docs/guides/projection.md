# Project 3D geometry

Use Rust to project a wireframe or draw a surface that hides a line. Install the
[Beatwright engine](install.md) and [Geomotif](spatial.md#create-the-project).
The [rail](#leave-a-gap-in-a-stroke) and [pier](#let-a-pier-hide-a-cable)
examples run independently of the wireframe project.

## Project world paths in Rust

To batch the projections in the [wireframe project](spatial.md), replace
`project` inside `build_timeline` with the following block. Keep `end` and
`world` in the surrounding function and put the imports at the top of
`wire/scenes/disk.py`. Compile the timeline again.

```python
from geomotif.spatial import Path3

from beatwright.author.spatial import WorldProjection


def view(ms: Fraction) -> tuple[Camera, tuple[Path3, ...]]:
    x = 2 * float(ms / end.resolve()) - 1
    return Camera(eye=(x, 0.2, -3), focal=700), world.paths


project = WorldProjection(view)
```

With `adaptive_px=0.5`, Rust can discard a probe without constructing a Python
record for every edge. A change in which edges are visible still triggers a
closer look. The view must return the same geometry for a given time even when
the sampler visits times out of order.

Call `project(Fraction(250))` to inspect the clipped edges at 250 ms. If you
want to hide individual edges or move their endpoints, pass a plain function
that edits these rows as the projection callback.

For direct access to indexed edges from Geomotif, call
`beatwright.author.spatial.project_edges(camera, drawing.paths)`. This gives you
the same indexed endpoints as `camera.edges(drawing)`. For a native stroke
study, `frame.project` can take the world paths directly. It avoids creating a
Python object for each projected endpoint.

### Leave a gap in a stroke

Save the following as `rail.py` and run `python rail.py`. The middle edge has
opacity `None`. The other two share an ID. The assertion checks that the gap
produced two runs at 500 ms.

```python
from fractions import Fraction

from geomotif.spatial import Camera

from beatwright.author import Canvas, at_ms
from beatwright.author.paths import PathFrame, WorldStroke, capture_paths

rail = WorldStroke(
    "rail",
    ((-2, 0, 0), (-1, 1, 1), (1, 1, 1), (2, 0, 0)),
    width=0.04,
    opacity=(0.5, None, 1.0),
)


def draw_rail(t: Fraction, frame: PathFrame) -> None:
    camera = Camera(eye=(float(t) / 500 - 1, 0, -4), focal=600)
    frame.project(camera, [rail])


study = capture_paths(draw_rail, canvas=Canvas(960, 540), during=(at_ms(0), at_ms(1000)), fps=60)
assert study.inspect(500).ids == ("rail", "rail")
```

- The camera provides `eye`, `right`, `vertical`, `forward`, `focal`, `near` and
  `orthographic`. The right and vertical axes include roll. If your provider
  only supplies screen edges, use `frame.wireframe`.
- Each stroke takes a tuple of world positions. A closed path with three or more
  points includes the last-to-first edge. Give one opacity or a tuple in the
  original edge order, including clipped edges and the closing edge. `None`
  breaks the stroke. Zero keeps a transparent edge in the run.
- A vertex at the near depth is visible. A vertex behind it breaks the run, even
  if the two cut points coincide. A plain screen-edge list cannot always
  distinguish coincident cuts from a shared vertex.
- `scale` converts camera units to canvas units for both positions and widths.
  For each endpoint divide its projected scale by `reference_scale` and clamp
  this multiplier to `width_bounds` if supplied. Multiply by the world width and
  `scale`. The painter interpolates those two final widths along the edge. With
  width 3, scale 1 and bounds (1, 2), endpoint multipliers 4 and 1 give widths 6
  and 3. Halfway along the edge the width is 4.5.
- One batch admits up to 16,384 paths and 65,536 input points, including hidden
  geometry. Output runs and vertices also count against the frame limits. A
  failed batch leaves earlier strokes intact.

## Let a pier hide a cable

Save this example as `pier.py` and run `python pier.py`. A quad hides the center
of the cable. The light is closer to the camera and remains visible. The two
ends of the cable are visible on either side.

```python
from fractions import Fraction

from geomotif.spatial import Camera
from PIL import Image

from beatwright.author import Canvas, at_ms
from beatwright.author.paths import PathFrame, WorldBatch, capture_paths


def span(t: Fraction, frame: PathFrame) -> None:
    camera = Camera(eye=(float(t) / 200 - 1, 0, -8), focal=350)

    def bridge(batch: WorldBatch) -> None:
        batch.line((-6, 0, 4), (6, 0, 1), 0.08)
        batch.quad(((-1, -3, 0), (1, -3, 0), (1, 3, 0), (-1, 3, 0)), level=0.12)
        batch.star((0, 1, -1), 0.07)
        batch.bloom(0.4)

    frame.world("pier", camera, bridge)


shot = capture_paths(span, canvas=Canvas(640, 360), during=(at_ms(0), at_ms(400)), fps=30)
assert shot.inspect(200).vertices == 7

pixels = shot.render(200, width=640)
Image.frombytes("L", (640, 360), pixels).save("pier.png")
```

`frame.world` draws the quads first. A quad splits along the diagonal between
corners one and three. Other marks keep their order and test their depth against
the nearest face. Each group gets its own depth buffer. Keep the pier and cable
in the same group. To draw only lines without occlusion, pass `depth=False`.

Line widths and light radii use world units with the default settings. For each
endpoint the painter multiplies the size by the focal length divided by depth.
To give the same brush a different weight, pass `reference_scale` to divide that
multiplier and `width_bounds` to clamp it afterward. Clipping happens before
perspective division.

- For a rippled reflection, draw the bridge a second time with
  `water=WaterPlane(level=-3, seconds=float(t) / 1000)`. Pass the original
  camera. Beatwright computes the mirrored view. This pass replaces the
  background, so draw it before the real bridge. Import `WaterPlane` from
  `beatwright.author.paths`.
- `batch.bloom(0.4)` spreads highlights at that point in the draw order. Place
  lights after the bloom if you want their edges to stay sharp.
- Use `frame.overlay("lit", draw)` to paint onto a blank layer and keep the
  brighter of the two views at each pixel. As with windows, the callback
  receives the time and a child frame. Neither can contain another layer or
  window.
- Use `frame.stamp` for a caption mask. Give it one gray byte per pixel, the
  width and height and the upper-left position in the canvas. For a 1280 × 280
  caption at three times the resolution, set `density=3` and provide a 3840 ×
  840 mask. The position and size stay in canvas units. Each sample stores a
  copy of the mask.

Integer coordinates mark pixel centers. At triple resolution, a point at
`(0, 0)` lands on output pixel `(1, 1)`. Use corners at `(-0.5, -0.5)` and
`(width - 0.5, height - 0.5)` to cover the entire canvas with a face.

### Send independent lines from Rust

Use `WorldBatch.segments` for the 1.x bulk handoff from an author extension.
Return immutable Python `bytes` containing consecutive 64-byte rows. Each row
has eight little-endian IEEE 754 binary64 values. Write the start x, y, z, then
the end x, y, z, then the full world width and opacity. Coordinates must be
within ±10,000,000, width within 0 to 16,384 and opacity within 0 to 1, all
inclusive. A single line fits in
`struct.pack("<8d", -6, 0, 4, 6, 0, 1, 0.08, 1)`. It draws the cable in the
example.

Rows behave like ordered calls to `batch.line` with `gain=1` and count as two
vertices each. Empty bytes are a no-op. An invalid row, partial row or exceeded
capture limit rejects the whole call.

The [basilica extension](../../examples/rust-extension/river/src/masonry.rs)
loads the stonework once. Python keeps the moving eye, the openings and the
light levels. Rust clips and lights the edges, then hands back a single block
per view. The film calls it through
[masonry.py](../../examples/edge-of-the-world/film/masonry.py). A failed import
stops the requested Rust render. Leave off `--rust` to use the editable Python
implementation.
