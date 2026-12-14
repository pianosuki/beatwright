# Score Sync

Change one note in Debussy’s *Première Arabesque* and replay the opening bar.
The synthesized piano and the ripple in the spiral pool use the same score.

[Download the example ZIP](https://github.com/pianosuki/beatwright/releases) for
your Beatwright version. Look for `beatwright-score-sync-VERSION.zip`.

## Play the opening bar

Use standard CPython 3.15 on Linux x86-64 and put `ffmpeg` on `PATH` with H.264
(`libx264`) and AAC encoding. From the extracted directory, install the pinned
wheels and render the first bar. With uv, use
`uv pip install -r requirements.txt` for the first command.

```sh
python -m pip install -r requirements.txt
python -B preview_bar.py original.mp4
```

From a source checkout, run `make dev` at the repository root. The ZIP builder
generates `requirements.txt`, so install Geomotif directly instead.

```sh
uv pip install "geomotif==1.4.0"
. .venv/bin/activate
cd examples/score-sync
python -B preview_bar.py original.mp4
```

Choose a new filename for each render. Open `original.mp4` to see and hear the
first 2.5 seconds. You can render this bar before setting up a project or
compiling a timeline. For an offline install, add
`--no-index --find-links /path/to/wheels -c /path/to/wheels/constraints.txt` to
the install command and use a directory containing the matching wheels,
including Geomotif 1.4.0 and the locked dependencies.

## Change one note

Open [the score](template/scenes/score.py). In the first `play(0, 3, ...)` call,
change the opening pitches `(61, 64, 69, ...)` to `(61, 72, 69, ...)`. The
second triplet note goes from E4 to C5.

```sh
python -B preview_bar.py edited.mp4
```

Compare the clips just after 0.21 seconds. Listen for the higher second note and
look near the center of the pool, where the new pitch changes the ripple's
height and phase. The triplet keeps its spacing and every later note starts on
the same beat. The preview command regenerates both streams from the edited
score.

## Full render

The 20-second arrangement uses bars 1 through 7, a low bowed pedal and a short E
major ending. The score credits the
[public-domain Mutopia edition](https://www.mutopiaproject.org/cgibin/piece-info.cgi?id=1777).
The [synthesizer](prepare.py) generates the piano and bass without samples.

Create a new project from the current score, then render the complete orbit with
`ffmpeg` and `ffprobe` on `PATH`.

```sh
python -B start.py full
beatwright build video full --output full/build/video --width 960 --height 540 --fps 30 --end-ms 20000
```

Open `full/build/video/video.mp4`. First compilation can take over a minute. If
interrupted, resume with `beatwright timeline compile full --revision current`.

The [camera notes](camera.md) cover projection checks, the connected-path
renderer and osu! export.
