# Authoring

Each scene module has a `build(ctx: BuildContext) -> Scene` function.
`beatwright init` creates `scenes/main.py` and registers it. Add modules with
`beatwright project scenes PROJECT scenes.main scenes.credits --revision REVISION`.
The CLI accepts up to four entries and draws them in the order listed. An
imported module can hold shared functions without appearing in that list. To
automate these steps, see [Build from Python](python-builds.md).

## Time and motion

Give every drawable a `during=(start, end)` window. A drawable appears at
`start` and disappears at `end`. `at_ms(750)` means 0.75 seconds from the
beginning of the project. For a fraction of a millisecond, pass a
`fractions.Fraction` or a string such as `"1000/3"`.

If an image or text appears several times, you can use one sprite. Pass `Image`
or `Text` a list of non-overlapping windows in time order, such as
`during=[(at_ms(0), at_ms(500)), (at_ms(700), at_ms(1200))]`. Motion curves span
the whole sequence. The sprite can move unseen in the gaps. Keep each opacity
segment inside a single window. The compiler handles visibility between windows
and preserves their boundaries during export. For example, each recurring ring
in a corridor needs just one sprite declaration.

`ctx.offset_beats(time, "1/2")` moves half a written beat from an instant,
respecting tempo changes and the denominator of the time signature. A
`step(time, value)` changes a property at once. A
`tween(start, end, first, last)` moves between values across an interval. Either
one is accepted directly wherever a property takes a curve. The curve starts at
that segment's value. Use `curve(initial, (step_or_tween, ...))` only when the
starting value differs from the first segment.

## Analytic motion

`beatwright.author.effects` samples a function of exact milliseconds into an
ordinary curve. It also reads a curve back.

```python
from beatwright.author import Ease, at_ms, effects

position = effects.sample(
    at_ms(0),
    at_ms(4000),
    lambda t: (400 + 100 * t / 4000, 270),
    tolerance=1.15,
    step_ms=32,
)
opacity = effects.keyframes(
    ((at_ms(0), 0.0), (at_ms(500), 1.0), (at_ms(4000), 0.0)),
    ease=Ease.IN_OUT_SINE,
)
value = effects.evaluate(position, at_ms(2000))
```

`sample` fits linear segments until every sampled point is within `tolerance` of
the curve. `keyframes` builds one tween per interval. `evaluate` reads the
authored value at one instant. The resulting curve uses the usual compiler and
exporter.

## Geometry and order

The canvas starts in the top-left corner. A rectangle or image is positioned by
its center. Text is positioned by its baseline. Specify rotations with
`deg(...)` or `rad(...)`. Sibling drawables sort by `order`, then tuple
position. A `Clip` uses `lms(...)` for its own elapsed time and appears in a
scene wherever a `PlacedClip` starts it.

## Text and artwork

Register PNG or JPEG artwork with `beatwright import art`. Use its ID with
`ctx.asset("cover")` when constructing an `Image`. Register a TTF or OTF with
`beatwright import font`, then pass `ctx.font("heading")` to `Text`. Beatwright
selects a font that covers the whole text run. If the first font lacks a
character, set `fallback_fonts` to references from `ctx.font`.

Import related images together to make them one undo step.

```sh
beatwright import art PROJECT cover cover.jpg --also logo logo.png --also mask mask.png --revision current
```

In Python, pass an iterable of ID and path pairs. This example reads PNGs from
`art/` and adds them to an existing project named `project`. The importer
validates each file before saving the revision and stores identical images once.

```python
from pathlib import Path

from beatwright.project import load_project
from beatwright.project.assets import import_images

folder = Path("project")
project, _ = load_project(folder)
images = ((path.stem, path) for path in sorted(Path("art").glob("*.png")))
receipt = import_images(folder, project["revision"], images)
revision = receipt["revision"]
```

For an imported osu! project, Beatwright copies the mapset into a temporary
directory so each build reads a consistent snapshot. The scene build's
`external_bytes` limit bounds that copy (1 GiB by default).

Use `ctx.phrases` for phrase order or `ctx.cue(id)` for one known cue. Pass
`cue_text_id=cue.id` to `Text` so its wording stays tied to the registered cue.
The [timed lyrics example](../../examples/timed-lyrics/README.md) shows the
UTF-8 timing file and a scene that displays each cue for its own window.

## Compiled timelines

For a long scene, register a module with
`beatwright project timeline PROJECT scenes.empress --revision REVISION`. Its
`build_timeline(ctx)` function can return a `Timeline` of `Image` and `Text`
drawables. Use the revision returned by the registration when running
`beatwright timeline compile PROJECT --revision REVISION`. The compiler splits
the timeline into pages, verifies them and registers the result.

In an image timeline, Beatwright shapes text and saves the glyphs as images at
osu! density. Position uses the center of the glyph box. One drawn pixel covers
9/8 logical units. The scale track controls the font size.

Preview, video and osu! export use the registered timeline first. You can also
specify an image timeline with `beatwright build osu --timeline` and
`--timeline-sha256`. For native preview and video, you can instead
[render connected paths](paths.md#render-connected-paths).

## Inspecting a build

`beatwright scene list PROJECT` lists scenes. Use
`beatwright scene inspect PROJECT SCENE_ID --time-ms 700` to sample one of them.
Both commands build the scenes without recompiling a full timeline.

For a compiled project, point `timeline frame` at the timeline directory. The
first command samples 1500 ms. The second samples frame 90 at 30 fps, or
`Fraction(90 * 1000, 30)` ms. The positional time is a placeholder with
`--index`.

```sh
beatwright timeline frame PROJECT/timeline 1500 --json
beatwright timeline frame PROJECT/timeline 0 --index 90 --fps 30 --json
```

To verify pages and artwork, pass the digest from the compile result to
`beatwright timeline verify PROJECT PROJECT/timeline --timeline-sha256 DIGEST`.

## Delivery fidelity

`Fidelity` states how much delivery may deviate from the authored path. Attach
it to an `Image` or `Text`, or give a `Timeline` a default. The osu! adapter
collapses contiguous linear motion runs with a worst-point fit so no sampled
point moves further than the tolerance in screen space. Locked records keep
every command and anchors survive verbatim. See
[Fidelity](../reference/fidelity.md) for the defaults, the tolerance classes and
the adapter's limits.

## Tempo and offsets

`init --bpm` sets the first tempo. To replace the tempo map, save the complete
array as `tempo.json`. This example uses a single segment.

```json
[
  {"start_ms": "0", "quarter_ms": "1875/4", "numerator": 4, "denominator": 4}
]
```

Read `data.project.revision` from `beatwright inspect first-scene --json`. If
the revision is 3, run the following command. For an imported tempo map, also
give a reason with `--rationale`.

```sh
beatwright project tempo first-scene @tempo.json --revision 3
```

`quarter_ms` is the exact quarter-note duration in milliseconds. At 128 BPM it
is `60000 / 128 = 1875/4`. Correct a recording that starts late or early by
moving the first `start_ms` by the measured offset. Keep the tempo unchanged.
The preview header shows the first segment's BPM and meter.

## Revisions

Each project-edit command takes an expected revision. Run
`beatwright inspect PROJECT --json` and read `data.project.revision`. If a write
reports `stale_revision`, inspect the current values before repeating it with
the new revision. Scene source edits take effect when the file is saved. If
compilation fails, the preview shows the project-relative location when
available and keeps the last scene that built successfully.
