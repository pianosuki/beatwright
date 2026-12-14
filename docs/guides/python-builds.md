# Build from Python

Use Python to create a project, compile its timeline, check a few frames and
export the result. The CLI calls the same build functions. Compiling runs the
project's Python code. Only build projects you trust.

## Compile and sample

[Install both wheels](install.md). Run this script in an empty directory. It
creates the scene file and the image for a two-second fade.

```python
from pathlib import Path

from PIL import Image

from beatwright.build import compile_timeline, configure_timeline_build
from beatwright.frames import open_timeline
from beatwright.project import init_project
from beatwright.project.assets import import_image

folder = Path("fade")
project = init_project(folder, "Fade", scaffold=True)
(folder / "scenes/timeline.py").write_text(
    """from beatwright.author import BuildContext, Image, Timeline, Transform, at_ms, curve, tween


def build_timeline(ctx: BuildContext) -> Timeline:
    start, end = at_ms(0), at_ms(2000)
    square = Image(
        "compiled", (start, end), width=144, height=144,
        asset=ctx.asset("square"),
        transform=Transform(position=ctx.canvas.center),
        opacity=curve(0, (tween(start, at_ms(500), 0, 1), tween(at_ms(1500), end, 1, 0))),
    )
    return Timeline(ctx.canvas, (square,))
""",
    encoding="utf-8",
)
square = folder / "square.png"
Image.new("RGBA", (128, 128), "orange").save(square)
art = import_image(folder, project["revision"], "square", square)
setup = configure_timeline_build(folder, art["revision"], "scenes.timeline")
result = compile_timeline(folder, setup["revision"])

with open_timeline(folder / "timeline", expected_sha256=result["timeline_sha256"]) as frames:
    for ms in (250, 1000):
        print(ms, frames.sample(ms)["drawables"][0]["opacity"])
```

The square is half visible at 250 ms and fully visible at 1000 ms. The reader
keeps its index and recent pages in memory. Use one reader for a series of
frames. For exact times between milliseconds, pass a `fractions.Fraction`.

Each edit returns a revision. Pass it to the next edit. The compiler returns the
new revision, the manifest SHA-256, page and artwork counts, warnings and
timings. Image timelines report `drawables`. Connected paths report `samples`
and `runs`.

## Export

Append these lines to the script. Video requires FFmpeg. The preview looks for
the playback track in `fade/playback`.

```python
from beatwright.build import export_osu, export_playback, export_video

export_osu(folder, folder / "build/osu")
export_video(folder, folder / "build/video", width=640, height=360, fps=30)
export_playback(folder, folder / "playback", fps=30)
```

Look for `beatwright.osb` and its textures under `fade/build/osu` and
`video.mp4` under `fade/build/video`. Keep other files out of generated folders.
Beatwright checks the previous export before replacing it. An omitted video or
osu! option inherits the project's saved setting.

To deliver the exact compile you inspected, pass both
`timeline=folder / "timeline"` and `timeline_sha256=result["timeline_sha256"]`
to each export. Otherwise Beatwright uses the current registered timeline.
Without a registered timeline, video and osu! can build the scenes directly.
Playback requires a compiled image timeline. See [connected paths](paths.md) for
video and [wireframes](spatial.md) for sprites.

## Check playback

Run `beatwright check playback fade --at-ms 500 --json`. Expect one drawable
with opacity 1. The browser plays stored frames. At 30 fps, a request for 250 ms
selects the frame at 266.667 ms. Compare `data.sample.sample_ms` and
`data.sample.drawables` with the timeline at the sampled time.

For another project, replace `fade` with its directory. If you chose a different
playback directory, pass it after the project path. `inspect` reports the
registered timeline under `timeline` and the osu! export under `delivery`. Use
`check playback` to verify playback. The track stores a hash of the animation
content. Use the full timeline manifest hash from compilation when opening a
reader.

## Rebuild after an edit

For an existing project, read its revision before the next write.

```python
from beatwright.project import load_project

project, lyrics = load_project(folder)
result = compile_timeline(folder, project["revision"])
```

| Exception                                | What to do                                                                                                                                  |
| ---------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------- |
| `beatwright.project.ConflictError`       | Another edit advanced the revision. Read the project again and check that your change still applies.                                        |
| `beatwright.build.BuildFailure`          | Check `error.errors` for the module and diagnostic. Fix the scene and rebuild.                                                              |
| `beatwright.project.StaleTimelineError`  | The project or its sources changed. Recompile before delivery. Use `allow_stale_timeline=True` only to inspect an older build deliberately. |
| `beatwright.frames.TimelineChangedError` | The reader's manifest changed or the pin differs. Open the new compile and restart the comparison.                                          |

## Start from a beatmap

For a project that pulses on mapped attacks, use `init_from_osu`. This example
reads a local difficulty and uses the first 15 seconds. Pick a window with notes
in it. All times are relative to the start of the song.

```python
from pathlib import Path

from beatwright.build import export_osu, package_osu
from beatwright.imports.beatmap import init_from_osu

folder = Path("pulses")
init_from_osu(folder, Path("song/Hard.osu"), template="map-rhythm", start_ms=0, end_ms=15_000)
delivery = folder / "build/osu"
export_osu(folder, delivery, direct_only=True)
package_osu(folder, delivery, Path("pulses.osz"))
```

To select a difficulty in an `.osz`, pass the archive as the source and its
exact member name as `difficulty`. See
[Animate a beatmap phrase](beatmap-phrase.md) for rulesets, attack selection and
editing. Packaging creates a new file and keeps the original mapset intact. If
the original contains a storyboard, decide whether to omit it from the new
archive with `replace_source_storyboard=True`.

## Keep a difficulty and its recording

If you only need the timing and audio, select the difficulty by its numeric ID.
This example uses [Duality](https://osu.ppy.sh/beatmapsets/2595254#osu/5796914).

```python
from pathlib import Path

from beatwright.imports.beatmap import read_mapset_media

media = read_mapset_media(Path("original.osz"), beatmap_id=5796914)
audio = media.write_to(Path("EdgeOfTheWorld"))
```

`write_to` returns the path to the recording and saves the difficulty beside it
as `beatmap.osu`. It leaves existing files alone. `media.tempo` contains the
uninherited timing points. For a project timed to a particular recording, pass
its byte count as `audio_bytes` and SHA-256 digest as `audio_sha256` to
`read_mapset_media`.

See the [Python build API](../reference/build-api.md) for signatures, supported
imports and the Rust extension format.
