# Build the osu! storyboard

Follow the [example setup](README.md#setup) and run these commands from the
example directory. Use the Duality difficulty saved in `$project/beatmap.osu` or
supply your own copy to `--map`. The exporter checks 627 active attacks and
compares the selected phrases with the included score. Give each build a fresh
directory outside your mapset.

## Font setup

The exporter draws its captions with
[JetBrains Mono](https://github.com/JetBrains/JetBrainsMono) Medium 2.304.
Install it separately. If Pillow cannot locate it, set the font path before
exporting.

```sh
export JETBRAINS_MONO_FONT=/path/to/JetBrainsMono-Medium.ttf
```

The reference font SHA-256 is
`31c92d01a8a08528b718a43addf0ad3df0af2ca4b7b3290a452f70f358e14d3d`.

## Preview a section

```sh
python -m storyboard bridge --map "$project/beatmap.osu" --workers 2 \
    --start-ms 112000 --end-ms 115900
beatwright check render bridge/package 114275 star.png --linear
beatwright check render bridge/package 115450 triangle.png --linear
```

Find `figures / first star and triangle` in `bridge/report.json`. This section
emits 32 sprites for the two figures. Its timestamps stay on the song clock.
Cutting off visits at the section boundaries can change the fitted keys,
visibility and colors. The background fields still span the song.

The offline preview draws the exported sprites on black. The client can sample
edges differently. Use a fresh path for each still and keep it outside the
package.

## Rebuild the submitted cut

```sh
python -m storyboard submission --map "$project/beatmap.osu" --workers 3 --verify
```

The exporter defaults to one worker and supports up to eight. The parent reads
results in song order. The output contains `report.json` and a `package/`
directory with one storyboard and 40 PNGs in `sb/`.

| Before the editor save |  Commands | Sprites | After the editor save |
| ---------------------: | --------: | ------: | --------------------: |
|       45,840,064 bytes | 1,190,616 |  65,190 |      45,808,596 bytes |

`--verify` checks the original export and every texture byte for byte against
the [reference digests](storyboard/reference.json). A mismatch leaves the
candidate in place and returns an error. Check `same_board`, `same_pixels` and
`same_delivery` in the report. Different PNG encoders can produce identical
pixels with different file sizes.

The reference machine used CPython 3.15 on Linux x86-64, Pillow 13.0.0, FreeType
2.14.3 and zlib 1.4.

## Make the same edit in the film and the storyboard

Both renderers use the stalk geometry in [wake.py](film/wake.py) and choose
their own tips and highlights.

```sh
python -m film short-reeds.png --ms 69000 --reed-height 0.43
python -m storyboard bend --map "$project/beatmap.osu" --workers 2 \
    --start-ms 66600 --end-ms 70600 --reed-height 0.43
beatwright check render bend/package 69000 short-sprites.png --linear
```

The multiplier ranges from 0 to 4 and defaults to 1. Build a second study at the
default height and compare `pools and river / reeds` in both reports. Shorter
stalks can put more tips inside the camera view, increasing the sprite count.
Use `--verify` for the unedited full export.

## Change the fit

```sh
python -m storyboard bridge-looser --map "$project/beatmap.osu" --workers 2 \
    --start-ms 112000 --end-ms 115900 --factor 3.5
```

`--factor` defaults to 3.035 and accepts values from 1 to 6. Increasing it lets
the fitter move farther from many of the original samples. Compare the city
costs in the two reports. The bridge figures have their own allowance.

1. [shots.py](storyboard/shots.py) adds attacks, palette changes and drum crests
   to a 16 ms clock. [emitter.py](storyboard/emitter.py) assigns persistent IDs,
   including the rim and guide as the central pool takes over.
1. [project.py](storyboard/project.py) projects the rings, stars and faces.
   Beatwright clips lines, varies thickness with depth, joins visits and fits
   movement, size, rotation and opacity in Rust.
1. [policy.py](storyboard/policy.py) selects marks and sets motion tolerances.
   The guide, its trail and the 64 sparks have separate budgets.
1. [compose.py](storyboard/compose.py) orders the sprites and reports bytes,
   commands and per-channel errors. The errors are maxima at retained source
   sample times after decimal formatting. Position and size use pixels on the
   1280 × 720 canvas. Rotation uses radians. The reported errors exclude skipped
   visits, gaps between samples, color, texture changes, overlap and client
   rasterization.

To try changes to a single feature, add `--labels` when building a full export.
This writes `labels.json` beside the report in the final sprite order. With a
delivery brief for your staged media and export, run a search such as:

```sh
beatwright check budget media --delivery submission/package --json
beatwright check optimize media submission/package brief.json trials \
    --labels submission/labels.json --only-feature "city / masonry" \
    --merge-motion 0.5 --round-motion 0.25 --project-save --json
```

Check the city in motion before choosing a candidate. The search writes
candidates to `trials/`.

## Measure the mapset

Use a clean copy of your mapset with its difficulties, background, music and
hitsounds. Remove earlier storyboard and sprite files from the copy. The archive
includes every visible regular file, so keep notes, reports and private files
elsewhere.

```sh
board="submission/package/Karma Fields - Edge of the World (foss).osb"
beatwright check profile "$board" --json
beatwright check budget /path/to/staged-media --delivery submission/package \
    --raw-limit 55242752 --project-save --archive test-copy.osz --json
```

The raw size limit is the working budget for this submission. Supply your own
budget for other maps. Omit `--archive` to measure without keeping the ZIP.

The submission stage had 92 files totaling 55,240,291 bytes before the save,
leaving 2,461 bytes. The ZIP was 19,777,543 bytes, and the background alone
weighed 499,769 bytes. The stable editor's save reduced the storyboard by 31,468
bytes, leaving 33,929 bytes of room in the same budget.

`--project-save` estimates the size after legacy formatting. To check the actual
save, save a copy of the storyboard in the client and compare it with the
original export.

```sh
beatwright check save "$board" saved.osb --json
beatwright check profile saved.osb --json
```

The stable editor reordered properties on 65,104 sprites, and the numeric tracks
matched. Check `data.equivalent` and `data.changes.first_difference` in the
[save comparison](https://github.com/pianosuki/beatwright/blob/main/docs/agents/cli-contract.md#editor-save-comparison).
Compare the second scan with the [submitted profile](submitted-profile.json).
The
[profile](https://github.com/pianosuki/beatwright/blob/main/docs/agents/cli-contract.md#storyboard-profile)
measures workload. Measure load time and frame rate in the client.
