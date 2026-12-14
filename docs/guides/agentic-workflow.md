# Producing a storyboard

Create a project, check what osu! can render and export a test build. Use a
working directory outside the song folder. Replace `PROJECT` with the project
path in each command. [Install Beatwright](install.md) with the engine. Add the
editor for browser preview.

For a short automation example, use the
[agent quickstart](../agents/quickstart.md). Run
`beatwright guide workflow --list` for offline sections. For a command's
arguments, use `beatwright capabilities check archive --json`.

Check the [CLI contract](../agents/cli-contract.md) before parsing results. With
`--json`, read stdout on exits 0 and 3 and stderr on other failures. See
[Troubleshooting](troubleshooting.md) for error codes and recovery.

## Check the environment

```sh
beatwright doctor
```

For automation, add `--json`. In `data.checks`, check `python.supported` and
`shared_engine.available`. Use `ready.preview` for the local preview,
`ready.render` for rendering and `ready.video` for MP4. An unsupported
interpreter or broken engine gives exit 3. A missing engine gives exit 0 and an
install command.

## Create the project

Choose one command. For a first run without a map or recording, use the
`beat-timing` template. Use a new directory for each project.

```sh
beatwright init PROJECT --name "Title" --audio /path/to/song.wav
beatwright init PROJECT --name "Title" --from-osu /path/to/map.osz
beatwright init PROJECT --template beat-timing --bpm 120
beatwright init PROJECT --from-osu MAP --template map-rhythm --start-ms 60000 --end-ms 68000
```

