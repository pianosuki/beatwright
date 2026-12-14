# The Empress

UNDEAD CORPORATION · Mapped by foss

[YouTube](https://www.youtube.com/watch?v=Xm3c6WzAJSQ) ·
[osu! beatmap](https://osu.ppy.sh/beatmapsets/2355444#osu/5071829)

This project animates lyrics, artwork and lighting from a word-level timing
track. The preview, video and osu! storyboard use the same compiled timeline.

[Download the example ZIP](https://github.com/pianosuki/beatwright/releases)
that matches your Beatwright version. Look for
`beatwright-the-empress-VERSION.zip`.

## Requirements

- Linux x86-64, standard CPython 3.15 and Beatwright with the `engine` and
  `editor` extras. See the
  [installation guide](https://github.com/pianosuki/beatwright/blob/main/docs/guides/install.md).
- The original `.osz` from the beatmap link above. The artwork, fonts and lyric
  timing are included.
- FFmpeg with libx264 and AAC, and ffprobe, for video export.

## Setup

Run the commands from `examples/the-empress/` or the extracted example
directory. Choose a new project directory and supply the path to the original
mapset.

```sh
beatwright doctor
project="$HOME/Beatwright/TheEmpress"
python prepare.py /path/to/original.osz "$project"
beatwright timeline compile "$project" --revision current
```

[prepare.py](prepare.py) verifies the recording and saves `empress.ogg` and the
Hollowed EMPRESS difficulty (`beatmap.osu`) in `$project`. It reads the tempo
changes from that difficulty, generates textures from the ten source images,
copies the scene modules and imports the lyric timing.

## Preview

```sh
beatwright preview "$project"
```

Open the printed URL and seek to 42.643 seconds for the first line. The preview
checks the registered timeline's digest and reads it without running the scene
code. Stop the server with Ctrl+C.

For smoother playback, build a playback track and restart the preview. Rebuild
the track after recompiling an edit.

```sh
beatwright build playback "$project" --output "$project/playback" --fps 30
beatwright preview "$project"
```

## Make an edit

Run `beatwright lyrics "$project"` to adjust word timing in the browser, or use
the commands below for a repeatable edit. Start with a fresh copy to compare
against the reference. Stop the preview before recompiling.

Move the third word of the first line, “free”, 111 ms later.

```sh
word=$(beatwright inspect "$project" --json | python -c '
import json, sys
cue = json.load(sys.stdin)["data"]["lyrics"]["phrases"][0]["words"][2]
assert (cue["text"], cue["onset_ms"]) == ("free", 43532)
print(cue["id"])')
beatwright cue move "$project" 111 "$word" --revision current
beatwright timeline compile "$project" --revision current
beatwright preview "$project"
```

“Free” and its lighting now start at 43.643 seconds. The adjacent words still
start at 43.088 and 43.977. Words in the same group fade together.

To undo the edit, stop the preview, move the same word by `-111` ms and
recompile. Keep the original text and word order. The layout and lighting tables
match cues by position.

## Export

Run either command with a fresh output directory. The first exports the entire
storyboard and the second renders five seconds of video.

```sh
beatwright build osu "$project" --output "$project/build/osu"
beatwright build video "$project" --output "$project/build/first-line" \
    --start-ms 42000 --end-ms 47000 --width 960 --height 540 --fps 60
```

For the full video, omit `--start-ms` and `--end-ms` and choose a new output
directory. Allow a few hundred MB of temporary storage in addition to the
exports.

### Export settings

The project uses a 960 × 540 canvas and a 640 × 480 osu! field. `SCALE = 9/8`
projects the coordinates. The renderer bakes text at osu! density and applies
the authored font size through the scale track.

The exporter writes three decimals. Unlocked classes use
`motion_budget="per_track"` to fit position, scale and rotation independently.
Keep the default combined allowance for new projects that need a bound on total
corner movement.

## Verification

The unedited timeline has 227 pages and 7,325 drawables, about 25 MB. Inspect a
single frame without rendering video.

```sh
beatwright timeline frame "$project/timeline" 43570 --json
```

The 1.0.0 reference export includes 830 assets and an 11,537,418-byte `.osb`.
Its SHA-256 is
`bd3e23c9425ad17d69615e785bc5db0378689d2aa3d7be546c33474cffe84d06`. Use a fresh
project for this check.

### Build times

Measured on a Linux laptop with eight logical CPUs. The video measurement covers
only the first line. Render time varies with the number of visible layers.

| Step                              |    Elapsed | Result                     |
| --------------------------------- | ---------: | -------------------------- |
| Prepare                           | 3 min 18 s | All textures generated     |
| First compile                     | 7 min 57 s | 227 pages, 7,325 drawables |
| Compile after moving “free”       | 2 min 44 s | 225 pages reused           |
| Export to osu!                    |  1 min 5 s | 831 files                  |
| Export the five-second clip above | 4 min 34 s | 300 frames                 |

### Troubleshooting

- If the recording digest fails, use the original Ogg from the linked mapset.
- If `load_words` reports a mismatch, compare the first differing cue with the
  supplied table. A different cue count also invalidates the layout.
- If `ctx.font` fails, check that all three font faces are present.
- After a cue edit, compile the timeline again before previewing or exporting.

## Project files

- [artwork/](artwork/) holds the ten source images.
  [template/fonts/](template/fonts/) holds the three fonts and their licenses.
- [template/data/](template/data/) holds the lyric cues, phrase timings and map
  anchors. [inputs.json](inputs.json) records the source digests.
- [template/scenes/](template/scenes/) holds the animation. Start with
  [lines.py](template/scenes/score/lines.py) for the plan for each line,
  [presentation.py](template/scenes/score/presentation.py) for lighting and
  palettes, and [layout.py](template/scenes/score/layout.py) and
  [motion.py](template/scenes/score/motion.py) for placement and animation.
- In the prepared project, `data/lyric_words.json` records the font size,
  texture bounds and position of each word. `data/lyric_lights.json` describes
  the lights masked to the glyphs.

## Credits

See
[credits and licenses](https://github.com/pianosuki/beatwright/blob/main/examples/the-empress/credits.md).
The ZIP includes these credits in `THIRD-PARTY-NOTICES.md`.
