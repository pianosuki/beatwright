# Animate a beatmap phrase

The `map-rhythm` template flashes a rectangle once per distinct attack time.
Choose a few seconds of a native v14 difficulty in any of the four built-in
modes. A simultaneous chord gives one pulse. A slider repeat, a roll tick or a
hold already in progress gives none. The rectangle stays at the center of the
canvas regardless of where the mapper placed the notes.

## Make the first cut

Use a copy of the map folder. Keep the recording next to the difficulty and work
in a separate directory outside that folder. Replace the example path and the
two times below. Times are integer milliseconds from the start of the recording.
This example runs from 1:00 to just before 1:08.

```sh
map="../song/Artist - Title (Mapper) [Hard].osu"
start=60000
end=68000
beatwright rhythm "$map" --start-ms "$start" --end-ms "$end"
beatwright init pulses --from-osu "$map" --template map-rhythm --start-ms "$start" --end-ms "$end"
beatwright build video pulses --output pulses/build/cut --start-ms "$start" --end-ms "$end" --width 960 --height 540 --fps 30
```

To list the exact names in an archive, run
`beatwright library difficulties "Song.osz" --json`. Use one of `data.members`
as `--difficulty`. The first name is the default.

Open `pulses/build/cut/video.mp4`. If you see a long wait before the first
image, check that you gave the same window to both commands. The video begins on
the first frame at or after the start time. Its manifest records the frame
window and audio source. The storyboard keeps the original song times.

Install the engine wheel for rendering. For a movie with sound, check
`beatwright doctor pulses` and confirm the project has its recording. A missing
background is fine. With an archive, pass the same member path to both commands,
for example `--difficulty "keys/4K.osu"`. If you omit it, Beatwright picks the
first difficulty in sorted path order. Check the name and ruleset in the rhythm
report. Beatwright reads the authored mode without applying mods or converting
the map.

## Change one thing

Open `pulses/scenes/main.py`. Change `PULSE_MS` from 120 to 240 and repeat the
video command with `--output pulses/build/long`. Each pulse now fades twice as
slowly unless the next note or the end of the window cuts it short.

The end time excludes attacks at that instant. If a note starts at 67999 ms and
the window ends at 68000 ms, its pulse lasts only 1 ms. Set
`FINISH_LAST_PULSE = True` in the scene to give that note the full 240 ms. Keep
the original capture. Extend only the video export to `--end-ms 68239`. A new
attack at 68000 ms stays out of the shot. Leave the setting off when another
scene takes over immediately at the cut.

`beatwright rhythm ... --json` reports distinct onsets in `data.pulses.count`
and how much time the final fade has in `data.pulses.last_fade_room_ms`. To
change the color, edit `COLOR` in the generated scene.

