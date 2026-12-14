# Install

For the preview and both export formats, use Linux x86-64 with glibc 2.34 or
newer and standard CPython 3.15 with the GIL. Start in an empty directory with
[uv](https://github.com/astral-sh/uv) installed. Install the released wheels
from [PyPI](https://pypi.org/project/beatwright/). To work from the repository,
skip to [From a checkout](#from-a-checkout).

```sh
uv venv --python 3.15
. .venv/bin/activate
uv pip install "beatwright[engine,editor]"
beatwright doctor
```

In an existing Python 3.15 environment with pip, use
`python -m pip install "beatwright[engine,editor]"`.

| Wheel               | Contents                                                                 |
| ------------------- | ------------------------------------------------------------------------ |
| `beatwright`        | Python authoring API, CLI, inspection, validation and both browser pages |
| `beatwright-engine` | Native evaluator, WebAssembly kernel and timeline worker                 |

The `engine` extra installs the platform wheel for rendering, preview and
export. The `editor` extra adds the local servers for `preview` and `lyrics`.
You need both extras for a live scene preview.

For [automatic lyric timing](timing-lyrics.md#automatic-timing), install
`beatwright[editor,alignment]` and put FFmpeg and ffprobe on your PATH. Add
`engine` if you also want to render scenes. The first setup uses uv to install
Python 3.12 and the CPU models' dependencies in a separate environment. Your
project keeps using Python 3.15. Model files download only when you approve
setup in the editor or request it on the command line.

If you only need to write or inspect projects, `pip install beatwright` installs
the Python wheel alone. `beatwright doctor` can exit successfully with no
engine. It then prints the install command. Check `beatwright doctor --json` for
`data.checks.ready.preview`, `render` and `video`. An unsupported interpreter or
a broken installed engine gives a nonzero exit.

`beatwright doctor PROJECT --json` also checks the project's media. The report
includes the engine identity, text shaping support and available FFmpeg
encoders.

## The demo

`beatwright demo` creates an eight-second loop at 128 BPM with its own audio.
Preview executes the project's Python as your user. Only use `--trust` on
projects you trust.

```sh
beatwright demo demo
beatwright preview demo --trust
```

Open the URL in the terminal and press play. A square should change color and
move on each beat. Stop the server with Ctrl+C.

## Start from a beatmap

[Animate a beatmap phrase](beatmap-phrase.md) uses a few seconds of your own
map. For a scene without a recording, try [First scene](first-scene.md). Both
guides work offline.

```sh
beatwright guide map-rhythm
beatwright guide first-scene
```

## Install the tested versions

For the exact versions used in a release, download the two wheels,
`constraints.txt`, `dependencies.txt`, all three example ZIPs, the five
`.sha256` files and `SHA256SUMS` into one folder. Verify the manifest against
the digest in the release notes. Run the following in that folder with a fresh
Python 3.15 environment that includes pip (`uv venv --python 3.15 --seed`).

```sh
sha256sum --strict --check SHA256SUMS &&
    python -m pip download --require-hashes --only-binary=:all: --no-deps -r dependencies.txt -d wheels &&
    python -m pip install --no-index --find-links . --find-links wheels -c constraints.txt "beatwright[engine,editor]"
beatwright doctor
```

The download step needs network access. The install works offline.
`constraints.txt` selects versions for the requested extras. The hash list in
`dependencies.txt` covers third-party dependencies, including editor packages
and uv. The separate CPU environment and lyric models require their own setup.
The camera examples also need a separate Geomotif wheel.

## Video and storyboard tools

Video export needs `ffmpeg` and `ffprobe` on `PATH` with the `libx264` and AAC
encoders. Text shaping needs the system FriBidi library (`libfribidi0` on Debian
and Ubuntu, `fribidi` on AlmaLinux and Arch). `beatwright doctor --json` reports
both.

## Local example archives

Download the example ZIP and its `.zip.sha256` file from the
[GitHub release](https://github.com/pianosuki/beatwright/releases). Choose the
same release as your Beatwright installation. Put both files in an empty
directory, replace `VERSION` with the version in the filenames, and verify and
extract the archive. This example uses Edge of the World.

```sh
version=VERSION
archive="beatwright-edge-of-the-world-$version.zip"
sha256sum --strict --check "$archive.sha256" &&
    unzip "$archive" &&
    cd edge-of-the-world
```

For another example, substitute the ZIP and folder below. Each README lists the
required media and commands.

| Project           | ZIP                                         | Folder               |
| ----------------- | ------------------------------------------- | -------------------- |
| Edge of the World | `beatwright-edge-of-the-world-$version.zip` | `edge-of-the-world/` |
| The Empress       | `beatwright-the-empress-$version.zip`       | `the-empress/`       |
| Score Sync        | `beatwright-score-sync-$version.zip`        | `score-sync/`        |

### Install the camera examples

The Edge of the World and Score Sync ZIPs include a generated `requirements.txt`
that pins Beatwright and Geomotif. For The Empress, install
`beatwright[engine,editor]` as shown above.

To render a still from Edge of the World, run these commands in the extracted
`edge-of-the-world/` directory with your Python 3.15 environment active.

```sh
uv pip install -r requirements.txt
beatwright doctor
python -m film river.png --ms 69000
```

The still uses the included score. The optional Rust extension is available in
the source checkout outside the ZIP. See the
[Rust extension example](../../examples/rust-extension/README.md).

For the full examples, download the original `.osz` for
[Edge of the World](https://osu.ppy.sh/beatmapsets/2595254#osu/5796914) or
[The Empress](https://osu.ppy.sh/beatmapsets/2355444#osu/5071829). In either
example directory, run the same command with a fresh destination for each song.

```sh
python prepare.py /path/to/original.osz /path/to/new-directory
```

Each script verifies the recording and saves it beside `beatmap.osu`. The audio
keeps its original name and format. Follow the example README to render Edge of
the World or compile The Empress.

### Local builds

`make example-archive` writes the ZIPs and checksums to `dist/`. Verify and
extract them as above. Local builds use the Cargo workspace version. Use the
Beatwright and engine wheels from the same build and keep their digests to
distinguish builds with the same version. To install a camera example offline,
put the verified Beatwright, engine and Geomotif wheels beside
`constraints.txt`. Set `candidate` to that directory and `wheelhouse` to the
directory containing the other dependencies, using absolute paths.

```sh
uv pip install --offline --no-index --find-links "$candidate" --find-links "$wheelhouse" \
    --constraint "$candidate/constraints.txt" -r requirements.txt
uv pip check
beatwright doctor
```

[Score Sync](https://github.com/pianosuki/beatwright/blob/main/examples/score-sync/README.md)
can also be built with `make example-archive EXAMPLE_ARCHIVES=score-sync`. After
installing its requirements, run `python -B preview_bar.py original.mp4` in the
extracted directory. It synthesizes and animates the first bar of Debussy's
*Première Arabesque* without a map or recording.

## From a checkout

`make dev` is the only supported source install. It installs the locked
dependencies and builds the native evaluator, the Wasm kernel and the browser
assets. `pip install .` from a checkout refuses to assemble without those
assets. See
[Contributor setup](https://github.com/pianosuki/beatwright/blob/main/CONTRIBUTING.md).

Beatwright ships wheels only. Both the engine bundle and browser pages need a
build step.
