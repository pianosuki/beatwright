# Draw connected paths

Render a moving line and a light as a grayscale still, then export a one-second
video. [Install the engine](install.md). Video also needs FFmpeg. The
experimental path renderer supports preview and video. For osu! sprites use
[a wireframe](spatial.md).

## Render connected paths

Save the following as `stroke.py` and run `python stroke.py`. Each vertex has
its own width. The last vertex has width zero, so the line tapers to a point.
The two edges have different opacities.

```python
from fractions import Fraction
from pathlib import Path

from beatwright.author import Canvas, at_ms
from beatwright.author.paths import PathFrame, capture_paths


def draw(t: Fraction, frame: PathFrame) -> None:
    x = 240 + float(t) * 0.48
    frame.stroke(
        "current",
        [(60, 350, 12), (x, 180, 4), (900, 350, 0)],
        opacity=[0.45, 1.0],
    )
    frame.glow("light", x, 180, 42, opacity=0.6)
    frame.disk("core", x, 180, 5)


clip = capture_paths(
    draw,
    canvas=Canvas(960, 540),
    during=(at_ms(0), at_ms(1000)),
    fps=60,
    anchors=(at_ms(451),),
)
print(clip.inspect(451))
pixels = clip.render(451, width=1280)
with Path("current.pgm").open("xb") as output:
    output.write(b"P5\n1280 720\n255\n")
    output.write(pixels)
```

