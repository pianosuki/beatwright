# First scene

Move a blue rectangle for two seconds, change its color and export the result as
a video and an osu! storyboard. [Install](install.md) the engine and editor. You
can start with an empty directory and no music.

## Create the project

```sh
beatwright init first-scene --name "First scene"
```

`init` writes `project.json`, `lyrics.json`, `scenes/main.py` and a
`.gitignore`. For a project with music, choose a source when you run `init`.

- `--audio /path/to/song.wav` links to a recording in place. For the lyric
  editor,
  [copy it into the project and relink it](timing-lyrics.md#the-recording).
- `--from-osu` imports timing and metadata from an `.osz` archive or an
  extracted `.osu` difficulty. Both copy any audio and background files they
  find. Beatwright extracts an archive into the project. For a loose difficulty,
  keep the original map folder in place.

To animate the notes, see [Animate a beatmap phrase](beatmap-phrase.md).

## Read the generated scene

Open `first-scene/scenes/main.py`. In `build`, the rectangle's `during` interval
starts at 0 and ends at 2000 ms. Its `tween` moves the center of the rectangle
from 100 logical pixels left of the canvas center to 100 pixels right.

## Preview

Preview runs the project's Python with your account's permissions. Review
unfamiliar code before using `--trust`. You can run `inspect`, `validate` and
`lyrics` without executing the project's code.

```sh
beatwright preview first-scene --trust
```

Open the printed address and seek to `0:01`. The rectangle should be centered.
Change `fill` from `"#4488ff"` to `"#ff4488"` and save. The rectangle should
turn pink. If the edit fails, the preview keeps the last good scene and shows
the file and line to fix. Stop the preview with Ctrl+C.

## Export

Video needs FFmpeg and FFprobe with H.264 and AAC support. You can run the two
storyboard commands without them.

```sh
beatwright build video first-scene --output first-scene/build/video
beatwright build osu first-scene --check
beatwright build osu first-scene --output first-scene/build/osu
```

Play `first-scene/build/video/video.mp4`. In `first-scene/build/osu`, look for
`beatwright.osb` and its `sb/` artwork. The `--check` command plans the
storyboard without writing files. A scene can work in preview or video and still
exceed osu!'s limits. In that case the plan names the operation that failed.

The
[authoring guide](https://github.com/pianosuki/beatwright/blob/main/docs/guides/authoring.md)
covers timing, text, artwork and compiled timelines.
[Preview and export](https://github.com/pianosuki/beatwright/blob/main/docs/guides/preview-and-export.md)
covers every delivery command and the playback track.

## Follow the tempo

```sh
beatwright init beats --template beat-timing --bpm 120
beatwright preview beats --trust
```

A vertical bar appears on each beat. At 120 BPM the eight bars take four
seconds. Try a second project at 60 BPM and compare. Each bar now lasts one
second. To use a map's tempo, replace `--bpm 120` with
`--from-osu "../song/Hard.osu"`. Set `START_MS` in `scenes/main.py` to the song
time of a beat. A capture window selects map events and can start between beats,
so set `START_MS` separately.

To try a different tempo in one imported project, run
`beatwright inspect beats --json`. Save the `data.project.tempo_map` array as
`tempo.json`. Change the first entry’s `quarter_ms` to `"375"` for 160 BPM. Keep
the other entries and supply a reason for changing the imported tempo.

```sh
beatwright project tempo beats @tempo.json --revision current \
  --rationale "Try eight bars at 160 BPM"
beatwright build osu beats --check
```

At 128 BPM a beat lasts 468.75 ms. Preview and video preserve these times. If
the osu! check reports a fractional boundary, choose integer millisecond anchors
for that export. Keep the original tempo when matching the song.