After creation, run `beatwright doctor PROJECT` to check the project media. If
you used `beat-timing`, [check the build](#check-before-building) and preview
it. For a map, follow [Animate a beatmap phrase](beatmap-phrase.md) to make a
video excerpt and check the storyboard.

1. Run `beatwright library difficulties MAP.osz --json` for an archive. Use the
   same `--difficulty` member for `rhythm` and `init`. If omitted, Beatwright
   selects the first difficulty in sorted path order.
1. Inspect `beatwright rhythm MAP --start-ms A --end-ms B --json`. Check the
   difficulty, ruleset, counts and notes carried into the window. Use those
   times for `init` and compare `data/phrase.json` with `data.phrase`.
1. Keep the project outside the song folder. Archive imports store the mapset in
   `sources/mapset/`. A loose difficulty stays linked to its original folder, so
   leave it available during builds. Both forms copy available audio and
   backgrounds to `media/`. A scene with its own artwork can work without a
   background. Use `data.revision` from `init` for the next write.

For mode-specific events such as roll ticks and fruit inside streams, see
[Read notes by ruleset](rulesets.md).

`--template scene` (the default) writes one tweened rectangle.
`--template beat-timing` writes eight tempo-synced bars. Both compile without
external media. `--template map-rhythm` flashes once per distinct attack time
and stays blank during rests. Edit `PULSE_MS` in `scenes/main.py` to adjust the
fade. All three templates build directly from the scene.

For an update, find the native reader in `capabilities` and use
`refresh-rhythm PROJECT MAP --json`. Review edits, conflicts and possible moves.
Only a clean preview can produce a
[separate pair of files](beatmap-phrase.md#when-the-mapper-changes-a-difficulty).
Keep the baseline with its matching edited phrase.

## Import artwork

Use one call for images that belong together. Replace `REVISION` with the
current revision from `beatwright inspect PROJECT --json`
(`data.project.revision`).

```sh
beatwright import art PROJECT cover cover.jpg --also logo logo.png --revision REVISION --json
```

Check `data.assets` in input order and use `data.revision` for the next edit. A
single image without `--also` returns `data.asset`. If validation fails, fix the
input and retry the group. If the revision changed, inspect the project before
retrying. One undo removes both registrations.

## Write the scene

A scene module defines `build(ctx) -> Scene`. The vocabulary and units are in
[Authoring](authoring.md).

- Times are exact milliseconds from the project start. `at_ms(750)` is 0.75 s. A
  fraction may be a `Fraction` or a string such as `"1000/3"`. Keep the exact
  song clock when placing notes. For a sprite timeline, set an explicit
  [time allowance](../reference/fidelity.md#beats-between-milliseconds) if the
  osu! writer needs to round fractional command times. Record
  `worst_time_error_ms` when the writer reports a shift.
- The canvas origin is the top-left corner. A rectangle or image is positioned
  by its center. Position text by its baseline.
- Every drawable needs a `during=(start, end)` window.
- Siblings draw in ascending `order`. Tuple position breaks ties.
- Preview, video and osu! export use a registered compiled timeline in
  preference to the scene.

Refer to imported artwork by ID, for example `ctx.asset("cover")`. For a custom
font, run
`beatwright import font PROJECT heading artwork/Heading.ttf --revision REVISION`
with the latest revision and use `ctx.font("heading")`.

## Check before building

| Question                        | Command                     | Nonzero means                       |
| ------------------------------- | --------------------------- | ----------------------------------- |
| Do the records and media exist? | `validate PROJECT`          | Exit 3 returns a list of issues     |
| Does the scene compile?         | `scene list PROJECT`        | Python error with the file and line |
| Can osu! deliver it?            | `plan PROJECT --target osu` | Exit 3 returns the plan on stdout   |

`validate` reads project records and media without importing scene modules.
`scene list` compiles the scene set without compiling the timeline. `plan`
builds the scene set and reports what the target can express.

## Preview

```sh
beatwright preview PROJECT --trust --json
```

Review the scene before using `--trust`. Preview can run Python with your
permissions. The server prints one readiness document before waiting for
requests.

```json
{"schema_version": 1, "command": "preview", "ok": true,
 "data": {"url": "http://127.0.0.1:8765", "listening": true}}
```

Read the address from `data.url`. The page polls `/api/preview-state`. Its
`build.current`, `build.building`, `errors` (with `scene_file`, `line` and
`message`), `revision` and `scenes` are the same diagnostics the CLI reports,
plus the last good generation while a rebuild fails.

## Deliver

Choose the output you need. A playback track requires a compiled image timeline.
Connected paths support video and native preview. For osu! export, use a scene
or a compiled image timeline.

```sh
beatwright build osu PROJECT --output PROJECT/build/osu
beatwright build video PROJECT --output PROJECT/build/video
beatwright build playback PROJECT --output PROJECT/playback
beatwright check playback PROJECT --at-ms 250 --json
```

If osu! cannot reproduce the scene, `plan PROJECT --target osu` exits 3 and
writes the full report to stdout with `ready: false`. Read `issues` and each
operation's `classification`, `reason`, `source_path` and `alternatives`. Choose
one of the proposed changes before rebuilding.

- For `compiled_timeline`, declare the timeline module and compile it. This lets
  you move images.
- For `supply_portable_author_variant`, rewrite the unsupported part of the
  scene using operations the target can export.
- For `video`, render the scene as a movie.

`--direct-only` refuses any construct that needs a static raster. For a pulse
scene with fractional times, review the
[rounding policy](beatmap-phrase.md#fractional-times) before changing anything.

For an imported map, choose a fresh filename with
`beatwright build osu PROJECT --output PROJECT/build/v2 --package-to take-2.osz`.
Alternatively, package a reviewed build with
`beatwright package osu PROJECT PROJECT/build/v2 take-2.osz`. Then run
`beatwright check archive PROJECT PROJECT/build/v2 take-2.osz --json`. If the
source included a previous storyboard, add `--replace-source-storyboard` to both
packaging and verification only if you intend to omit it. Compare pixels against
the original build folder to keep its manifest available. Record the archive
SHA-256 with the comparison results. `--budget-bytes` bounds the projected
mapset size, including the original media. `estimate PROJECT --target osu`
measures the actual bytes in a disposable build.
`estimate PROJECT --target video` counts the exact frames and projects the size
from a bounded encoded sample, so it names its basis.

For a large package, [measure the delivery](optimize.md) before changing the
scene. For stale files and failed checks, see
[Troubleshooting](troubleshooting.md).
