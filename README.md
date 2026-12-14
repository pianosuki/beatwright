<h1 align="center">Beatwright</h1>

<p align="center">
  <em>Write music-synchronized visuals in Python.</em>
</p>

<p align="center">
  <a href="https://pypi.org/project/beatwright/"><img src="https://img.shields.io/pypi/v/beatwright" alt="PyPI"></a>
  <a href="https://pypi.org/project/beatwright/"><img src="https://img.shields.io/pypi/pyversions/beatwright" alt="Python versions"></a>
  <a href="https://github.com/pianosuki/beatwright/blob/main/LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue.svg" alt="MIT license"></a>
  <a href="https://github.com/pianosuki/beatwright/actions/workflows/check.yml"><img src="https://github.com/pianosuki/beatwright/actions/workflows/check.yml/badge.svg" alt="CI"></a>
</p>

<p align="center">
  <a href="https://pianosuki.github.io/beatwright/">Documentation</a>
  ·
  <a href="https://github.com/pianosuki/beatwright/blob/main/examples/README.md">Examples</a>
  ·
  <a href="https://www.youtube.com/watch?v=xrK2z_qml9o" title="Watch Edge of the World on YouTube">Watch in 4K</a>
</p>

<table>
  <tr>
    <td width="50%" align="center">
      <a href="docs/images/preview.png"><img src="docs/images/preview.png" alt="Preview of the city in Edge of the World at 2:05.330"></a>
      <br>
      <a href="https://github.com/pianosuki/beatwright/blob/main/examples/edge-of-the-world/README.md"><strong>Edge of the World</strong></a><br>
      <sub>3D preview</sub>
    </td>
    <td width="50%" align="center">
      <a href="docs/images/lyrics.png"><img src="docs/images/lyrics.png" alt="Timing a word against the waveform in the lyric editor for The Empress"></a>
      <br>
      <a href="https://github.com/pianosuki/beatwright/blob/main/examples/the-empress/README.md"><strong>The Empress</strong></a><br>
      <sub>Lyric editor</sub>
    </td>
  </tr>
</table>

## Features

