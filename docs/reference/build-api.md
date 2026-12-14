# Python build API

Start with [Build from Python](../guides/python-builds.md). The
[authoring API](author-api.md) covers the objects you draw.

Use the import paths below in scripts and extensions. Beatwright 1.x supports
these names and their documented behavior. Receipts and frames can gain fields.
Treat unlisted compiler, runtime and delivery helpers as internal.

## `beatwright.project`

- `ConflictError` The project changed after the caller read the expected
  revision.

- `EditReceipt` Revision and validation issues after a project write.

- `StaleTimelineError` The registered compiled timeline no longer matches the
  project.

```python
add_track(
    directory: Path,
    expected_revision: int,
    name: str,
    color: str = '#77bfff',
    role: str = 'lead',
    language: str | None = None,
    visible: bool = True
) -> JsonObject
```

Append a lyric track and return its assigned ID with the new revision.

```python
import_timing(
    directory: Path,
    expected_revision: int,
    track_id: str,
    source: Path
) -> JsonObject
```

Import lyric timings. Automatic cues snap to the project grid.

```python
init_project(
    directory: Path,
    name: str,
    audio: Path | None = None,
    tempo: list[TempoChange] | None = None,
    imported: ImportedTimeline | None = None,
    *,
    scaffold: bool = False,
    template: str = 'scene'
) -> JsonObject
```

Initialize an empty directory, optionally with an imported timeline and scene
scaffold.

```python
load_project(directory: Path) -> tuple[JsonObject, JsonObject]
```

Load a matching project and lyrics revision, completing any pending write first.

```python
put_output_profile(
    directory: Path,
    expected_revision: int,
    target: str,
    profile: JsonObject
) -> JsonObject
```

Persist delivery settings for one target without target rules in core data.

```python
put_tempo_map(
    directory: Path,
    expected_revision: int,
    changes: list[TempoChange],
    rationale: str
) -> JsonObject
```

Replace tempo anchors and record the reason when replacing imported timing.

```python
relink_audio(directory: Path, expected_revision: int, audio: Path) -> JsonObject
```

Point the project at an existing local audio file.

## `beatwright.project.assets`

```python
import_font(
    directory: Path,
    expected_revision: int,
    font_id: str,
    source_path: Path,
    *,
    replace: bool = False
) -> JsonObject
```

Register a local TTF or OTF under a project font ID.

```python
import_image(
    directory: Path,
    expected_revision: int,
    asset_id: str,
    source_path: Path,
    *,
    replace: bool = False
) -> JsonObject
```

Copy a validated image and retain its original path and hash.

```python
import_images(
    directory: Path,
    expected_revision: int,
    sources: Iterable[tuple[str, Path]],
    *,
    replace: bool = False
) -> JsonObject
```

Register (ID, path) pairs in order as one undoable project edit.

## `beatwright.project.clock`

```python
TempoChange(
    start_ms: Fraction,
    quarter_ms: Fraction,
    numerator: int = 4,
    denominator: int = 4
) -> None
```

Start a tempo and meter segment at an exact millisecond position.

```python
rational(value: RationalInput) -> Fraction
```

Parse an exact fraction from the value's string representation.

## `beatwright.alignment`

- `Cancelled` An alignment stopped before committing any edits.

```python
Draft(directory: Path, revision: int, divisor: int, document: bytes) -> None
```

One immutable timing file tied to an audio digest and project revision.

```python
Task(progress: Progress | None = None, cancel: Event | None = None) -> None
```

Progress and cancellation shared by setup, decoding and prediction.

```python
align(
    directory: Path,
    revision: int,
    text: str,
    language: str,
    *,
    divisor: int | None = None,
    install: bool = False,
    recover: bool = False,
    task: Task | None = None,
    local_only: bool = False
) -> Draft
```

Draft a quantized lead track without changing the project.

```python
available() -> bool
```

Whether the optional environment manager is installed.

```python
prepare(
    language: str,
    *,
    source: Path | None = None,
    offline: bool = False,
    task: Task | None = None
) -> JsonObject
```

Install the runtime and verified models after an explicit user request.

```python
status(language: str, *, verify: bool = False) -> JsonObject
```

Report setup requirements without starting the worker or making network
requests.

Use `status(language)` to check the local models without downloading. Call
`prepare(language)` only after the user approves setup. For a cancellable job,
pass `Task(progress=callback, cancel=event)`. The callback receives a short
status message. Set the `threading.Event` to cancel.

