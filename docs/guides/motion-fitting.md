# Fit wireframe motion

Compare the size and accuracy of different motion fits. Start with the
[wireframe project](spatial.md) and keep its first export. Run the commands
below from the directory containing `wire/`.

## Set the detail budget

- `width` is in world units. One piece uses the midpoint width. `pieces=3`
  approximates a taper with three adjacent rectangles and triples the sprite
  count. Use it selectively on long strokes close to the eye.
- `step_ms` controls the regular projection samples. The endpoints and every
  anchor passed via the helper's `fidelity` are also sampled. Choose a step that
  sees the shortest visible visit and keeps rotations under half a turn per
  sample. For direct osu! delivery use integer milliseconds. If a fractional
  anchor rounds onto a regular grid point, pass `prefer_anchors=True` to
  `sample_wireframe` or `wireframe` with a positive
  `Fidelity.time_tolerance_ms`. This replaces the interior grid point with the
  exact anchor when it falls within tolerance. It never merges two anchors or
  moves shot boundaries. Locked captures retain all samples.
- `fit_px` defaults to zero. A positive value fits position, scale and angle
  before compilation, bounding corner error at the samples. Fidelity anchors
  survive the fit. This changes native video too. A locked policy refuses it.
- The [delivery policy](../reference/fidelity.md) then applies to the compiled
  motion. Its error allowance is additional. Neither stage measures what a
  camera did between samples. For example, with a 0.65 px native allowance and a
  0.36 px delivery allowance, compare the delivery to the compiled timeline at
  0.36 px and separately check the compiled motion against the camera.

## Catch motion between beats

In `wire/scenes/disk.py`, add `adaptive_px=0.5` to the `wireframe` call.
Beatwright projects the midpoint and quarters of each interval and checks all
four corners of every stroke. It bisects the interval when a corner misses by
more than the limit or an edge changes visibility. The whole drawing shares the
refined clock.

A probe can miss a flash that happens entirely between checks. Add known attacks
and visibility cuts in `Fidelity.anchors`. Start with a step short enough to
distinguish a turn from a rotation in the opposite direction. Refinement stops
at one millisecond. A shot can make up to 16,385 projections, including probes
and anchors. Increase `step_ms` or split a longer take. The default
`max_poses=2_000_000` allows 80 MB of packed pose data per capture. One visible
piece costs one pose at each retained instant. Curves and transient projection
buffers need additional memory. The callback must give the same result
regardless of the order in which Beatwright requests frames.

## Refit without moving the camera

Use `sample_wireframe` when choosing how much motion to keep. In
`build_timeline`, replace the assignment to `lines` with the following code.
Keep the return statement. Move the import to the top of the file.

```python
from beatwright.author.spatial import sample_wireframe

capture = sample_wireframe(
    canvas=ctx.canvas,
    during=(start, end),
    project=project,
    width=0.009,
    step_ms=100,
    adaptive_px=0.5,
    fidelity=Fidelity(anchors=(beat,)),
)
pixel = ctx.asset("pixel")
draft = capture.images("disk", pixel=pixel, fit="corridor", fit_px=1.0)
lines = capture.images("disk", pixel=pixel, fit="corridor", fit_px=0.35)
```

`capture.projections` counts calls to the camera. `capture.times` holds the
retained instants. Both fits read the same in-memory sample data. Pick one
version for the timeline. Changing the camera, width, pieces, anchors or
sampling rules requires another capture.

The default `fit="split"` keeps a subset of original values. The Rust
`"corridor"` fit can adjust interior values to remove more keys. Both preserve
the first and last visible pose and the protected samples. Adaptive sampling and
corridor fitting require the Beatwright engine. Omit `adaptive_px` for a regular
grid. Use a regular grid and `fit_px=0` for locked fidelity.

The probe threshold, fitting allowance at retained instants and export allowance
measure different stages. A readback check compares the export with the
timeline. To test the timeline against the camera, use the
[Score Sync measurement](../../examples/score-sync/camera.md#measure-a-change).

## Compare the results

```sh
beatwright timeline compile wire --revision current
beatwright build osu wire --output wire/build/fit
beatwright check profile wire/build/osu/*.osb --json
beatwright check profile wire/build/fit/*.osb --json
beatwright check compare-timeline wire wire/build/fit --at-ms 0 --at-ms 500 --at-ms 725 --at-ms 999 --json
```

Compare the bytes and command counts in both profiles. The last command checks
the new export against its own timeline. To measure the motion lost during the
fit, compare the timeline to the original projection, including times between
the retained samples.

The original wireframe and the two fits gave these results with the same camera
and 80 sprites. To export the third row, change the return statement to
`return Timeline(ctx.canvas, draft)`, recompile and use a new output directory
such as `wire/build/draft`.

| Sampling and fit      | Commands | .osb bytes |
| --------------------- | -------: | ---------: |
| Original, 40 ms steps |    1,112 |     90,870 |
| Adaptive, 0.35 px fit |    1,147 |     93,969 |
| Adaptive, 1 px fit    |    1,018 |     82,754 |

The tighter fit kept more commands than the original. Adaptive sampling can add
instants between steps. To isolate the cost of fitting, compare the two adaptive
rows. They use the same samples.

## Keep extra beats on selected lines

To keep the beat on every path and an extra accent on path 3, replace the
capture and fit in the previous example. Pass the pulse to `Fidelity.anchors`
and the click to `detail_anchors`. Both times stay protected in the native fit.
The default delivery keeps both on every line. Select the paths for that click
in `keep_detail(path, edge)`.

```python
pixel = ctx.asset("pixel")
click = at_ms(725)
capture = sample_wireframe(
    canvas=ctx.canvas,
    during=(start, end),
    project=project,
    width=0.009,
    fidelity=Fidelity(anchors=(beat,)),
    detail_anchors=(click,),
)
lines = capture.images(
    "instrument",
    pixel=pixel,
    fit="corridor",
    fit_px=0.35,
    keep_detail=lambda path, edge: (click,) if path == 3 else (),
)
```

The callback runs once per visible path and edge for each fit. Pieces of a
tapered line and later appearances of the same edge share the choice. Return
captured anchor times only. A primary beat remains protected even when it
coincides with a detail cue. Locked fidelity disallows this selection. Use
`check compare-timeline` at the main hits, between them and near visibility
changes. Fewer protected instants can reduce export size. They also give the
writer more freedom to approximate the movement between beats.
