# Preview and export

Run `beatwright preview PROJECT --trust` for a project you trust and open the
printed address. The preview runs Python with your permissions. If the project
has a registered compiled timeline, `beatwright preview PROJECT` checks its
digest and previews it without executing project code.

To select a timeline manually, pass its directory and the lowercase manifest
SHA-256 (`timeline_sha256` from the compile result).

```sh
beatwright preview PROJECT --timeline PROJECT/timeline --timeline-sha256 DIGEST
```

Replace `DIGEST` with the digest for that timeline. Both flags are required for
manual selection. Recompile after edits that make a registered timeline stale.

Use the beat timeline to seek or drag across a range. Scroll over it to move by
the grid interval. Hold Alt to zoom or Ctrl to change the grid. When the
timeline has focus, the arrow keys step by the current grid interval. Space
toggles playback away from form controls, and F enters fullscreen.

## Playback track

For smoother playback, build a WebGL track from a compiled image timeline.

```sh
beatwright build playback PROJECT --output PROJECT/playback --fps 30
```

The preview checks the timeline digest in `PROJECT/playback/manifest.json` and
the page hashes before playing stored frames with WebGL. Check the header to see
the selected source. Without a playback track, the preview samples the exact
timeline for inspection. Export a separate MP4 to share the video.

See [Preview architecture](../architecture/preview.md) for the page format and
how the player loads it.

## Video

Install FFmpeg and FFprobe with the `libx264` and AAC encoders. Use
`beatwright doctor PROJECT --json` to check what Beatwright can find.

```sh
beatwright build video PROJECT --output PROJECT/build/video --fps 30
```

If the project has a recording, its length determines the duration. Without
audio, Beatwright uses the latest timeline, scene, section or cue end. Use even
values for `--width` and `--height`. A compiled timeline needs its original
canvas aspect ratio.

To check a short passage with sound, render a draft.

```sh
beatwright build video PROJECT --output PROJECT/build/cut --fps 30 \
  --start-ms 1501 --end-ms 2500 --draft
```

At 30 fps the first frame after 1501 ms falls at 1533⅓ ms. Sound starts there
too. The frame at 2500 ms belongs to the next cut, so this draft contains 29
frames. Check `frame_window_ms` in the output manifest for the actual boundaries
rounded to milliseconds. Beatwright keeps the original frame clock even when you
supply just one boundary.

A draft uses the encoder's fastest preset and targets half resolution. Compiled
drafts round to even dimensions that keep the exact aspect and at least 64
pixels on each axis. The workers send frames straight to H.264 encoders and join
the chunks without re-encoding. Progress goes to stderr.

## osu! storyboard

```sh
beatwright build osu PROJECT --check
beatwright build osu PROJECT --output PROJECT/build/osu
```

An imported project writes `Artist - Title (Mapper).osb`, the name osu! resolves
in a beatmap folder. `--name` overrides the stem. Add `--package` to write
`<stem>.osz` beside the build, or run
`beatwright package osu PROJECT BUILD OUTPUT.osz` after reviewing the folder.

The adapter prefers direct commands. A static overlapping layer or clipped
region may need PNGs, which adds to the asset size. Moving groups, fractional
times and color effects can exceed the adapter's supported limits. The plan
identifies the scene and operation it cannot deliver. Preview and video still
use the full native scene.

Pass `--direct-only` to reject layers that need a static image. Direct commands
still use osu!'s coordinate system and precision.

- `beatwright estimate PROJECT --target osu` measures the export in a temporary
  directory. Add `--budget-bytes` to limit the projected mapset size, including
  the original media. This projection covers unpacked files.
- `beatwright estimate PROJECT --target video` encodes a sample and estimates
  the video size. With `--budget-bytes`, check `budget_headroom_bytes` in the
  JSON report.

## Readback

`beatwright check render` produces a PNG at the song time you choose. It loads
each texture once per frame. The raster budget counts the visible area of each
sprite. A frame that exceeds the budget fails. To compare the PNG with the
Python scene, use `beatwright check compare` at the same millisecond.

For an image timeline, `beatwright check compare-timeline <project> <package>`
samples the timeline and exported package at the same times. It reports the
largest sprite displacement in canvas pixels and identifies the drawable and
time. Check those frames for transform errors. To
[scan an entire phrase](beatmap-phrase.md#check-a-compiled-timeline), use
`--attacks` or supply song times with `--checkpoints`.

For an extracted beatmap, `beatwright package osu` writes a separate `.osz` and
leaves the source mapset in place.
[Audition the storyboard in osu!](audition-in-osu.md) before sharing it.
