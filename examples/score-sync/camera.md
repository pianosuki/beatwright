# Camera and render paths

Generate the full project as described in the
[example guide](README.md#full-render). The commands below use a project
directory named `full`.

## Change the camera

In `full/scenes/main.py`, change `ORBIT_SWEEP = 0.84` to `ORBIT_SWEEP = 0.42`.
This halves the camera's sideways sweep. The score stays in sync.

```sh
beatwright timeline compile full --revision current --json
beatwright build video full --output full/build/video-narrow --width 960 --height 540 --fps 30 --end-ms 20000
```

Compare `full/build/video-narrow/video.mp4` with the original render at five and
fifteen seconds, where the sideways swing peaks.

## Check the camera

`projection(duration)` in `scenes/main.py` returns a callable `WorldProjection`.
Python chooses the camera and shapes at each moment. Rust clips the geometry and
prepares rectangles for the motion sampler. Call the projection with a time in
milliseconds to inspect individual edges by path and segment number.

Run `python -B check_projection.py` from the extracted directory. The
[comparison](check_projection.py) uses Geomotif as an independent reference for
the Rust projector. It checks original indices and every bit of each projected
endpoint, then compares the captured paths. On success, the JSON includes
`"ok":true` and the median projection time for each implementation. Both use the
same dense drawing, built before timing starts.

The [scene](template/scenes/animation.py) defines the moving geometry once in
`world`. The sprite version calls `project_edges` to keep the source indices.
The [path version](paths.py) calls `frame.project` to record the projected
strokes in Rust and avoid returning each endpoint to Python. The
[motion check](measure.py) still uses Geomotif's camera for its reference
corners.

## Measure a change

After changing `ORBIT_SWEEP`, run the compile twice and keep both JSON receipts.

```sh
beatwright timeline compile full --revision current --json
```

The second compile should reuse the pages and return the same `timeline_sha256`.
`timing_ms.timeline_module` includes the camera projection and fitting. Restore
the original sweep and recompile to compare with measurements for the original
orbit.

Run the [camera check](measure.py) from the extracted directory with the same
interpreter you used for the scene.

```sh
python -B measure.py
```

The JSON gives the number of projections, retained times, CPU seconds, segment
counts and corner errors in logical pixels. The first two fits share a regular
capture. The third uses the adaptive camera. The independent check projects all
628 edges every 12.5 ms and at each of the 90 distinct note onsets. It expects
one uninterrupted image per edge and linear motion. You can run it without a
project, audio or export.

## Keep the triplets in osu!

At 96 BPM a beat lasts 625 ms. The second note of the opening triplet falls at
625/3 ms. The sprite timeline keeps that time until export. Its
`Fidelity(time_tolerance_ms=0.5)` lets the osu! writer place that note at 208
ms. It checks for collisions and reports the largest change in
`worst_time_error_ms`. The time allowance is independent of the pixel tolerance.

Try rounding the exported values to reduce the storyboard size. Keep the
original export for comparison before changing the project's osu! profile.

```sh
beatwright build osu full --output full/build/osu
beatwright project profile full osu '{"number_precision":4}' --revision current
beatwright build osu full --output full/build/osu-compact
beatwright check profile full/build/osu-compact/beatwright.osb --json
beatwright check compare-timeline full full/build/osu-compact --at-ms 0 --at-ms 208 --at-ms 10000 --at-ms 13438 --at-ms 19999 --json
```

Check the longest strokes and thinnest lines after rounding. A small angular
change can move a distant tip.

## Render the connected paths

Use a second directory to compare the same orbit and music in both renderers.
This version paints connected strokes with tapered ends.

```sh
python -B start.py concert --paths
beatwright timeline frame concert/timeline 209 --json
beatwright build video concert --output concert/build/film --width 1280 --height 720 --fps 60
```

The movie has 1,200 frames. The timeline saves another 49 samples for notes
between frames. At 209 ms the inspection command reports `"sample_ms": "625/3"`,
the exact time of the second note. With the editor installed,
`beatwright preview concert` reopens the saved motion without running the scene.
Use the movie for full-speed playback. To export a storyboard, use the sprite
project from [Full render](README.md#full-render). Both projects use the same
`world()` function. Change `NATIVE_PATHS` in a project's `scenes/main.py` and
recompile to switch its representation in place.

For a standalone still at the top of the orbit, run
`python -B paths.py orbit-midpoint.pgm --ms 10000`. The [script](paths.py) also
writes raw grayscale frames to stdout with `--stream`.
