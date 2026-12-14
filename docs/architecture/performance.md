# Performance

Run `make bench` on an idle machine or start **Extended checks** in GitHub
Actions. The benchmark uses a small project and fails when a measurement misses
its budget. Measure full-song production builds separately using the
[release checklist](../guides/release-checklist.md).

## Budgets

| Row                            | Budget    | Measurement                                        |
| ------------------------------ | --------- | -------------------------------------------------- |
| `beatwright --version`         | ≤ 0.35 s  | Best of three invocations                          |
| CLI imports                    | ≤ 0.30 s  | One `python -c "import beatwright.cli"` invocation |
| First still                    | ≤ 9 s     | Best of two SVG stills on the bench project        |
| `beatwright plan --target osu` | ≤ 15 s    | Best of two runs on the bench project              |
| Timeline frames                | ≥ 1.7 fps | Twelve frames at 960 × 540                         |

The frame row measures sampling, SVG composition, a raster worker launch per
frame and RGBA readback. It stops before FFmpeg encoding.

## Image imports

```sh
uv run --no-sync python tools/bench.py --image-project /path/to/TheEmpress --json
```

The benchmark registers the prepared project's existing PNGs in two temporary
projects, one image at a time and in a single batch. It reports wall time, CPU
time, revisions, undo depth and `project.json` bytes. It compares the resulting
records and checks undo and redo outside the timed section. A batch uses one
undo entry. Individual imports can evict earlier edits at the history limit.
Texture generation, timeline compilation and rendering are separate costs.

## Browser playback

```sh
BEATWRIGHT_BENCH_HEADED=1 node tools/bench-preview.mjs PROJECT
```

Check `player` for `playback track` and `renderer` for the hardware GPU when
measuring a track. Software WebGL can have a much lower frame rate. The browser
runs muted. `audioAdvanceMs` and `p95AudioVisualDriftMs` use the media clock and
exclude speaker latency. CI tests browser behavior separately.

## Implementation

- `beatwright build video` assigns one contiguous frame range to each worker and
  serializes timeline page access. `BEATWRIGHT_VIDEO_WORKERS` defaults to the
  smaller of four and the CPU count. The pool is also capped by the frame count.
  Workers pipe frames to FFmpeg and store encoded chunks on disk.
- The flat image raster worker returns straight-alpha RGBA using the PNG
  encoder's alpha conversion. The reader checks for four bytes per pixel.
  Connected path timelines send YUV420p. Ordinary scenes send PNGs.
- With a verified engine, sampled image extents can be computed in Rust. They
  use the Python proof's outward rounding and collapsed-image checks. The Python
  bounds code also handles text, rectangles and structural bounds.
- Scene preview polls file metadata every 0.5 s while inputs stay unchanged.
  `/api/preview-state` returns 304 for a matching ETag. Playback tracks prefetch
  the next page.

## Known limits

- `beatwright plan` can reuse a report keyed by the captured inputs and engine,
  after running scene Python. The scene build dominates plan time in The
  Empress.
