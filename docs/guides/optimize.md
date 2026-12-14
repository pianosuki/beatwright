# Optimize an osu! storyboard

Compare a smaller export against the original at specific song times. Work
outside the game folder. Keep the original export and media unchanged.

## Measure the baseline

Prepare two directories.

- `media/` holds a copy of the mapset, including a top-level `.osu` file, the
  recording, background and hitsounds. Exclude the old storyboard and its
  sprites. Keep reports outside this directory.
- `original/` holds one `.osb` and its `sb/` directory. For a small test, copy
  `hinge/hinge.osb` and `hinge/sb/` from the
  [projected line example](direct-sprites.md). Leave out its preview PNGs.

```sh
beatwright check budget media --delivery original --json > baseline.json
beatwright check profile original/*.osb --json
```

Check `data.members` in `baseline.json` before accepting the baseline.
`data.raw.bytes` counts unpacked bytes and `data.archive.bytes` measures the
ZIP. The [profile](../agents/cli-contract.md#storyboard-profile) identifies peak
sprite overlap and the busiest second. Measure load time and frame rate in each
client.

## Optimize a working osu! delivery

The [optimizer](../agents/cli-contract.md#delivery-search) accepts flat, linear
sprite packages. This example protects the midpoint of the one-second line
animation. For a full map, substitute the cue times and limits you need.

Save this as `brief.py` and run `python brief.py` once. The digest identifies
the approved media and storyboard together. If either changes, review the inputs
again before updating the digest.

```python
import json
from pathlib import Path

baseline = json.loads(Path("baseline.json").read_text())["data"]
brief = {
    "version": 1,
    "reference_sha256": baseline["content_sha256"],
    "change": "Reduce position keys and preserve the midpoint.",
    "width": 640,
    "clients": ["stable", "lazer"],
    "cues": [
        {"id": "midpoint", "times_ms": [500], "max_pixels": 0},
        {"id": "motion", "window_ms": [0, 1000, 40], "threshold": 2},
    ],
}
with Path("brief.json").open("x") as output:
    json.dump(brief, output)
```

Run a [search](../agents/cli-contract.md#scope-and-limits) with a fresh output
directory. The protected interval covers 480 to 520 ms.

```sh
beatwright check optimize media original brief.json trials \
  --protect-ms 480 520 --merge-motion 0.5 --round-motion 0.25 --json
```

Open `trials/index.html`. Compare the exact trial, merged position keys and
rounded coordinates. Inspect changed pixels at each cue and the time of worst
drift. A successful command can still report `reject` or `needs_playback`. The
original package remains unchanged.

For the line in `hinge.osb`, merging kept all 32 commands. Rounding reduced the
storyboard from 1,154 to 1,130 bytes. The largest position change was 0.2 px at
380 ms. Check the 500 ms comparison too. The two images should be identical at
the protected midpoint.

For a labeled export, use `--labels labels.json --only-feature "room / ceiling"`
to restrict a search to one feature. To compare a separate export named
`lighter` against the same baseline, reuse the brief.

```sh
beatwright check experiment media original lighter brief.json review-01 --json
```

## Compare candidates

1. Record the source revision, export settings and one change per candidate.
   Keep short clips of a quiet passage, the busiest passage and a transition.
   Add any [limits and protected cues](../agents/cli-contract.md#brief-fields)
   to the brief before testing. Mark an unverified upload allowance as an
   estimate.
1. Check `data.fits` in the budget report and compare the margins against both
   limits. A successful scan can report `false`. If the editor rewrites the
   file, repeat the measurement and run
   `beatwright check save original.osb saved.osb --json`. Inspect
   `data.equivalent` and `data.changes.first_difference`. The
   [save comparison](../agents/cli-contract.md#editor-save-comparison) covers a
   subset of the storyboard format.
1. Compare the exported frames at the same song times. For flat sprites use
   [`check render --linear`](../agents/cli-contract.md#flat-sprite-preview).
   [Test in osu!](audition-in-osu.md) at normal speed. Record the client build,
   hardware, resolution, frame limiter and sample window. Keep missing
   measurements unknown.
1. Keep each trial separate. If two candidates trade quality for performance,
   compare matching clips alongside their costs before choosing one.

| Symptom                  | First experiment                                               | Check                                                        |
| ------------------------ | -------------------------------------------------------------- | ------------------------------------------------------------ |
| Set too large            | Remove unused assets and refit low-contrast motion             | Repack the same set and check edge drift                     |
| Slow first load          | Reduce repeated short sprite lifetimes in one scene            | Time loading separately from playback and record peak memory |
| Slow even on quiet shots | Keep the quiet shot identical and simplify a distant scene     | Compare frame times in the unchanged shot                    |
| Slow only at a peak      | Reduce distant subdivisions or transparent coverage there      | Check slow frames and silhouettes through the camera move    |
| A surface pops           | Clip its edges individually and overlap the detail transitions | Watch both ends of the transition in both camera directions  |

An export that fits can still run slowly. A fast preview leaves client
performance unknown. Keep results from each client separate. The
[performance measurements](../architecture/performance.md#osu-delivery-checks)
explain the remaining measurement limits.

## Check a compiled image timeline

Use the following checks when you have a Beatwright project with a compiled
image timeline and its own exported package. A direct sprite export has no
corresponding timeline.

### Recheck the exact moment

To investigate a disappearing wall, save the times around the cut with the
candidate. Reuse the same times for the baseline and every build.

```sh
beatwright check compare-timeline project build/candidate --json \
  --at-ms 195125 --at-ms 195126 --at-ms 195127
```

First check both unmatched lists in each frame. Compare corner displacement only
after accounting for missing sprites. Verify the expected sprites are present
even when the lists are empty. Several identical declarations can become
ambiguous after a deletion. Inspect those as a group. Record the timeline
digest, the emitted bytes and the actual sample times with the
[comparison result](../agents/cli-contract.md#timeline-comparison).

### Check a whole phrase

For a map-driven scene, start with the editable phrase. This checks each
distinct attack time once, including chords. It skips tails, repeat points and
generated cues. To check motion between hits, supply a JSON list of times in a
second pass.

```sh
beatwright check compare-timeline project build/candidate --json \
  --attacks project/data/phrase.json --frames-out attacks.jsonl
beatwright check compare-timeline project build/candidate --json \
  --checkpoints times.json --frames-out motion.jsonl
```

Read `unmatched_frames` and `compared_frames` before comparing displacement. If
a line disappears, inspect the record at `first_unmatched_ms`. A shot with no
visible pairs has no measured error. When comparing two builds, match
`checkpoints_sha256` and retain both manifest hashes. Keep JSON Lines for the
cuts that need investigation. Omit `--frames-out` when a summary suffices. The
[scan contract](../agents/cli-contract.md#timeline-comparison) gives limits and
rounding rules.

## Time a timeline edit

These checks require a project with a registered timeline. Replace `PROJECT`
with its directory.

Run `beatwright timeline compile PROJECT --revision current --json` on a working
copy. Make one change, compile again, then repeat with no edits. Keep all three
[receipts](../agents/cli-contract.md#timeline-compilation). Check the page
counts and timeline hashes before interpreting timings. An unchanged
deterministic project should reproduce the same digest.

If most time goes into `timeline_module` even with every page reused, measure
how often the scene samples the camera. If `pages` dominates after one edit,
look at how many drawables depend on it. For an export precision experiment,
keep the compiled timeline fixed and compare separate output directories.

If a trusted scene needs longer than the six-second default, check its loops and
sample count first. Raise the time limit for this project with
`beatwright project scenes PROJECT scenes.main --build-seconds 180 --revision current`.
That example assumes one entry and the default source roots. Repeat the
project's actual entries and any custom roots when you run it. Existing byte
limits carry over. Recompile and record the new timing.

For [batch projection](projection.md#project-world-paths-in-rust), compare a
dense pose and a near-plane crossing against the geometry provider. Record edge
indices, depths and endpoint scales. Time geometry generation, capture and
rendering separately. If using Geomotif, run the
[camera check](../../examples/score-sync/camera.md#check-the-camera) in the same
Python environment as the project.

When editing Geomotif in a separate checkout, declare its package directory
alongside the project's scene entries.

```sh
beatwright project scenes PROJECT scenes.main --revision current \
  --python-dependency /work/geomotif/src/geomotif
```

Import `geomotif` as usual in the scene. The worker uses the captured package,
and `inspect` reports the registered timeline as stale after a package edit.
Recompile before planning delivery. For a standalone native author extension,
pass the path to its compiled module file. Use a package directory if the
extension needs files shipped beside it. Repeat the option for all captured
dependencies. See the
[capture contract](../agents/cli-contract.md#timeline-compilation).

For a [native path study](paths.md#render-connected-paths), keep the capture in
the author process. Record its digest, byte count and actual sample times.
Inspect the ordered IDs at each join. Test at least one backwards seek. Compare
a [named edit](paths.md#edit-one-sample) to a fresh capture, then verify the
previous and following samples still match.
