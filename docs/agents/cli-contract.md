# CLI contract

Use `--json` or set `BEATWRIGHT_FORMAT=json` to read results from a script. Read
stdout on exits 0 and 3. On failure, read the error on stderr. See
[Producing a storyboard](../guides/agentic-workflow.md) for a complete workflow.
`tests/test_cli_contract.py` checks both response formats.

For project edits, use `project name DIR "New name" --revision N` or
`project snap DIR 4 --revision N`. Both still accept a settings object as JSON
and report `set-settings` in the envelope. Pass a JSON object if the name starts
with `@` or `{`, or is the single character `-`.

For `project tempo`, pass the entire tempo array and a revision. Changing an
imported tempo map requires `--rationale`. A rejected edit leaves the revision
unchanged.

## Streams

| Stream | Contents                                                              |
| ------ | --------------------------------------------------------------------- |
| stdout | Human summary by default, one JSON result or plan with `--json`       |
| stderr | Diagnostics, progress, error document and extra detail from `-v`      |
| stdin  | `-` reads one JSON value for the arguments that accept `@file` or `-` |

Each command accepts `--json`. A server sends its single readiness event before
it starts waiting for requests. Without JSON, commands print a short summary.
For automation, omit `--verbose` so a traceback cannot follow an error document.

## Success envelope

```json
{"schema_version": 1, "command": "inspect", "ok": true, "data": {}}
```

`command` names the handler after alias resolution. For example, `check archive`
reports `check-archive`. A usage error can name the parser that rejected the
input. Each command defines its own `data` fields.

## Discovery

`guide` returns `data.topics`. Each record has a `topic` key and a `purpose`.
`guide TOPIC --list` returns `data.sections` with `section` and `title`.
`guide TOPIC` and `guide TOPIC --section KEY` return `data.markdown`. The core
wheel includes the guides. For a single task, use `guide paths`,
`guide rulesets` or `guide optimize`. The longer topics `spatial`, `map-rhythm`
and `workflow` also include their chapters. Section keys work in both the
original topic and its chapter. For example,
`guide workflow --section when-a-build-fails` and
`guide troubleshooting --section when-a-build-fails` return the same text. Start
with `guide agent`. For a specific command,
`capabilities timeline compile --json` returns `data.path`, `data.command` and
`data.exit_codes`. Without a path, `capabilities` returns the complete catalog,
including `data.guides`.

`library difficulties MAP` returns the exact names in `data.members`, the first
selection in `data.default` and a Boolean `data.archived`. Only pass
`--difficulty` when the source is an archive.

## Map import

`init --from-osu` returns the saved project plus its absolute `path`.
`data.revision` includes every media and asset edit made during import. A loose
difficulty stays linked to its folder. An archive keeps the selected difficulty
under `sources/mapset/`.

Both `rhythm MAP` and `init --from-osu MAP` accept `--difficulty` with the exact
relative path of a member in an archive. The default is the first `.osu` in
sorted path order. A loose file already selects its difficulty.

`rhythm MAP --start-ms A --end-ms B` reads the half-open song window \[A, B)
without creating a project or executing scene code. The result has `difficulty`,
`counts` (attacks, chords, sustains, releases) and `phrase`. Empty windows with
increasing times succeed. `pulses` gives `count` and `fractional` for distinct
attack times, plus `first_ms`, `last_ms` and `last_fade_room_ms`. The last three
are null when there is no attack. The generated scene clips the final fade
unless `FINISH_LAST_PULSE` is true. The reader accepts native UTF-8 v14
standard, taiko, catch and mania difficulties. Unsupported modes and invalid
windows return `invalid_input`.

Passing both times to `init --from-osu` writes the same phrase to
`data/phrase.json` for any template. The `map-rhythm` template requires
`--from-osu` and both times. It draws one pulse per distinct attack time.
Carry-in notes, releases and subdivisions never start pulses. A window with no
attacks stays blank. The `beat-timing` template follows the tempo instead. All
three templates support direct scene preview and export.

Phrase schema 1 has `schema_version`, `ruleset` (`osu`, `taiko`, `catch` or
`mania`), `source_sha256` of the difficulty bytes, `start_ms`, `end_ms`,
`columns` (null outside mania), `attacks` and `carry_in`. Both lists use song
order with source order for ties. Each note has a zero-based `source_id`,
`time_ms`, `kind` (circle, slider, tap, hold, hit, roll, swell, fruit, stream or
shower), `sound` (raw head or drum object mask), `end_ms` for spans, `sv` for
sliders and streams and a zero-based `column` for mania. Inapplicable fields are
null. Earlier spans that reach the start, including those ending exactly there,
appear only in `carry_in`. Treat IDs as local to one source digest. Chords count
distinct instants with at least two attacks. Sustains require positive overlap.
Releases count span ends inside the window.

