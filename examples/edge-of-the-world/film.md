# Render the film

Use the [example setup](README.md#setup) before rendering. All times use the
song clock, and each render needs a new output path.

## Export

Use the full recording starting at song time zero. Omit `--audio` for silent
video. Use `--draft` for 640 × 360 at 30 fps. A still is an RGB PNG converted
from a limited-range BT.601 frame at the default resolution.

The default range is 62000–87000 ms at 1280 × 720 and 60 fps. Movies include the
start time and exclude the end. Multiples of 100 ms align with frame boundaries
at both frame rates. The special end time `313183` includes the last frame at
either rate. The complete 60 fps render contains 18,791 frames.

```sh
python -m film river-clip.mp4 --audio "$project/edge_of_the_world.mp3"
python -m film complete.mp4 --start-ms 0 --end-ms 313183 --workers 2 --audio "$project/edge_of_the_world.mp3"
```

The default is one worker. Each process keeps its own geometry in memory. Use up
to four workers for long renders. The encoder processes frames in song order. A
failed render leaves the output name available.

### 4K output

```sh
python -m film city-uhd.png --uhd --ms 125330
python -m film knot-uhd.mp4 --uhd --start-ms 185200 --end-ms 190400 --audio "$project/edge_of_the_world.mp3"
python -m film.check --uhd
```

`--uhd` selects 3840 × 2160 with higher-resolution caption masks. Movies use
limited-range BT.709 at 60 fps. Each worker sends three frames at a time, about
36 MiB before encoding. Choose either `--draft` or `--uhd`.

The UHD check compares 72 uncompressed frames.

## Verification

[score.py](film/score.py) stores eight attacks from the pools and the times and
relative shapes of 64 sliders. A slider head triggers each spark. The endpoints
determine its angle and range. `river_score` selects the phrases. `launch_score`
checks the direction of twelve single-span sliders.

```sh
python -m film.check
python -m film.check --map "$project/beatmap.osu"
python -m film from-map.png --map "$project/beatmap.osu" --ms 76500
```

The first command compares 209 frames with uncompressed reference pixels.
`--map` also checks the selected rhythms against the difficulty. For a longer
render at 60 fps, compare the printed raw video digest with the corresponding
entry in [inputs.json](inputs.json).

Each digest covers the unedited 1280 × 720 frames in the recorded `start_ms` and
`end_ms` range. The `film` entry covers the entire song, and `reference` covers
the default excerpt. If a hash differs, compare the raw frames pixel by pixel.
MP4 encoding and audio are outside this comparison.

## Scene reference

The commands below use the song clock. For the full-length video, use the
settings under [Export](#export).

### Basilica and pools

```sh
python -m film stone.png --ms 16150
python -m film handoff.mp4 --draft --start-ms 47000 --end-ms 51000
```

[stone.py](film/stone.py) builds the bays. [sanctuary.py](film/sanctuary.py)
clips the ribs against the window arches for each camera position. The reflected
camera clips the result to the pool. [basin.py](film/basin.py) shares the rim
between the two views during the transition.

### River and first launch

```sh
python -m film launch.mp4 --start-ms 51000 --end-ms 108750 --audio "$project/edge_of_the_world.mp3"
```

The range contains 3,465 frames. End at 108700 ms for 30 fps.
[launch.py](film/launch.py) maps slider direction and velocity to the
orientation and length of each stroke. [brush.py](film/brush.py) projects the
streaks and rings.

- [shot.py](film/shot.py) holds the settings and captures up to a second at a
  time. Use `Film().page(69000, 70000).inspect(69300)` to see the ordered names
  of the strokes and lights at one instant.
- [wake.py](film/wake.py) sets the camera roll in `river` and projects the 665
  ms trail with the current camera.
- [inlet.py](film/inlet.py) draws the rings. [riverbed.py](film/riverbed.py)
  unrolls twenty windings. [water.py](film/water.py) fills in the remaining
  rails and draws all thirty-five once the turn is complete.
- [outlet.py](film/outlet.py) maps the ends of each bank onto a meridian.
  [scenery.py](film/scenery.py) draws moving reeds, the stars and the 24-cell.
  Its `draw` function sets paint order. [accent.py](film/accent.py) times the
  inversions.

### Bridge and city

```sh
python -m film crossing.mp4 --start-ms 108750 --end-ms 160900 --audio "$project/edge_of_the_world.mp3"
python -m film folded.png --ms 148000
```

Start at 108800 ms for 30 fps. [first.py](film/first.py) selects the eight
melody notes for each figure. [bridge.py](film/bridge.py) places the figures in
world coordinates. [illumination.py](film/illumination.py) controls ground
lighting on kicks and tower lighting on snares. [cityview.py](film/cityview.py)
starts bending the street grid at 125752 ms. [signature.py](film/signature.py)
aligns the lights with the lettering.

### Strings, trefoil and triangle

```sh
python -m film unfold.mp4 --start-ms 160900 --end-ms 194250 --audio "$project/edge_of_the_world.mp3"
python -m film knot.png --ms 189650
python -m film triangle.png --ms 193650
```

End at 194200 ms for 30 fps. [glass.py](film/glass.py) assigns the five plucks
to string groups. [trefoil.py](film/trefoil.py) builds a tube around the knot.
The triangle depends on camera alignment and face draw order.

### Klein bottle, tiling and portal

```sh
python -m film bottle.mp4 --start-ms 194250 --end-ms 225100 --audio "$project/edge_of_the_world.mp3"
python -m film door.mp4 --draft --start-ms 245000 --end-ms 252000 --audio "$project/edge_of_the_world.mp3"
python -m film glint.png --ms 246550
```

[fault.py](film/fault.py) positions the triplet effects relative to the camera.
[ground.py](film/ground.py) uses 241 pentagons for the streets and tower
footprints. [gate.py](film/gate.py) maps twelve slider corners to the portal.
[crossing.py](film/crossing.py) projects both openings onto the same scene.

### Ending

```sh
python -m film return.mp4 --start-ms 286000 --end-ms 313183 --audio "$project/edge_of_the_world.mp3"
```

The fade reaches white at 311200 ms. The remaining frames hold white.

## Assets and credits

See the
[music, beatmap, artwork and font credits](https://github.com/pianosuki/beatwright/blob/main/examples/edge-of-the-world/credits.md).
The source revision of Duality used for the rhythm analysis had SHA-256
`757243177d5ef4b7acc2a443a17b34e2cd7efb99119277b8685ec0cfd10a36ac`. Saving the
map in the editor can change this digest.

The 4096 × 768 sky in `film/dust.png` comes from procedural noise with seed 127.
The moving stars are separate points projected each frame. The masks in
`film/signature.png` and `film/signature-3x.png` rasterize “Made with” and the
repository address in JetBrains Mono Medium 2.304 at 24 and 72 pixels. The main
Beatwright lettering is drawn in space. See the
[storyboard font setup](storyboard.md#font-setup) for the font digest.