Open `current.pgm` in an image viewer. The light should sit on the bend. This
clip has 61 samples and 60 video frames. The extra sample lets you inspect the
exact attack at 451 ms. `clip.video_frames(width=1280)` yields only frames on
the global 60 fps grid. To see an attack in the movie, sustain the effect
through a video tick. The
[Score Sync example](../../examples/score-sync/camera.md#render-the-connected-paths)
shows both a standalone capture and a saved project with music.

- A vertex is `(x, y, full_width)` in logical pixels, with the origin at the top
  left. Each stroke needs at least two vertices. Give it one opacity from zero
  to one, or one per edge. Reuse the same ID on separate calls for visible runs
  separated by a gap. Inspection keeps these IDs in paint order.
- For a Geomotif camera, use
  `frame.wireframe("disk", camera.edges(world), width=0.009)`. The helper
  converts centred, y-up endpoints to canvas coordinates and scales the world
  width at each end. It joins consecutive indices with a shared endpoint. Gaps
  and path changes start new runs.
- `frame.face("wall", points, level=0.0)` replaces earlier marks inside a
  projected polygon. Give it at least three canvas `(x, y)` pairs. The final
  point connects back to the first. A level of zero cuts out the earlier
  drawing. A level of one fills the face with light. Draw the outline next. The
  even-odd rule handles concave shapes. Shared edges belong to one side, so
  matching vertices matter when two faces meet.
- Strokes and disks keep the brighter pixel at overlaps. A glow brightens the
  drawing so far. Strokes use linear opacity by default. Set `response="bright"`
  on a stroke or wireframe to lift faint lines. This response and glows skip
  opacity below 0.002. The renderer also skips glows smaller than 0.3 output
  pixels in radius. A stationary bright stroke keeps one illuminated column at
  its tip. A linear stroke of zero length leaves no mark.
- For a fine, bright edge, try `gain=1.2` on a disk, bright stroke or
  `WorldStroke` projected with the bright response. Gain ranges from 0 to 1.6.
  The painter multiplies opacity by gain before applying the stroke response.
  Opacity still ranges from 0 to 1. A bright edge affects the glow around it
  even when its center reaches white.
- The callback receives exact milliseconds at the beginning, on the global frame
  grid and at anchors inside the window. `render` holds the previous sample
  until the next one. The end is exclusive. The default output is row-major
  grayscale, one byte per pixel, with height rounded to the nearest pixel from
  the canvas aspect ratio. Half pixels round up.
- `clip.with_frame(451, revised_draw)` returns an edited clip and shares
  untouched samples. The time must name a sample. The clip digest identifies
  captured content, canvas and clock. Changing the Python function does not
  change an existing clip. Recapture after changing the camera or score.
- To stop a capture or render from another thread, pass a `PathCancellation()`
  from the same module as `cancel`. Call its `cancel()` method. The call raises
  `concurrent.futures.CancelledError` at the next checkpoint. Your callback
  controls the time between its own drawing calls.

### Set limits for a path clip

Pass a `PathLimits` instance as `limits` to `capture_paths`. Start with a short
section and inspect the busiest frame. `clip.nbytes` counts packed sample bytes.
The Python index, source geometry, raster and output buffers need additional
memory.

| Limit          |    Default | What to adjust                                                   |
| -------------- | ---------: | ---------------------------------------------------------------- |
| `max_frames`   |     16,384 | Split the shot or reduce fps. Include the extra anchor samples.  |
| `max_bytes`    |    256 MiB | Reduce samples or geometry. A single packet is limited to 4 MiB. |
| `max_vertices` |     65,536 | Raise to at most 131,072. A disk or glow counts once.            |
| `max_work`     | 64,000,000 | Reduce the output width, stroke widths or glow radii.            |

A frame admits up to 16,384 runs. Its paint budget charges one unit per output
pixel, input vertex, traversed stroke column and candidate pixel inside a brush
span. A render stops at the first exhausted budget. The output may have up to
16,777,216 pixels and at most 16,384 per side. IDs take up to 256 UTF-8 bytes.
Coordinates lie between −10,000,000 and 10,000,000. Widths and radii lie between
zero and 16,384.

## Save a shot in a project

Create a project and copy the script into it.

```sh
beatwright init light
cp stroke.py light/scenes/stroke.py
```

In `light/scenes/stroke.py`, keep the imports and `draw` function. Replace
everything from `clip = capture_paths(` onward with this code.

```python
from beatwright.author import BuildContext
from beatwright.author.paths import PathTimeline, path_timeline


def build_timeline(ctx: BuildContext) -> PathTimeline:
    shot = capture_paths(
        draw,
        canvas=ctx.canvas,
        during=(at_ms(0), at_ms(1000)),
        fps=60,
        anchors=(at_ms(451),),
    )
    return path_timeline(shot)
```

Register the module and inspect the sample at 451 ms.

```sh
beatwright project timeline light scenes.stroke --revision current
beatwright timeline compile light --revision current
beatwright timeline frame light/timeline 451 --json
beatwright build video light --output light/build/movie --fps 60
```

- The frame command reports the exact held sample, run count, packet digest and
  exposure. Sampling holds the last record through the next tick or anchor.
  Outside the shot the frame is black.
- `beatwright render-still light 451 light.svg` embeds a PNG painted at canvas
  size. The browser also requests native frames on demand. The video contains 60
  frames at a fixed cadence. FFmpeg receives the native YUV planes.
- For osu! or a sprite playback track, return an image `Timeline` from
  `build_timeline` and recompile. Share the camera and world with the path
  version via `wireframe`. A path count cannot predict sprite costs.

Pass a sequence of contiguous clips or a generator to `path_timeline` to record
a longer shot. Each clip must share the same even canvas, frame rate, work limit
and panorama. The last clip ends on a whole millisecond. The compiler accepts up
to 65,536 samples and 512 MiB of path data per timeline, including the shared
panorama. It writes up to 32 samples or 8 MiB per page. Every compile runs the
author and rebuilds these pages.

The reader checks every packet in Rust at reduced resolution, then retains up to
four decoded pages for seeking. A render can still exceed its work limit at a
larger output size. The optional `exposure` callback takes exact milliseconds
and returns a `PathExposure` per sample. Its values are saved with the geometry.
Without a callback, video uses luma levels 16 and 235.

## Edit one sample

Append this block to the standalone `stroke.py` script. Run it in a new
directory so `current.pgm` is available. The two light elements move up 45
pixels at 451 ms. The stroke and the previous sample stay unchanged.

```python
def move_light(t: Fraction, frame: PathFrame) -> None:
    x = 240 + float(t) * 0.48
    frame.glow("light", x, 135, 42, opacity=0.6)
    frame.disk("core", x, 135, 5)


revised = clip.with_paths(451, move_light)
assert revised.inspect(451).ids == ("current", "light", "core")
assert revised.inspect(450) == clip.inspect(450)
assert revised.render(451, width=1280) != pixels
```

The callback runs once. The edit keeps each selected run in its original paint
position. Draw every occurrence of a selected ID, in order. If a change affects
which runs exist, redraw the sample with `with_frame`. The result shares all
other samples with the original clip. Rendering paints the entire frame so
overlaps and glow follow the new drawing.