For taiko, each note adds a `drum` object. A hit has `side` equal to `centre` or
`rim`. Spans have a null side. The boolean `strong` indicates a finish on a hit
or roll. Only a swell has a non-null `required_hits` count. That count
contributes no extra timed events. A roll contributes a single attack. The taiko
result adds `counts.subdivisions` and `phrase.subdivisions`. Each entry has
`kind` equal to `roll_tick`, a `parent_id` matching the source ordinal, a
zero-based `index` within the roll, and a possibly fractional `time_ms`. Entries
are selected by their own time even if the parent falls outside the window. They
never contribute to attack or chord counts.

Catch also returns `counts.subdivisions` and `phrase.subdivisions`, including an
empty array for a shot of standalone fruit. Each `fruit`, `stream` or `shower`
gives one attack. A stream uses its head sound and adds `head_fruit`,
`repeat_fruit`, `tail_fruit`, `droplet` and `tiny_droplet` entries as
applicable. A shower adds `banana` entries. Each child uses the same
`parent_id`, `index`, `time_ms` and `kind` fields as a roll tick. The index
counts all children of that object in playback order, starting at zero. The
first banana can precede its parent's fractional onset. Select children by their
own song times. A repeat, tail or banana coinciding with a new object leaves the
attack count unchanged.

## Import artwork

`beatwright import art PROJECT ID PATH --revision N` returns one record in
`data.asset`. The JSON envelope names the command `import-art`. Add one or more
`--also ID PATH` pairs to receive all records in input order in `data.assets`.
One successful call advances the revision once. Undo and redo apply to the whole
set. `--replace` permits replacing registered IDs. Duplicate IDs within a call
always fail. A failed validation or stale revision leaves the previous set
intact.

## Review a revised difficulty

`capabilities` lists the four native readers in `data.rulesets`. Each entry
includes the mode number, ruleset, source format, adapter version, attack, span
and subdivision kinds, column support and `map_rhythm` with
`starter: "map-rhythm"` and `requires_attack: false`. Conversion and mods are
unavailable. The optional `--ruleset` on `rhythm` and a windowed
`init --from-osu` requires a matching authored mode. A mismatch gives
`invalid_input` before project creation.

`rhythm` adds `data.capture` with the authored and requested rulesets, source
format, adapter version, archive member (null for a loose difficulty), phrase
digest and record schema version. A windowed import writes the same metadata,
the original v1 phrase and a checksum to `sources/rhythm.json`.

`refresh-rhythm DIRECTORY MAP` compares that original, the local
`data/phrase.json` and a new native capture. DIRECTORY can also be a previous
export. The preview reads data files only. For an archive, the original member
is the default. Supply `--difficulty` to override it or when no member was
recorded. For v1 projects missing the original record, `--base` accepts a loose
original difficulty whose SHA-256 matches the editable phrase.

A successful comparison exits 0 even when `data.clean` is false. Read
`conflicts` before proceeding. `inserted` and `removed` list unmatched attacks,
including both sides of a possible move. `possible_moves` reports unique
unmatched pairs by kind and lane. `changed` lists differences at unique timing,
kind and lane matches. `renumbered` counts those with different IDs. `edits`
lists local attack edits. `subdivisions` reports counts and whether the
generated list changed.

Repeat the call with `--accept REVIEW_SHA256 --output NEW_DIRECTORY` only after
reviewing a clean comparison. Use the digest in `data.review_sha256`. It binds
the inputs and proposed output. An outdated digest, conflict, existing
destination or destination inside DIRECTORY gives `invalid_input`. The export
writes a detached pair of data and source files plus `review.json`. This command
never changes project state or executes scene code. It has no revision argument.

## Failure envelope

```json
{"schema_version": 1, "command": "scene", "ok": false,
 "error": {"code": "scene_build_failed", "message": "scenes/main.py:6: NameError: …",
           "hint": null,
           "details": {"scenes.main": {"scene_file": "scenes/main.py", "line": 6,
                                       "entry": "scenes.main", "message": "NameError: …"}}}}
```

| Field     | Meaning                                                     |
| --------- | ----------------------------------------------------------- |
| `code`    | Stable error identifier                                     |
| `message` | One line, starting with `file:line` when the build knows it |
| `hint`    | The next command to run, or null                            |
| `details` | One record per failed scene entry, when available           |

## Codes

| Code                 | Trigger                                                        | Exit |
| -------------------- | -------------------------------------------------------------- | ---- |
| `invalid_input`      | Bad arguments, unknown fields, a refused option                | 1    |
| `invalid_input`      | Argument parsing failed before dispatch                        | 2    |
| `not_found`          | A named path does not exist                                    | 1    |
| `stale_revision`     | The write's expected revision is not current                   | 4    |
| `stale_timeline`     | The registered compiled timeline no longer matches the project | 1    |
| `missing_media`      | A declared audio, background or source path is absent          | 1    |
| `scene_build_failed` | Project Python raised, timed out or returned an invalid scene  | 1    |
| `unsupported_target` | The delivery target cannot express a construct                 | 1    |
| `internal`           | Unexpected error. Rerun with `--verbose`                       | 70   |