- `beatwright timeline compile` captures the input tree more than once and runs
  the timeline builder even when it can reuse every image page. Compare
  `data.reused`, `data.timeline_sha256` and `data.timing_ms` in the
  [compile receipt](../agents/cli-contract.md#timeline-compilation). The
  [Score Sync camera edit](../../examples/score-sync/camera.md#measure-a-change)
  shows how to measure a changed and unchanged build.
- [The Empress build timings](../../examples/the-empress/README.md#build-times)
  cover a prepared full-song project and a five-second video export.

## Spatial benchmarks

The [Score Sync projection check](../../examples/score-sync/check_projection.py)
compares source indices, endpoint bits and captured path digests against
Geomotif across 30 cases, including perspective and orthographic near-plane
crossings. On one Linux x86-64 run with the versions pinned by the example, the
median of seven runs per route was 40.4 ms for Geomotif and 5.8 ms for
`project_edges`. Each run returned 4,624 visible edges from 6,144 prebuilt
vertices. This times projection and tuple construction.

The [20-second Score Sync motion check](../../examples/score-sync/measure.py)
uses an independent Geomotif camera to check all four corners of each of 628
strokes. It measures 1,600 times on a 12.5 ms grid plus 52 off-grid note onsets.
Each fit uses a 0.65 logical-pixel allowance at retained samples. Mean error
averages the worst corner of each stroke at each measured time.

| Fit                                 | Camera calls | Retained times | Curve segments | Worst error (px) | Mean error (px) |
| ----------------------------------- | -----------: | -------------: | -------------: | ---------------: | --------------: |
| Split, 100 ms                       |          283 |            283 |        191,516 |            1.610 |           0.090 |
| Corridor, 100 ms                    |          283 |            283 |        186,723 |            1.610 |           0.092 |
| Corridor, 100 ms with 0.5 px probes |        1,277 |            320 |        188,081 |            0.633 |           0.087 |

The regular fits miss the turn at 550 ms by 1.610 px. With probes the largest
measured error is 0.633 px at 14,250 ms. The maximum across the 90 exact onsets
is below 6e-13 px for all three fits. These are measurements of the fitted
curves before compilation or export. In this example 60 of the 90 onsets need
[rounding for osu!](../reference/fidelity.md#beats-between-milliseconds). The 60
fps path timeline stores 49 additional samples between its 1,200 video frames.

In a separate eight-second study with 628 images and a 0.36 px delivery
allowance, readback measured corner error against each export's compiled source.
The following byte counts cover only the `.osb`. Packed bytes use raw DEFLATE at
level 6.

| Export                               | Raw bytes | Packed bytes | Worst readback error (px) |
| ------------------------------------ | --------: | -----------: | ------------------------: |
| Regular split, default precision     | 7,661,102 |    2,198,955 |                  0.119974 |
| Adaptive corridor, default precision | 7,567,532 |    2,226,918 |                  0.114495 |
| Adaptive corridor, four decimals     | 4,173,038 |    1,208,491 |                  0.114548 |

Readback checked 83 times for the regular fit and 89 for each adaptive fit, with
628 matched pairs at each time. Both adaptive exports had 92,488 commands. Their
order, times, easing, color and opacity agreed. Across each sprite's linear
tracks, the sum of the largest center shift, half-size vector change and angle
change times maximum corner radius bounded the extra rounding error below 0.006
logical px. Client playback was unmeasured.

## osu! delivery checks

`beatwright check profile` scans the storyboard in one native call, with the GIL
released. It counts lifetimes, commands on live sprites and command starts per
second without storing a Python object for each command. Time and visibility
rules, accepted syntax and scan limits are in the
[profile contract](../agents/cli-contract.md#storyboard-profile). These counts
measure workload. They leave load time, resident memory and client frame
intervals unmeasured.

`beatwright check save` checks numeric tracks, declaration order and command
order within each property. Independent properties can change places.
`beatwright check budget` measures unpacked set bytes, archive bytes and
per-entry sizes. Where supported, `--project-save` estimates the raw size of a
stable editor rewrite. See the
[editor-save contract](../agents/cli-contract.md#editor-save-comparison) and
[mapset budget contract](../agents/cli-contract.md#mapset-budget).

The Edge of the World storyboard exported 65,190 sprites and 1,190,616 commands.
The osu!stable editor save reduced the `.osb` from 45,840,064 to 45,808,596
bytes, preserving the numeric tracks and saving 31,468 bytes.

Fit accuracy varies by shot. The submitted build uses a fit factor of 3.035. Use
`--factor` to try another value from 1 to 6. The report measures individual
channels at retained times after formatting. It excludes skipped visits, gaps
between samples and client rasterization. See the
[storyboard fitting guide](../../examples/edge-of-the-world/storyboard.md#change-the-fit).

The submitted cut peaked at 3,047 live sprites at 289,824 ms, with 96,471
commands across their lifetimes. The busiest second began at 137,000 ms and had
32,117 command starts. See the
[submitted profile](../../examples/edge-of-the-world/submitted-profile.json).

The original staged set was 55,240,291 raw bytes and 19,777,543 archive bytes.
Both totals include the staged media. See the
[mapset measurements](../../examples/edge-of-the-world/storyboard.md#measure-the-mapset).

`beatwright check experiment` compares two flat linear sprite packages against
the same media and pinned brief. `beatwright check optimize` tries white-track
removal and position merge or rounding on that same format. Rust scans one
sprite at a time, checks fixed-point position error at original keys and checks
both input streams against the baseline digest. Each trial starts from the
approved export. Labels can select or protect features, and time intervals can
pin commands. Geometry changes belong in the project. These tools report the
results and leave candidate approval to the author. See the
[experiment contract](../agents/cli-contract.md#delivery-experiment) and
[search limits](../agents/cli-contract.md#scope-and-limits).

## Compare playback in osu!

To test a change in distant geometry or coverage, export it from the source
project and compare against the pinned package. Check the affected shots at the
same song times, including cuts and protected cues. Record per-entry raw and
compressed bytes, total archive size, cold load time, peak resident memory and
steady playback frame intervals independently.

Run client measurements with the full storyboard loaded, using the same build,
machine, render settings, protocol and time window for both exports. Measure
cold load separately from steady playback and include the median and p95 in
milliseconds. Pass the results with `--measurements`. The comparison reports
missing or interrupted runs as unknown. Offline readback gives evidence at the
chosen samples. See the
[playback measurement contract](../agents/cli-contract.md#playback-measurements).