- Animate shapes, images and text in Python. Set keyframes in milliseconds or
  [beats](https://github.com/pianosuki/beatwright/blob/main/docs/guides/authoring.md#time-and-motion),
  including across tempo changes.
- [Import an osu! beatmap](https://github.com/pianosuki/beatwright/blob/main/docs/guides/beatmap-phrase.md)
  and trigger effects on notes in osu!standard, taiko, catch or mania.
- [Time lyrics](https://github.com/pianosuki/beatwright/blob/main/docs/guides/timing-lyrics.md)
  against a waveform in your browser. The optional `alignment` extra can
  **automatically** time lyrics on the beat grid.
- [Move a camera through a 3D scene](https://github.com/pianosuki/beatwright/blob/main/docs/guides/spatial.md)
  and project the geometry onto a 2D canvas.
- [Preview changes](https://github.com/pianosuki/beatwright/blob/main/docs/guides/preview-and-export.md)
  as you save. Export the same project as an osu! storyboard or an H.264 video.
- [Work with a coding agent](https://github.com/pianosuki/beatwright/blob/main/docs/agents/quickstart.md)
  without writing Python yourself. Describe the animation you want. Beatwright's
  built-in guides and structured feedback help the agent build it and check the
  result.

## Installation

The engine requires Linux x86-64 with glibc 2.34 or newer and standard CPython
3.15 with the GIL. Video export also requires FFmpeg and ffprobe.

Create a virtual environment with [uv](https://github.com/astral-sh/uv) and
install Beatwright from PyPI.

```sh
uv venv --python 3.15
. .venv/bin/activate
uv pip install "beatwright[engine,editor]"
beatwright doctor
```

The `engine` extra installs the Rust renderer. The `editor` extra runs the
preview and lyric editor locally. For the Python API and CLI alone, install
`beatwright`. See the
[installation guide](https://github.com/pianosuki/beatwright/blob/main/docs/guides/install.md)
for system libraries and offline setup.

## Quickstart

Create a project without a recording or beatmap. The preview runs Python with
your account's permissions. Review unfamiliar code before using `--trust`.

```sh
beatwright init example --bpm 120
beatwright preview example --trust
```

Open the URL printed in the terminal and press **Play**. A blue rectangle moves
across the canvas. To use your own recording, add `--audio song.wav` when you
create the project. The
[lyric editor](https://github.com/pianosuki/beatwright/blob/main/docs/guides/timing-lyrics.md#the-recording)
requires a copy inside the project.

### Write a scene

Replace `example/scenes/main.py` with the following code and save. The preview
reloads automatically.

```python
from beatwright.author import BuildContext, Rect, Scene, Transform, at_ms, tween


def build(ctx: BuildContext) -> Scene:
    pulses = []
    start = at_ms(0)
    for beat in range(4):
        end = ctx.offset_beats(start, 1)
        pulses.append(
            Rect(
                id=f"pulse-{beat}",
                during=(start, end),
                width=96,
                height=96,
                fill="#4488ff",
                transform=Transform(position=ctx.canvas.center),
                opacity=tween(start, end, 1, 0),
            )
        )
        start = end
    return Scene("main", ctx.canvas, tuple(pulses))
```

The square flashes on each beat and fades out between beats. At 120 BPM each
flash lasts half a second. Change `1` to `"1/2"` in `offset_beats` to double the
rate.

### Export

Stop the preview with Ctrl+C. Run either command from the directory containing
`example/`.

```sh
beatwright build osu example --output example/build/osu
beatwright build video example --output example/build/video
```

The first command writes an `.osb` file and its sprites. The second writes
`video.mp4`. To check which layers need raster images before exporting, run
`beatwright build osu example --check`.

## Examples

| Project                                                                                                     | Techniques                                      | Required media                                                        |
| ----------------------------------------------------------------------------------------------------------- | ----------------------------------------------- | --------------------------------------------------------------------- |
| [Edge of the World](https://github.com/pianosuki/beatwright/blob/main/examples/edge-of-the-world/README.md) | 3D camera, lighting and storyboard optimization | [Original `.osz`](https://osu.ppy.sh/beatmapsets/2595254#osu/5796914) |
| [The Empress](https://github.com/pianosuki/beatwright/blob/main/examples/the-empress/README.md)             | Word timing, typography and lighting            | [Original `.osz`](https://osu.ppy.sh/beatmapsets/2355444#osu/5071829) |
| [Score Sync](https://github.com/pianosuki/beatwright/blob/main/examples/score-sync/README.md)               | Music and animation from one score              | Included                                                              |

The
[examples directory](https://github.com/pianosuki/beatwright/blob/main/examples/README.md)
also has short projects for lyric timing, compiled timelines and beatmap rhythm.

## Documentation

- [User guide](https://pianosuki.github.io/beatwright/) and
  [changelog](https://github.com/pianosuki/beatwright/blob/main/CHANGELOG.md)
- [Python authoring API](https://github.com/pianosuki/beatwright/blob/main/docs/reference/author-api.md)
  and
  [build API](https://github.com/pianosuki/beatwright/blob/main/docs/reference/build-api.md)
- [CLI reference](https://github.com/pianosuki/beatwright/blob/main/docs/reference/cli.md)
  and
  [automation with coding agents](https://github.com/pianosuki/beatwright/blob/main/docs/agents/quickstart.md)

Run `beatwright guide` for offline help or `beatwright guide agent` for the
agent workflow. CLI commands accept `--json` for scripts.

## Contributing

See
[CONTRIBUTING.md](https://github.com/pianosuki/beatwright/blob/main/CONTRIBUTING.md)
for development tools, coding conventions and commit signing. Run the following
commands from the repository root.

```sh
make dev
make check
make check-browser
```

`make dev` installs locked dependencies and builds the native engine,
WebAssembly and browser assets. `make check` runs the fast tests and checks the
code and documentation. `make check-browser` runs the browser tests in Chromium.

Include a regression test with a bug fix. In your pull request, describe the
change and list the checks you ran.

## Bugs and feature requests

[Report a bug](https://github.com/pianosuki/beatwright/issues/new?template=bug.md)
with the smallest scene that reproduces the problem, the steps you took and the
expected and actual results. Include the relevant output of `beatwright doctor`.
Remove private media and local paths.

[Request a feature](https://github.com/pianosuki/beatwright/issues/new?template=feature.md)
by describing what you want to make, where you get stuck and what you'd like
Beatwright to do. A sketch or screenshot is welcome.

## Security

Report vulnerabilities privately through the
[Security tab](https://github.com/pianosuki/beatwright/security). The
[security policy](https://github.com/pianosuki/beatwright/blob/main/SECURITY.md)
explains which commands execute project code and how to inspect a project
safely.

## License

Beatwright is available under the
[MIT license](https://github.com/pianosuki/beatwright/blob/main/LICENSE). The
example artwork, fonts and timing data have separate terms. See the
[third-party notices](https://github.com/pianosuki/beatwright/blob/main/THIRD-PARTY-NOTICES.md)
and the credits in each example archive.
