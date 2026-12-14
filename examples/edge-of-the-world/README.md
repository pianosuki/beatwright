# Edge of the World

Karma Fields · Mapped by foss

[YouTube](https://www.youtube.com/watch?v=xrK2z_qml9o) ·
[osu! beatmap](https://osu.ppy.sh/beatmapsets/2595254#osu/5796914)

Render a 3D animation as a film or an osu! storyboard. Both use the same camera
and beatmap timing. The storyboard fits sprite motion to a file-size budget.

[Download the example ZIP](https://github.com/pianosuki/beatwright/releases)
that matches your Beatwright version. Look for
`beatwright-edge-of-the-world-VERSION.zip`.

## Requirements

- Linux x86-64, standard CPython 3.15, Beatwright with the `engine` extra and
  Geomotif 1.4.0. See the
  [installation guide](https://github.com/pianosuki/beatwright/blob/main/docs/guides/install.md).
- The original `.osz` from the beatmap link above for audio and storyboard
  export. Stills and silent video use the included score.
- FFmpeg with libx264 and AAC, and ffprobe, for video export.
- JetBrains Mono Medium 2.304 for storyboard export. See the
  [font setup](storyboard.md#font-setup).

## Setup

Run the commands from `examples/edge-of-the-world/` or the extracted example
directory. In the extracted ZIP, install the pinned dependencies with
`python -m pip install -r requirements.txt` in an active Python 3.15
environment.

Choose a new project directory and supply the path to the original mapset. For
silent previews, run `beatwright doctor` and skip the media preparation.

```sh
beatwright doctor
project="$HOME/Beatwright/EdgeOfTheWorld"
python prepare.py /path/to/original.osz "$project"
```

[prepare.py](prepare.py) verifies the recording and saves
`edge_of_the_world.mp3` and the Duality difficulty (`beatmap.osu`) in
`$project`.

## Preview

Render a city still and a four-second draft of the river. Choose a new output
path for each render.

```sh
python -m film city.png --ms 125330
python -m film river.mp4 --draft --start-ms 66600 --end-ms 70600
```

`--ms` selects an exact time in the song. The draft renders at 640 × 360 and 30
fps. Add `--audio "$project/edge_of_the_world.mp3"` to hear the recording.

## Make an edit

Render the same river still with the default reed height and at 43% of that
height.

```sh
python -m film river.png --ms 69000
python -m film reeds.png --ms 69000 --reed-height 0.43
```

[Apply the same edit to the storyboard](storyboard.md#make-the-same-edit-in-the-film-and-the-storyboard)
to compare the sprites with the film.

## Export

The first command renders the full film at 1280 × 720 and 60 fps. The second
exports a short storyboard section to `bridge/package/` and writes sprite counts
and sizes to `bridge/report.json`.

```sh
python -m film complete.mp4 --start-ms 0 --end-ms 313183 --audio "$project/edge_of_the_world.mp3"
python -m storyboard bridge --map "$project/beatmap.osu" --workers 2 \
    --start-ms 112000 --end-ms 115900
```

See the [film guide](film.md#export) for 4K and parallel rendering and the
[storyboard guide](storyboard.md#rebuild-the-submitted-cut) for a full export.

## Verification

```sh
python -m film.check
python -m film.check --map "$project/beatmap.osu"
python -m storyboard submission --map "$project/beatmap.osu" --workers 3 --verify
```

The film check compares 209 reference frames. With `--map`, it also checks the
selected rhythms against Duality. The storyboard check compares the full export
and its 40 textures with the reference before the editor save.

The [submitted storyboard profile](submitted-profile.json) records 65,190
sprites and 1,190,616 command lines after the stable editor save. The busiest
second started at 2:17 with 32,117 command starts. At 4:49.824, 3,047 sprites
overlapped, with 96,471 commands across their full lifetimes. See how to
[profile the storyboard and compare editor saves](storyboard.md#measure-the-mapset).

## Project files

- [film/](film/) renders stills and video. Start with [shot.py](film/shot.py)
  for scene order and [score.py](film/score.py) for the rhythm.
- [storyboard/](storyboard/) projects, fits and exports sprites. Start with
  [shots.py](storyboard/shots.py) for timing and
  [policy.py](storyboard/policy.py) for motion tolerances.
- [inputs.json](inputs.json) records the asset and frame digests.
  [submitted-profile.json](submitted-profile.json) records the saved storyboard.
- The optional
  [Rust extension study](https://github.com/pianosuki/beatwright/blob/main/examples/rust-extension/README.md)
  compares Python and Rust water geometry and also provides a masonry painter.

## Credits

See
[credits and licenses](https://github.com/pianosuki/beatwright/blob/main/examples/edge-of-the-world/credits.md).
The ZIP includes these credits in `THIRD-PARTY-NOTICES.md`.
