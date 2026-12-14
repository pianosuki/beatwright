# Use Beatwright from an agent

If you use a coding agent, open a folder where it can create a project.
[Install Beatwright](../guides/install.md) and give the agent a short request
like this one.

> Read `beatwright guide agent`. Create a new eight-second animation at 120 BPM.
> Make a white ring expand on each beat and change direction every four beats.
> Render an MP4 for me to review. Keep the source files so I can ask for
> changes.

For a real song, give the agent the recording or beatmap path and a time range.
Ask for a short preview before rendering the whole song.

## Find commands

Run `beatwright guide` to list offline topics. To inspect a command, pass its
name and subcommand to `capabilities`, as in
`beatwright capabilities timeline compile --json`. Use
`beatwright guide contract --list` to find a section of the JSON reference.

## Before editing

- Run `beatwright doctor --json`. Check `data.checks.ready.render` or
  `data.checks.ready.video` for the intended output. A missing engine can still
  give exit 0. For a live preview, check `data.checks.ready.preview`.
- On an existing project, read `beatwright inspect PROJECT --json` and
  `beatwright validate PROJECT --json`. Review unfamiliar project code before
  running it. Compiling, rendering and export can run Python as your user.
- Work outside the song folder. Use a separate output folder and archive name
  for each version you want to keep.

## Start from a map

```sh
beatwright library difficulties "Song.osz" --json
beatwright rhythm "Song.osz" --difficulty "Hard.osu" --start-ms 1000 --end-ms 6000 --json
beatwright init pulses --from-osu "Song.osz" --difficulty "Hard.osu" --template map-rhythm --start-ms 1000 --end-ms 6000 --json
```

Replace the member name with one from `data.members`. For a loose difficulty,
use the file path and omit `--difficulty`. Check the ruleset, `data.counts` and
`data.pulses`. An attack exactly at the end falls outside the window. Each chord
contributes one pulse. In `pulses/scenes/main.py`, set `PULSE_MS`, `COLOR` and
`FINISH_LAST_PULSE`. By default, the cutoff clips the last fade. Set
`FINISH_LAST_PULSE = True` to finish it without selecting more notes. See
`beatwright guide map-rhythm`.

## Change an existing project

Pass the revision you read in `data.project.revision` to each managed edit. For
revision 2, run `beatwright project snap pulses 4 --revision 2 --json`. On exit
4, inspect again and compare the other writer's edit before retrying.
`--revision current` skips that comparison.

Editing a scene file does not advance the revision. If `data.timeline.stale` is
true, recompile with `beatwright timeline compile PROJECT --revision N --json`.
A registered timeline takes priority over the live scene. In Python, reopen a
replaced timeline and repeat the samples you need. See
`beatwright guide python`.

For a playback track, rebuild with
`beatwright build playback PROJECT --output PROJECT/playback`. Verify the pages
and sample a stored frame with
`beatwright check playback PROJECT --at-ms 250 --json`.

## Check and deliver

```sh
beatwright plan pulses --target osu --direct-only --json
beatwright build osu pulses --direct-only --output pulses/build/v1 --package-to take-1.osz --json
beatwright check compare pulses pulses/build/v1 1000 --json
beatwright check archive pulses pulses/build/v1 take-1.osz --json
```

Run each step after checking the previous result. Use actual song times for an
attack, a fade and a rest. Check the pixel differences in the comparison.
`check archive` compares each file with the source mapset and the reviewed
export. Verify each draft before editing again. Later edits can make the old
export stale. Keep the returned SHA-256 with your report. Client loading, frame
rate and upload limits still require separate evidence.

## Read the result

- Exit 0 returns a result on stdout. Inspect any verdict in `data`.
- Exit 3 means a check failed. Read the report in `data` on stdout.
- Other failures write an error on stderr. Check `error.code`, `error.message`,
  `error.hint` and any `error.details`. For recovery steps, run
  `beatwright guide workflow --section when-a-build-fails`.