Compare with [the tempo example](first-scene.md#follow-the-tempo). Use the same
map and set its `START_MS` to the time of a beat. Find a rest and an offbeat
note. The bars advance on beats, even through rests. The pulse follows the
offbeat note.

For other effects, [read the captured notes](rulesets.md) in Python. For slider
geometry and jump order, see [Measure beatmap patterns](map-figures.md).

## Check the storyboard

```sh
beatwright build osu pulses --output pulses/build/board
beatwright check profile pulses/build/board/*.osb --json
beatwright check compare pulses pulses/build/board "$start" --json
beatwright check render pulses/build/board "$start" pulses/build/start.png
```

Keep the exported `sb/` textures alongside the storyboard. The profile counts
bytes and commands. Try a mapped onset and a rest in place of `"$start"` in the
last two commands. The comparison measures pixel differences between the Python
scene and the exported board.

To keep two versions of an imported map, give each archive its own filename.
After reviewing the build above, save the new take with
`beatwright package osu pulses pulses/build/board take-2.osz`. Pick an unused
name. To build and package together, use
`beatwright build osu pulses --output pulses/build/v2 --package-to take-2.osz`.
Beatwright checks that the archive name is free before replacing a delivery.

Use `beatwright check archive pulses pulses/build/board take-2.osz --json` to
verify the contents against the selected song folder and current delivery.
Verify each draft before you edit the project again. Save the SHA-256 with the
draft so you can check it later, even after the scene changes. Use the original
build directory for pixel comparisons. It contains the manifest that tells
Beatwright how to render the exported sprites. The archive contains only files
needed by osu!.

## Fractional times

The pulse scene uses the captured attack times. Direct rectangle commands need
whole milliseconds. If `data.pulses.fractional` is positive, try
`beatwright build osu pulses --check --direct-only --json`. Look for a refusal
in the plan before delivering.

To round just the visual pulses, change `times = phrase.pulse_times()` in a copy
of your scene to `times = phrase.pulse_times(rounding="nearest")`. An attack at
211.25 ms moves to 211 ms. A tie at 211.5 ms moves forward to 212 ms. This
leaves the recorded phrase and the map untouched.

A chord already counts once. If distinct attacks round to the same time,
Beatwright stops and names the millisecond. Use
`phrase.pulse_times(rounding="nearest", collisions="merge")` only after deciding
one pulse is appropriate. Rounding past the last included millisecond also stops
the build. Check the capture window before changing it, or keep exact times for
video. Compare the rounded scene with the export.

## When the mapper changes a difficulty

Compilation uses the saved phrase. It never opens a map to update that phrase. A
new import also saves the original cues in `sources/rhythm.json`. Leave that
file untouched and edit `data/phrase.json`. To check another version of the same
difficulty, run a preview.

```sh
beatwright refresh-rhythm pulses "../song/Hard revised.osu" --json
```

Check `data.inserted`, `removed`, `changed` and `edits`. Suppose you gave the
snare at 62 seconds a clap and the mapper inserted a circle at 61 seconds. The
snare now has a different source ID. Beatwright carries the clap to the unique
circle at 62 seconds. On mania maps the key must also match. If the mapper moved
the snare, check `possible_moves`. Those pairs are suggestions only. Two changes
to the same field, duplicate candidates for an edited note and edits to
generated cues on a revised chart need a human decision.

If `data.clean` is true, use the returned `data.review_sha256` to export a copy.

```sh
beatwright refresh-rhythm pulses "../song/Hard revised.osu" --output next --accept REVIEW_SHA256
```

The new directory contains the proposed `data/phrase.json`, the matching
`sources/rhythm.json` and `review.json`. You can preview another revision
against `next`. To adopt a pair, back up both existing files, copy both new
files into a working copy of the project and recompile. Check audio, timing
points and map links separately. The command leaves them alone. If there are
conflicts, compare the new `beatwright rhythm` result with the edits in a
working copy and review again. For an older v1 project without a saved baseline,
add `--base ORIGINAL.osu` on both calls. Its bytes must match the original
source digest.

## Check a compiled timeline

If you wrote a timeline for your own shot, use `check compare-timeline` on that
project and its export. The built-in pulse scene skips this step.

To check every mapped attack, pass the captured phrase. A five-note chord needs
one comparison. The report counts all five input notes.

```sh
beatwright check compare-timeline shot shot/build/board \
  --attacks shot/data/phrase.json --frames-out attacks.jsonl
```

A slider head can land perfectly while its string slips between beats. To check
those gaps, write a list of song times. This example samples the same window at
60 frames per second, plus the last visible millisecond.

```python
import json
from pathlib import Path

score = json.loads(Path("shot/data/phrase.json").read_text())
start, end = score["start_ms"], score["end_ms"]
count = ((end - start) * 60 + 999) // 1000
times = {start + round(i * 1000 / 60) for i in range(count)}
times.add(end - 1)
Path("times.json").write_text(json.dumps(sorted(times)))
```

```sh
beatwright check compare-timeline shot shot/build/board \
  --checkpoints times.json --frames-out motion.jsonl
```

The command returns a summary. Each line of `motion.jsonl` holds one frame.
Start with any unmatched sprites. Then use `worst_time_ms` to inspect the
largest displacement. Keep the same `times.json` for each candidate and choose a
new output filename. See the
[comparison contract](https://github.com/pianosuki/beatwright/blob/main/docs/agents/cli-contract.md#timeline-comparison)
for limits.

## If something goes wrong

- If there are no circles or slider heads, check the difficulty and song times.
  A tail inside the window can belong to a head that happened earlier.
- For a blank scene, check `beatwright rhythm` for attacks inside the selected
  window. A rest or a hold that began before the cut can leave the entire window
  blank. Confirm the video window matches the import window.
- If there is no sound, run `beatwright doctor pulses` and check the recording
  path. A map without its recording can still render a silent video.