A negative `plan` or `estimate` returns exit 3 and `data.ready: false` on
stdout. Read `data.issue` before proceeding. An osu! estimate that exceeds the
budget reports `data.code` as `budget_exceeded` with the projected bytes, budget
and negative headroom. An unsupported scene reports `unsupported_target`. Run
`plan` for per-scene alternatives. `validate` and `doctor` also use exit 3 for a
negative preflight.

## Exit codes

| Exit | Meaning                                                      |
| ---- | ------------------------------------------------------------ |
| 0    | Success                                                      |
| 1    | A refused operation or failed build. Read `error.code`       |
| 2    | The argument parser rejected the command line                |
| 3    | A check failed in `plan`, `estimate`, `validate` or `doctor` |
| 4    | A revision conflict                                          |
| 70   | An internal error outside the handled set                    |
| 130  | Interrupted                                                  |

## Revision rule

Pass `--revision` when editing project records. The value `current` reads the
revision immediately before the write. A stale revision returns `stale_revision`
without changing the project.

A write takes a lock on the project directory. If a save was interrupted,
Beatwright checks the project identity and revisions before applying
`.transaction.json`. New journals also identify the files the edit started from.
If the records conflict, stop and preserve the journal and both records for
[recovery](../guides/troubleshooting.md#revisions-and-concurrent-edits). If the
checkout is read-only, it reads the last complete pair and leaves the journal
for the next writer.

## Automatic lyric timing

1. Check the recording, tempo changes, first beat and grid with the author. Only
   quantized songs are supported. Use `lyric status LANG --json`
   (`alignment-status`) for `en`, `ja` or `pt-BR`. Report the missing model
   bytes and whether the separate CPU environment is installed.
1. Ask before downloading. With approval, run `lyric setup LANG --json`
   (`alignment-setup`). For offline setup, `--offline --from-dir DIR` needs the
   original model files under the relative names listed in `missing`, a managed
   Python 3.12 and cached dependency wheels.
1. Run
   `lyric align PROJECT SHEET --language LANG --revision N --output NEW.json --json`
   (`align-lyrics`). The output path must be new. Keep it private. The response
   gives the grid divisor and counts of lines, words and flagged words. Omitting
   `--output` adds a new track immediately. Use `--grid 4` for sixteenth notes.
   Use `--recover` only to look for omitted repeats in English or Brazilian
   Portuguese. In Japanese, `[Outro Loop]` before the last line asks the worker
   to check for repetitions of that line.
1. Review the draft in the
   [lyric editor](../guides/timing-lyrics.md#automatic-timing). Flag counts
   measure disagreement between estimates. They do not measure timing accuracy
   against a human performance.

## Readiness event

With `--json`, a server writes one document before it waits for requests.

```json
{"schema_version": 1, "command": "preview", "ok": true,
 "data": {"url": "http://127.0.0.1:8765", "listening": true}}
```

`data.url` is the bound address, including the port the server actually chose.
`lyrics` appends a token for this session (`/?token=...`). Open that URL once to
store the token in an `HttpOnly` cookie. Every subsequent request needs it.

## Code that runs

Review the project before running commands that can execute its Python. That
code runs with your account's permissions. Some commands use a compiled timeline
when available and otherwise build from source.

| Can execute project Python                                                                                                    | Does not                                                                        |
| ----------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------- |
| `preview` without `--timeline`, `scene`, `render-still`, `timeline compile` (`compile-timeline`), `plan`, `estimate`, `build` | `inspect`, `validate`, `lyrics`, `doctor`, `capabilities`, `preview --timeline` |

## Timeline compilation

`beatwright timeline compile PROJECT --revision current --json` publishes a
timeline and advances the project revision. Save `data.timeline_sha256`,
`data.pages`, `data.reused` and `data.timing_ms` when comparing edits. `reused`
counts pages from the previous publication. Even a complete cache hit runs the
project code.

| Field in `timing_ms` | Work measured                                                                                   |
| -------------------- | ----------------------------------------------------------------------------------------------- |
| `timeline_module`    | Run the Python timeline builder, including camera sampling and fitting                          |
| `pages`              | Group items, check the cache, lower new pages and write compressed files                        |
| `verify`             | Check reused pages and open new pages in the native reader, including source and artwork checks |
| `publish`            | Stage and check the copies, then register the timeline                                          |

These elapsed times are rounded to whole milliseconds. Measure the whole CLI
call separately to include process startup, input capture and other scene
modules. Older receipts omit `verify`. Treat missing timings as unknown.

`beatwright project scenes` accepts repeated `--python-dependency PATH` options
and stores them in `scene_build.python_dependencies`. Paths may be absolute or
relative to the project. Each path must be outside the project and name a
top-level importable `.py` file, a native module file for this interpreter, or a
regular package directory with `__init__.py`. The directory is captured under
the external input budget, excluding Python bytecode. Links inside it are
rejected. Names must be unique and cannot shadow project source roots,
Beatwright or standard library modules. Declared names resolve from the worker's
capture. Declare other local package imports individually. Omitting the option
preserves the existing list. `--clear-python-dependencies` restores ordinary
environment imports for those names.

Beatwright records the native engine digest and the installed distribution names
and versions. A different engine, even at the same version, invalidates the
registration. Adding an unrelated package can trigger a recompile. Use a
dedicated environment for repeat builds. Changes to the captured bytes make a
registered timeline stale. If a declared dependency cannot be captured,
`inspect` sets `timeline.stale` and planning and delivery return
`stale_timeline` unless explicitly overridden. A new compile can reuse pages
whose authored records and capture producer still match.
`beatwright timeline verify` checks the saved artifact against its supplied
hash. The JSON envelope reports `verify-timeline`.

## Playback checks

`check playback PROJECT [TRACK] [--at-ms N] --json` checks a track against the
current registered image timeline. The default path is `PROJECT/playback`. A
stale registration returns `stale_timeline`. Recompile before checking again. If
the animation changed, rebuild the track. A mismatched track or damaged page
returns `invalid_input`.

The result reports `verified`, `pages`, `frames`, `fps` and `duration_ms`.
`timeline_manifest_sha256` pins the full compile. `timeline_content_sha256`
identifies its sampled animation. A recompile that reuses every animation page
can keep the second hash. The browser accepts either identifier in the track's
`timeline_sha256` field. `playback_manifest_sha256` identifies the track
manifest itself.

`sample` is null unless you request a time inside the track (end exclusive). The
selected page uses the nearest stored frame, with ties going forward and the
last frame held to the end of the page. Compare `requested_ms` with `sample_ms`.
Each drawable lists an asset index, opacity and RGBA bytes. The check covers
page hashes, time ranges and record boundaries. A browser test is still needed
to evaluate rendering speed and caching.

## Package verification

`build osu PROJECT --output DELIVERY --package-to FILE.osz` takes an explicit
new filename. `--package` uses the storyboard stem beside the delivery. Choose
one form. Both check the archive path before replacing a delivery.
`build osu PROJECT --check` runs the planner and `--measure` runs the estimator.
Both preflights leave the requested delivery untouched.

`check archive PROJECT DELIVERY FILE.osz` compares archive members with the
current source and the files in the delivery manifest. If packaging omitted an
old storyboard, repeat `--replace-source-storyboard` during verification. A
successful result has `verified: true`, `archive`, `sha256`, `bytes`, `files`,
`storyboard_sha256` and `source_storyboards_omitted`. A mismatch fails.
Verification does not run the game. Use `check compare` on the build folder for
native and exported pixel comparisons.

## Mapset budget

`beatwright check budget SET --json` returns `measure-set`. Use a trusted,
stationary copy with at least one top-level `.osu` and at most one `.osb`. Every
regular file except dotfiles and files below dot directories contributes to the
total. Keep personal files and reports outside the stage. The scanner rejects
links, special files and case-insensitive name collisions. Limits are 16384
entries and 1 GiB unpacked across both directories.

- `--delivery PACKAGE` adds one top-level storyboard and optional PNGs under
  `sb/` from a separate directory. Remove old sprites from the staged copy
  first.
- `--raw-limit BYTES` and `--archive-limit BYTES` provide independent, optional
  budgets. Read `data.raw` and `data.archive`. Each has `bytes`, `limit_bytes`
  and `margin_bytes`. An omitted limit and its margin are null. A negative
  margin means the measured size exceeds that limit. **Check `data.fits` even on
  exit 0.** It uses only measured sizes and supplied limits.
- `data.files` counts files. `data.raw_by_kind` groups unpacked bytes.
  `data.members` maps names to `bytes`, `compressed_bytes` and `sha256`. Member
  sizes exclude ZIP overhead. `data.archive` includes that overhead, the
  complete SHA-256 and a nullable `path`. The archive uses sorted names, fixed
  metadata and DEFLATE level 6. Compression libraries can differ.
  `--archive OUT.osz` keeps it at a new path outside both input directories.
- `data.content_sha256` identifies the staged set independently of compression.
  Start a SHA-256 with the ASCII bytes `beatwright-set-v1` followed by a zero
  byte. For each name in sorted order, append the UTF-8 name, a zero byte and
  the 32 raw bytes of that file's SHA-256.
- `data.save_projection` is null unless you request `--project-save`. The
  `stable_linear_v1` model estimates the original storyboard and projected save
  sizes in `source_bytes` and `projected_bytes`, with a breakdown in `changes`.
  The nested `raw` recalculates only the unpacked budget. The model expects an
  unsaved centered Background sprite export with the original layer comments,
  fixed-point values up to four places and nonoverlapping linear tracks.
  Unsupported syntax fails the request.

Two editor saves supplied the rewrite rules. Keep the stage unchanged, save a
copy in the target editor and compare it with
[check save](#editor-save-comparison). This command cannot determine a server
limit or test an upload.

## Flat sprite preview

`beatwright check render PACKAGE TIME_MS OUT.png --linear --json` returns
`render-delivery` with the output `path` and `time_ms`. Supply a **new** PNG
path. Use `--width` for a multiple of 16 from 16 to 3840. The default is 1280 ×
720\. Omit both flags to use the regular project package renderer.

Use a trusted, unchanged folder with exactly one top-level storyboard. The
linear reader accepts the [save comparison](#editor-save-comparison) syntax for
Background, Centre sprites. It reads visible PNGs in file order and blends them
over black. Paths may contain letters from the ASCII alphabet, digits, hyphens,
underscores and folders followed by a `.png` extension. Links are rejected.
Limits per preview are 1024 static PNGs, 4096 pixels per side, 64 MiB encoded
and 16777216 pixels decoded. The rasterizer caps scanlines and pixel work per
frame.

This command runs no project code. The offline sampler includes both lifetime
endpoints. Compare a few instants on either side of a cut. Filtering, timing and
clipping can differ in a client. Check performance there separately.

## Delivery experiment

`beatwright check experiment SET BASELINE CANDIDATE BRIEF.json REVIEW --json`
compares two **linear sprite packages** against one media stage. Use three
separate, unchanged folders with the layout described under
[mapset budget](#mapset-budget). Supply a fresh review directory outside all
three. The comparison reads the exported commands and PNGs without loading a
Beatwright project. It never edits either package or launches a client.

1. Run `beatwright check budget SET --delivery BASELINE --json`. Check the
   contents, keep the approved copies and put `data.content_sha256` in the
   brief. Pin this value once. A mismatch means you need to investigate the
   change to the baseline or media.

1. Describe one change and name the cues to protect. For example, this brief
   requires exactly the same pixels on a seven-millisecond accent and allows a
   small channel change on the pan. The limit is illustrative.

   ```json
   {
     "version": 1,
     "reference_sha256": "replace with the approved content SHA-256",
     "change": "Remove repeated colour keys on the distant grid",
     "width": 640,
     "clients": ["stable", "lazer"],
     "limits": {
       "raw_bytes": {"max": 2000000, "kind": "hard", "source": "author brief"},
       "commands": {"max": 5000, "kind": "advisory", "source": "previous test"}
     },
     "cues": [
       {"id": "pulse", "times_ms": [70, 71, 75, 78, 79], "max_pixels": 0},
       {"id": "pan", "window_ms": [0, 160, 40], "threshold": 2, "max_pixels": 0}
     ]
   }
   ```

1. Read `data.verdict`, `failed_limits`, `failed_cues`, `advisory_overruns` and
   `next_step`. The command name in the envelope is `delivery-experiment`. A
   completed comparison exits 0 even on `reject`. An invalid input, a stale
   baseline or an incomplete frame scan fails without a new review.

1. Open `data.path` to switch between corresponding images. `data.report` names
   the JSON evidence with inventories, profiles, measurements and frame hashes.
   The surface behind an absent sprite is black. A matching picture does not
   prove equivalent motion outside the chosen samples.

1. Use `--project-save` to record a separate estimate for both original exports.
   Use `--measurements RUNS.json` to include client evidence. Each repeat needs
   a new output path.

### Brief fields

- The UTF-8 input is limited to 64 KiB. Version 1 rejects duplicate and unknown
  fields. Supply a lowercase 64-digit hex reference, a change description up to
  1024 printable characters and 1 to 64 distinct cue IDs up to 128 characters.
- `width` defaults to 1280. Use 16 through 1920 in steps of 16. All views are
  16:9. Limit the union of times to 64 frames and 64 million pixels per package.
  Dense frames can hit the linear sampler limits earlier.
- Use increasing integer `times_ms` or `window_ms` with first, last and positive
  step in milliseconds. The latter always includes the last instant. Times range
  from 0 to 2147483647. At each sample count the pixels whose largest absolute
  RGB channel difference **exceeds** `threshold` (0 through 255, default 0). A
  count above `max_pixels` fails that cue. Omit `max_pixels` to observe the cue
  without rejecting a candidate for it.
- Optional `limits` cover `raw_bytes`, `archive_bytes`, `storyboard_bytes`,
  `commands`, `sprites`, `peak_sprites`, `peak_live_commands` and
  `peak_command_starts`. Supply a nonnegative integer `max`, a `kind` of `hard`
  or `advisory` and the `source` of that limit. The first two include the stage.
  With `--project-save`, `projected_raw_bytes` also includes the stage and
  applies the stable size estimate. The remaining limits measure the storyboard.
  Deltas are candidate minus baseline. The margin is the limit minus the
  measured candidate value.

A failed cue or hard overrun returns `reject`. Otherwise incomplete measurements
for requested clients give `needs_playback`. The remaining verdict, `review`,
asks for a human comparison. None of these promotes a candidate.

Optional `playback_limits` name a requested client and the statistic to check.
Use the same `max`, `kind` and `source` fields. Give a positive maximum in
milliseconds, up to one day. A hard miss rejects the candidate. Matching
baseline and candidate runs are required even for an absolute limit. Without
them, `met` is null. The client still needs testing.

```json
{
  "clients": ["stable"],
  "playback_limits": {
    "stable": {
      "cold_load_median_ms": {"max": 15000, "kind": "hard", "source": "author"},
      "frame_intervals_p95_ms": {"max": 16.67, "kind": "advisory", "source": "60 fps target"}
    }
  }
}
```

The other available statistics are `cold_load_p95_ms` and
`frame_intervals_median_ms`. The result reports candidate values, margins and
the original limits under `playback_limits`.

### Playback measurements

The optional `clients` array accepts up to 16 distinct labels, each up to 64
characters. Omitted clients request no measurements. The optional UTF-8
measurements file contains a JSON array up to 4 MiB. Use one row per requested
client and measured set. The following illustrative row records a failed
attempt. Replace the labels, conditions and digest with your own.

```json
[
  {
    "client": "stable",
    "set_sha256": "replace with baseline_sha256 or candidate_sha256",
    "build": "client build",
    "machine": "test machine, OS, CPU, GPU, driver and power profile",
    "render_settings": "renderer, resolution, display mode, limiter and skin",
    "protocol": "timer, cold reset, load start and end events, capture method",
    "window_ms": [132000, 135000, 145000],
    "cold_load": {"count": 5, "median_ms": 5100, "p95_ms": 5520},
    "frame_intervals": "interrupted"
  }
]
```

Record warm-up start, measurement start and exclusive end in song milliseconds.
Keep the full storyboard loaded throughout playback. For each phase supply
`count`, `median_ms` and `p95_ms`, or use `null` for missing and `"interrupted"`
for unfinished work. Use elapsed milliseconds. Sort the samples, average the two
central values for an even median and take p95 at one-based rank
`ceil(0.95 × count)`. Up to 1000 cold loads and 1000000 intervals are accepted.
Repeat measurements under identical conditions and summarize the pooled
observations.

`playback.clients` records each phase as `comparable` only when both summaries
are present and all five declared conditions match. Otherwise it reports
`conditions_differ` or `unknown`. A missing run cannot establish a speedup. For
comparable phases, `cold_load_delta` and `frame_intervals_delta` each give the
baseline, candidate and signed delta in milliseconds for `median_ms` and
`p95_ms`. Unavailable deltas are null. Equal digests share evidence. Unknown
digests or conflicting records fail the comparison. A client that rewrites files
needs another scan and comparison against those saved copies.

## Delivery search

Use `beatwright check optimize SET BASELINE BRIEF.json OUTPUT --json` to try
smaller exports. It takes the same [brief](#brief-fields), media stage and flat
linear sprite package as [check experiment](#delivery-experiment). Start with a
fresh output directory outside both inputs. No author code or game runs.

```sh
beatwright check optimize media original brief.json trials \
  --protect-ms 70 79 --merge-motion 0.5 --round-motion 0.25 --project-save --json
```

The first trial removes all-white colour tracks when other commands already
cover the sprite's lifetime. It also joins adjacent moves on the same straight
path at the same velocity. The exact trial rejects any changed pixel at a
sampled time. This can happen at a texture edge when floating-point arithmetic
rounds an interpolated position differently. Each additional trial starts over
from the approved file and applies the same white-track check. Choose up to four
more trials.

- `--merge-motion UNITS` joins consecutive linear moves. The fitter tries up to
  64 moves in order and stops at the first failed join. It skips gaps, jumps,
  instant moves and coordinates outside ±100000 or finer than four decimals.
- `--round-motion UNITS` keeps the position keys and tries whole coordinates at
  shared endpoints. It rounds the axis with the smaller error first and only
  changes a value if the spelling gets shorter on both sides of the join.

Use positive tolerances up to 16 with at most four decimal places. The limit
applies to two-dimensional position error in osu! units on a 480-unit-high
screen. The difference between two linear paths is linear between original keys,
so checking each key bounds the full interval. This compares against the
supplied file. It excludes earlier projection error and client rounding. Sprites
with unordered or overlapping position commands stay unchanged. The save
projection has stricter input requirements and may reject such a file.

### Scope and limits

- Repeat `--protect-ms START END` for up to 64 inclusive intervals. Every
  command touching one stays intact. A cue with zero threshold and zero allowed
  pixels also pins each sampled instant. Use the interval flag to protect the
  time between those samples.
- For source costs, pass `label="room / ceiling"` to `SpriteStream.sprite` and
  `labels_path=Path("labels.json")` to `write_new`. Keep the labels outside the
  package. Pass `--labels labels.json` to the search. The version 1 file holds
  `storyboard_sha256` and one string or null per declaration in `labels`. The
  text before the first `/` names the scene. Use up to 4096 groups.
- Repeat `--only-feature NAME` to limit changes to matching labels, or
  `--protect-feature NAME` to lock them. Use the full label. Unmatched names, a
  stale set digest or mismatched labels stop the search.
- The default `--max-seconds 600` checks elapsed time before each trial. A
  running trial can finish later. `--max-output-mib 2048` limits the combined
  output. The search reserves room for an uncompressed copy and pictures before
  starting a trial and checks final bytes before publishing. Allow temporary
  space for ZIP measurement. Use 1 to 86400 seconds and 1 to 8192 MiB. The
  search holds two sampled exports at a time under the existing
  [reader limits](#flat-sprite-preview).
- `--measurements RUNS.json` takes [client records](#playback-measurements) for
  the reference and any completed candidate digests. To add measurements later,
  compare an individual package with `check experiment` or repeat the same
  search in a new folder.

### Reading a search result

The envelope command is `optimize-delivery`. Open `data.path` for the table and
`data.report` for the saved result. `candidates` lists every completed trial,
including rejections. Its `package`, `review` and `report` paths are relative to
the output directory. `same_as` names duplicate content. `stopped` and `pending`
distinguish a partial search. If a partial run does not reach a previously
measured candidate, `unmatched_measurements` lists the unused digests. A
complete search rejects unknown digests. An invalid input or failure before the
first trial leaves no new review.

Each trial's report includes the [comparison](#delivery-experiment) and a
`reduction` record. `scenes` and `features` show original bytes, sprites and
commands, plus bytes saved and commands removed. `other_bytes` covers section
headers and comments. `max_error` covers the fitted tracks. `worst_ms` and
`worst_sprite` locate the largest nonzero drift by time and zero-based
declaration index. `sampled_max_error` comes from decoding visible sprites at
the requested times.

`inspect_first` suggests a distinct candidate that passed all hard limits and
cues. It prefers fewer advisory misses, then fewer changed pixels across the
samples, less position error and fewer unpacked bytes. It can be null. Read
`next_step` and the candidate verdict before acting. Only the author can approve
a change. To undo a trial, keep using the untouched baseline.

## Storyboard profile

`beatwright check profile BOARD.osb --json` returns `profile-delivery`. It needs
the engine and reads one regular file without executing project Python or
opening artwork. The result measures the exact bytes read, including line
endings and any UTF-8 BOM. It does not certify playback or upload acceptance.

- `source_bytes` and `sha256` identify the input. `sprites` counts declarations,
  `commands` counts written command lines and `segments` counts intervals after
  expanding shorthand.
- Each peak has integer `value` and `at_ms`. Ties select the earliest instant.
  `peak_sprites` counts overlapping lifetimes from the earliest command start up
  to but excluding the last expanded end. A zero-length lifetime contributes no
  live sprite. Alpha and off-screen position do not affect this count.
- `peak_live_commands` sums the complete written command lists of those live
  sprites. `peak_command_starts` counts written starts, including instantaneous
  commands, in the busiest second aligned to the song clock. Its `at_ms` is the
  beginning of that second.

The reader accepts UTF-8 Events files with centered Background or Foreground
sprites and LoopOnce animations, commands `M MX MY V S R F C`, easing IDs
`0 4 12 13 17`, and nonnegative integer times through 2147483647 ms. It rejects
unsupported records, including loops and triggers, with `invalid_input`. Names
are opaque. The scan does not validate asset paths or files. Limits are 256 MiB
per file, 256 KiB per line including its terminator, 262144 declarations,
8388608 commands and 4096 points per command. These limits apply only to this
streaming scan. Import and rendering keep their own limits.

## Editor save comparison

`beatwright check save BEFORE.osb AFTER.osb --json` returns `compare-save`. Use
a saved copy of the original for the first argument. The engine reads two
regular files without loading artwork or running project Python. Success means
both files were compared to the end. Always check `data.equivalent`.

The comparison preserves sprite order, layer, origin, position, asset path case
and each property's command order. Independent properties may change places. It
treats quoted and unquoted paths and either slash direction as equivalent. An
omitted end time or value repeats the start. Numbers compare as exact decimals,
including signed zero and exponent notation. No tolerance, rounding to a
player's precision or testing for hidden sprites applies.

- `before` and `after` report `sha256`, `source_bytes`, `sprites`, `commands`,
  `sprite_paths_with_backslashes`, `omitted_end_times` and `omitted_end_values`.
- `changes` counts changed headers, added or removed sprites, and commands
  changed, added or removed `by_property` on paired sprites. Matching uses
  position, so a single insertion can make later records differ.
- Formatting counts cover reordered channels of equal lengths, path spelling,
  header numbers, omissions and `numeric_format_only` commands whose numbers
  have different spellings after expansion.
- `changes.first_difference` is null for equivalent tracks. Otherwise, inspect
  `kind`, the one-based `sprite`, and, for commands, `property` and the
  one-based `command` within it. The order is header, F, R, V, M, C. Each
  available side gives a one-based source `line`, a zero-based `byte_offset` in
  the unindented record, up to 160 UTF-8 bytes of `text` and a `truncated` flag.
  The absent side of an addition or deletion is null.
  `changes.first_numeric_formatting` uses the same shape for the first
  equivalent number rewrite.

Use flat UTF-8 `[Events]` exports with named Sprite headers and one space before
each linear (`0`) F, R, V, M or C command. Supply a full start tuple and
optionally a full end tuple. Include at least one sprite and at least one
command per sprite. Animation, other properties, loops, shorthand with multiple
intervals and other event types return `invalid_input`. A syntax error
identifies the file and line. A missing file returns `not_found`.

Limits per input are 256 MiB, 256 KiB per line, 262144 sprites and 8388608
commands. Each sprite can store 65536 commands and 8 MiB of command text. Times
must be integers from 0 to 2147483647 ms. Numeric fields take up to 128 bytes
with exponents between -10000 and 10000. An equivalent result says nothing about
textures, the rendered picture, upload acceptance or frame rate.

## Timeline comparison

`check compare-timeline PROJECT DELIVERY --json` reads the registered timeline
and the isolated osu! delivery. Pass `--at-ms` once per explicit checkpoint (1
to 128 nonnegative integer milliseconds). This replaces automatic selection,
sorts the instants and evaluates duplicates once. Combining these flags with
`--max-frames` returns `invalid_input`. Automatic selection accepts 2 to 128
frames, defaults to 24 and includes pooled visibility boundaries.

Success means that the comparison ran. Inspect every entry in `data.frames`.
`sprite_count` counts matched visible pairs. `authored_only` gives unmatched
author IDs and `delivered_only` gives unmatched texture paths. A zero
`worst_displacement` with unmatched sprites cannot certify a delivery. The
metric measures matched quad corners, without testing color, filtering,
blending, or player performance. The half-open lifetime convention excludes the
end of a nonempty window.

For a longer scan, choose one of the following inputs in place of `--at-ms` and
`--max-frames`.

- `--checkpoints TIMES.json` reads a JSON array of absolute integer song
  milliseconds. The file limit is 1 MiB.
- `--attacks PHRASE.json` reads onsets from a v1 phrase up to 64 MiB. Each
  attack time rounds to the nearest millisecond with ties to even. Carry-in
  spans, releases and generated subdivisions add no checkpoints. The result
  includes `data.attacks.ruleset`, `phrase_sha256` and `worst_rounding_ms`. The
  phrase supplies times only. Check that it belongs to the shot.

Both scans accept 1 to 65,536 entries before deduplication. Times must lie
between 0 and 2,147,483,647 ms inclusive. Entries are sorted and evaluated once
per distinct millisecond. The reader loads one delivery and timeline. It keeps
up to 16 MiB of command lookup tables for long tracks and scans other tracks
directly. This allowance excludes the source commands, sprites, artwork and
timeline evaluator.

The scan returns a summary in `data`. There is no inline `frames` array.

- `requested_count` counts input entries and `checked_count` counts unique
  times. `compared_frames` counts times with visible pairs. `matched_pairs`
  counts all pairs at those times.
- Check `unmatched_frames`, `authored_only_count` and `delivered_only_count` for
  visibility differences. `first_unmatched_ms` is null if none occurred.
- `median_displacement`, `p95_displacement` and `worst_displacement` summarize
  the maximum displacement per frame with a visible pair, in canvas pixels.
  Values use the same six decimal places as individual frames. The median
  averages the two middle values for an even count. The 95th percentile uses
  nearest rank. `worst_time_ms` and `worst_sprite` identify the first maximum.
  All five fields are null if there were no visible pairs.
- `timeline_manifest_sha256` and `delivery_manifest_sha256` identify the
  compared manifests. `checkpoints_sha256` hashes the sorted unique times as a
  compact JSON array with no whitespace or final newline.

Add `--frames-out FILE` to either scan to save the exact individual frames as
JSON Lines, one object per time. Choose a new filename outside the delivery in
an existing directory. The file limit is 64 MiB. The output path and SHA-256 are
in `frames_out` and `frames_sha256`, both null when omitted. A changed delivery,
a changed timeline registration or manifest, an invalid input or an oversized
report stops publication. A completed scan can still have unmatched sprites or
zero visible pairs.