`align` returns a draft. Read `draft.summary()` for word and flag counts, or
save `draft.document` as a private timing file. `draft.apply()` checks the
revision and recording, then adds one track. Use `draft.apply(track_id=...)` to
fill an existing empty track. See
[Automatic timing](../guides/timing-lyrics.md#automatic-timing).

## `beatwright.imports.beatmap`

```python
MapsetMedia(
    difficulty: bytes,
    audio_filename: str,
    audio: bytes,
    tempo: list[TempoChange]
) -> None
```

Call `media.write_to(directory)` to save `beatmap.osu` and return the audio
path.

```python
init_from_osu(
    directory: Path,
    source: Path,
    name: str | None = None,
    *,
    template: str = 'scene',
    difficulty: str | None = None,
    start_ms: int | None = None,
    end_ms: int | None = None,
    ruleset: str | None = None
) -> JsonObject
```

Create a project from a .osu difficulty or an .osz archive.

```python
read_beatmap(path: Path) -> ImportedTimeline
```

Read musical anchors, bookmarks, and local media from an osu! difficulty.

```python
read_mapset_media(
    source: Path,
    *,
    beatmap_id: int,
    audio_bytes: int | None = None,
    audio_sha256: str | None = None
) -> MapsetMedia
```

Read a difficulty by BeatmapID and its recording from an .osz archive.

## `beatwright.build`

- `BuildFailure` Diagnostics and worker output from a failed scene build.

- `CompileReceipt` Count drawables in image timelines and samples in connected
  paths.

```python
compile_timeline(directory: Path, expected_revision: int) -> CompileReceipt
```

Run the configured timeline and register it in one project revision.

```python
configure_scenes(
    directory: Path,
    expected_revision: int,
    entries: Iterable[str],
    roots: Iterable[str] | None = None,
    *,
    input_bytes: int | None = None,
    timeout_seconds: float | None = None,
    python_dependencies: Iterable[str] | None = None
) -> EditReceipt
```

Store validated scene modules, source roots and capture limits at the expected
revision.

```python
configure_timeline_build(
    directory: Path,
    expected_revision: int,
    module: str
) -> EditReceipt
```

Store the validated Timeline module at the expected revision.

```python
export_osu(
    directory: Path,
    output: Path,
    *,
    name: str | None = None,
    budget_bytes: int | None = None,
    number_precision: int | None = None,
    direct_only: bool = False,
    timeline: Path | None = None,
    timeline_sha256: str | None = None,
    allow_stale_timeline: bool = False
) -> JsonObject
```

Write an osu! storyboard and textures. Set `direct_only` to reject static
rasterization.

```python
export_playback(
    directory: Path,
    output: Path,
    *,
    fps: int = 30,
    page_seconds: int = 2,
    timeline: Path | None = None,
    timeline_sha256: str | None = None,
    allow_stale_timeline: bool = False,
    progress: Callable[[int, int], None] | None = None
) -> JsonObject
```

Export a compiled image timeline as paged playback data.

```python
export_video(
    directory: Path,
    output: Path,
    *,
    width: int | None = None,
    height: int | None = None,
    fps: int | None = None,
    crf: int | None = None,
    start_ms: int | None = None,
    end_ms: int | None = None,
    draft: bool = False,
    timeline: Path | None = None,
    timeline_sha256: str | None = None,
    allow_stale_timeline: bool = False,
    progress: Callable[[JsonObject], None] | None = None
) -> JsonObject
```

Render video.mp4 and a manifest. The optional end time is exclusive.

```python
package_osu(
    directory: Path,
    delivery: Path,
    output: Path,
    replace_source_storyboard: bool = False
) -> JsonObject
```

Create a deterministic archive from the source mapset and verified delivery.

## `beatwright.frames`

- `TimelineChangedError` The pinned manifest changed. Reopen the reader for the
  current timeline.

```python
TimelineReader(directory: Path, *, expected_sha256: str | None = None) -> None
```

Read frames from one compiled timeline using a shared index and page cache.

```python
open_timeline(directory: Path, *, expected_sha256: str | None = None) -> TimelineReader
```

Open a compiled timeline folder, optionally requiring its manifest SHA-256.

Use `reader.sample(time_ms)` with an integer or `fractions.Fraction`.
`reader.manifest_sha256` identifies the pinned timeline. A `with` block calls
`reader.close()` on exit.

## Other supported example imports

The examples also use the [authoring API](author-api.md) and these modules.

- From `beatwright.author.effects` import `evaluate`, `keyframes`, `sample`
- From `beatwright.author.paths` import `Panorama`, `PathClip`, `PathExposure`,
  `PathFrame`, `PathLimits`, `PathMask`, `PathTimeline`, `PathTint`,
  `WaterPlane`, `WorldBatch`, `WorldStroke`, `capture_paths`, `path_timeline`
- From `beatwright.author.rhythm` import `Attack`, `Phrase`
- From `beatwright.author.spatial` import `ScreenEdge`, `WireframeCapture`,
  `WorldProjection`, `project_edges`, `sample_wireframe`, `trail`, `wireframe`
- From `beatwright.imports.capture` import `Events`, `RhythmAdapter`,
  `capture_bytes`
- From `beatwright.imports.phrases` import `SpokeFigure`, `spoke_figure`
- From `beatwright.imports.refresh` import `compare_captures`
- From `beatwright.imports.rhythm` import `HitObject`, `Point`, `Rhythm`,
  `read_phrase`, `read_rhythm`

## Direct sprite output

Use `export_osu` for most projects. Edge of the World uses a lower-level
[sprite writer](../guides/direct-sprites.md) to fit the map's size budget. Only
the names listed here have 1.x support in these modules.

- From `beatwright.targets.osu.beams` import `Beam`, `BeamProjector`
- From `beatwright.targets.osu.preview` import `SpritePreview`
- From `beatwright.targets.osu.stream` import `SpriteStream`, `sprite_stream`
- From `beatwright.targets.osu.visits` import `Collector`, `Completed`,
  `FittedVisit`, `Residual`, `SpriteFormat`, `Tolerance`, `VisitSummary`

## Rust extensions

Return ordinary Python geometry or pass
[packed line segments](../guides/projection.md#send-independent-lines-from-rust)
to `WorldBatch.segments`. Engine symbols and Rust types can change between
releases.
