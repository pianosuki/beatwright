# Spatial authoring and delivery

Beatwright projects 3D geometry onto a 2D canvas on the song clock. An image
`Timeline` turns projected geometry into animated images for preview, video and
osu! export. A `PathTimeline` captures strokes and other drawing operations for
native preview and video. [Score Sync](../../examples/score-sync/camera.md) uses
the same camera and geometry for both representations.

## Ownership

| Owner                             | Responsibility                                                                                                  |
| --------------------------------- | --------------------------------------------------------------------------------------------------------------- |
| Project Python                    | Geometry and topology, camera motion, materials, cue and feature IDs, and choices about visible detail.         |
| Geometry provider                 | Reusable geometry and camera conventions. The examples use Geomotif for paths, metric sampling and camera math. |
| Beatwright compiler and evaluator | Exact sample times, batched projection, motion fitting, timeline validation and native painting.                |
| Delivery adapter                  | Target timing and precision, sprite ordering, packaging, and export readback.                                   |

A project can supply
[projected endpoint tuples](../guides/spatial.md#bring-your-own-geometry) from
any provider. Each row identifies a path and edge and gives two centered, y-up
endpoints with depth and scale. Beatwright offsets the origin to the canvas
center and flips y once. Keep edge indices stable across samples, including when
near clipping removes another edge.

`project_edges` takes a camera and a batch of world paths. Rust uses the
resolved camera basis, including roll, and transforms each vertex once per path.
It clips before perspective division, pins the cut to the near plane and returns
the original path and edge indices. The cut affects only the segment that
crosses the plane. `WorldProjection` lets the wireframe sampler keep probe data
packed and unpack poses at retained times. `PathFrame.project` uses the same
projection loop to record visible runs with endpoint widths and per-edge
opacities. It restores the frame's bytes and counts if a batch fails.

Install Geomotif separately when a project imports it. Compiled timelines carry
the data needed by their readers. `beatwright project scenes` accepts repeated
`--python-dependency` options to capture declared package directories or module
files. For dependencies resolved from the environment, pin the version and
record the wheel or checkout digest for reproducible builds. Recompile after
changing the dependency. See the
[timeline compilation contract](../agents/cli-contract.md#timeline-compilation).

### Author extension compatibility

In 1.x, extensions call the Python authoring API. They can return Python
geometry or pass fixed
[segment records](../guides/projection.md#send-independent-lines-from-rust) to
`WorldBatch.segments` in one call. Beatwright validates, bounds, captures and
paints the batch. The project handles the extension import, version check and
any fallback. The segment row layout is the binary interface for author
extensions. Engine symbols, Rust types, packed projections and path packets can
change within 1.x. See the
[supported example imports](../reference/build-api.md#other-supported-example-imports).

## Fit a camera move to sprites

`wireframe` draws each projected edge as an animated image. A missing or
zero-length edge ends its visible run. The last pose holds up to that sample and
a reappearance starts a new image. Near clipping handles crossings of the camera
plane. The wireframe callback supplies any additional occlusion decisions.

`sample_wireframe` returns a `WireframeCapture` with exact times and packed
poses. `WireframeCapture.images` can fit the same poses at several tolerances
without calling the camera again. The default split fit retains original values.
The Rust corridor fit can adjust interior values. Both preserve the first and
last visible poses and protected cue samples. The native fitter divides the
corner allowance across position, scale and rotation, then checks the fit at
retained times. If the rational clock cannot be represented by exact integer
ticks in binary64, fitting falls back to the rational-time splitter.

### Sampling the motion between keys

Adaptive sampling checks midpoint and quarter probes for corner error and
visibility changes, then subdivides on a shared clock. Refinement stops at one
millisecond. A short flash can fall between the probes. Put known attacks and
cuts in `Fidelity.anchors`. The limit is 16,385 camera calls per capture,
including probes and anchors. The default two million retained poses use up to
80 MB of packed poses. Transient projection buffers and curves use additional
memory.

Measure the fitted motion against an independent camera at and between retained
samples. The [osu! fidelity policy](../reference/fidelity.md) then applies its
own tolerance to the compiled motion and rounds to integer milliseconds within
the allowed time error. `beatwright check compare-timeline` measures sampled
export readback against the timeline. See the
[Score Sync measurements](performance.md#spatial-benchmarks).

### Write flat sprites directly

The [direct sprite API](../reference/build-api.md#direct-sprite-output) lets a
project choose PNGs, IDs and layer order before writing an `.osb`. Rust clips
and projects beam batches. The collector takes samples in increasing time order,
limits live samples and closes a visit when an ID disappears. The fitter works
on one closed visit at a time and measures the formatted result. `SpriteStream`
spools the commands, sorts by layer, birth time and submission order, and
profiles the completed file before writing it to a new path. The
[rail example](../guides/direct-sprites.md#write-projected-sprites-directly)
shows the projection and write loop.

`beatwright check render --linear` reads the serialized storyboard. It scans one
sprite at a time, keeps a bounded result and opens only the textures needed for
the selected frame. The native rasterizer blends premultiplied samples in
declaration order over black, with bilinear sampling at pixel centers. Its
[format and resource limits](../agents/cli-contract.md#flat-sprite-preview)
apply to offline inspection. Client playback requires a separate measurement.

## Connected path timelines

`capture_paths` calls Python in exact time order at the start, on the frame grid
and at anchors within the shot. Each immutable sample contains ordered IDs,
vertices, widths and opacities. Runs start at absolute points, and each later
point gives the opacity of the incoming edge. Disks and glows use one point.
Playback holds each sample until the next. See
[connected paths](../guides/paths.md#render-connected-paths).

The Rust evaluator paints in order under pixel and traversal budgets. A
[world group](../guides/projection.md#let-a-pier-hide-a-cable) keeps geometry in
world units until painting. The evaluator clips depth faces before projection,
interpolates reciprocal depth in screen space and depth-tests lines and lights.
Reflections use the same lens with a mirrored eye and basis. A shared gray8
panorama is sampled at infinity and interpolates longitude along the short arc
at its seam. A window paints one child on a fresh plane under the same work
budget. It uses even-odd spans with fractional horizontal coverage and accepts
one level of windows.

A sample digest covers its packet. A clip digest also covers sample times,
canvas, coordinate space, frame rate, end time and shared panorama dimensions
and pixels. `PathClip.with_frame` replaces one exact sample and shares the
remaining samples. `PathClip.with_paths` redraws selected IDs in place. A
rendered-frame cache also needs output width, pixel format, exposure and
renderer identity. Track source and dependency identity separately from captured
content.

Wrap a clip in `path_timeline` and run `beatwright timeline compile` to store it
with a versioned manifest and captured source identity. Compilation rebuilds
path pages on every run. A timeline is limited to 65,536 samples and 512 MiB of
path data, including the panorama. Pages hold up to 32 samples or 8 MiB, and the
reader retains up to four decoded pages for seeking. A larger render can exhaust
the work budget even when reduced-resolution validation passes. See the
[clip limits](../guides/paths.md#set-limits-for-a-path-clip).

`beatwright timeline frame` reports the held sample. `beatwright preview`
requests frames from the server's native reader. The Python binding releases the
GIL during painting and returns fresh gray8, planar YUV or interleaved RGB
bytes. RGB uses limited-range BT.601 and the same quantized chroma as YUV.
`beatwright build video` pipes YUV420p to FFmpeg. For osu! export or a sprite
playback track, compile an image `Timeline` from the same geometry and measure
the sprite approximation separately.
