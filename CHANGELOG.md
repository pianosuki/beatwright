# Changelog

## [1.0.0] - 2026-12-14

### Projects and preview

- Write scenes in Python. Use beats, milliseconds or word timings to animate
  images, text and paths. Compile longer sequences into a paged timeline.
- Start with a blank project, an eight-second demo with music, a recording, an
  osu! difficulty or a mapset archive. Import several images in one revision.
- Preview the project in a browser. Scrub through the song, edit the Python
  source and replay the last successful build if a change fails. Previewing
  project code requires `--trust`.
- Edit words against the waveform in the lyric editor. Split and merge cues,
  adjust offsets and recompile the timeline to apply changes. Rename, reorder,
  hide or delete tracks in the editor.
- Time English, Japanese and Brazilian Portuguese lyrics locally with the
  optional `alignment` extra. Start with a quantized song and a tempo map.
  Review flagged words or retime a passage without moving reviewed cues.

### Beatmaps and timing

- Inspect a phrase with `beatwright rhythm`. The native v14 readers cover
  standard, taiko, catch and mania. Use attacks for the main rhythm and read
  holds, releases, rolls and stream events separately.
- Start with `--template beat-timing` to follow the tempo or
  `--template map-rhythm` to follow a difficulty. The project saves a copy of
  the selected phrase for the scene to read.
- Supply a Python decoder for another ruleset in your own script.

### Geometry and rendering

- Project 3D edges into a scene. Animate tapered strokes, trails and camera
  moves. Capture the motion once and compare fits at different error limits.
- Render connected paths, surfaces, masks, panoramic backgrounds, glows and
  particles with the Rust engine. Use depth testing for overlapping geometry.
- Protect musical accents during fitting. Add extra sample times to selected
  lines and check the exported motion at those times.
- Include external Python or native modules in a project build. The build
  records dependency hashes so a change invalidates the previous result.

### Export and verification

- Export an H.264 video with audio, an osu! storyboard with its artwork or a
  packaged mapset. Use `plan` and `estimate` before a full export.
- Read the exported sprites back independently. Compare them with the compiled
  timeline at selected times or at every attack in a phrase.
- Check compressed and unpacked sizes, count live sprites and commands, and
  compare a storyboard before and after an editor save. For flat linear sprite
  exports, try smaller versions and review the differences frame by frame.

### Command line and installation

- Use `beatwright doctor` to check installed tools and project media.
  `beatwright guide` works offline. `beatwright capabilities --json` lists
  commands, options, exit codes and rhythm readers.
- Install the Python package alone for authoring and inspection. Add `engine`
  for rendering and `editor` for the browser servers. The engine wheel targets
  standard CPython 3.15 on Linux x86-64 with glibc 2.34 or newer.
- Release downloads include dependency pins, checksums and a Rust dependency
  inventory.

### Examples

- [Edge of the World](examples/edge-of-the-world/README.md) renders a full 3D
  film and rebuilds the submitted osu! storyboard with the same choreography.
- [The Empress](examples/the-empress/README.md) animates a full song from word
  timings, artwork and lighting cues.
- [Score Sync](examples/score-sync/README.md) uses the same notes for a
  synthesized piano and an animated pool.
- [Timed lyrics](examples/timed-lyrics/README.md) and
  [Compiled timeline](examples/compiled-timeline/README.md) each show one
  workflow in a small project.
