# Export 3D lines as sprites

Produce an osu! storyboard containing one animated line and render five stills
from that file. Install the [Beatwright engine](install.md) and
[Geomotif](spatial.md#create-the-project).

## Write projected sprites directly

When you control the artwork and want to inspect individual command costs, you
can stream a flat sprite file from Python. This writer runs outside the
timeline. You choose the sample clock, stable feature IDs and what to do when an
object disappears behind another one. The Rust engine handles projection,
rotation unwrapping, key selection and report measurements.

Save this as `rail.py` in an empty directory and run `python rail.py`. The
camera moves sideways while one end of the line moves up and down. The script
takes 51 samples. Open `hinge/hinge.osb` for the commands and `hinge/500.png`
for the midpoint. Use a new directory for each run.

```python
from math import sin
from pathlib import Path

from geomotif.spatial import Camera
from PIL import Image

from beatwright.targets.osu.beams import BeamProjector
from beatwright.targets.osu.preview import SpritePreview
from beatwright.targets.osu.stream import sprite_stream
from beatwright.targets.osu.visits import Collector, SpriteFormat

root = Path("hinge")
(root / "sb").mkdir(parents=True)
Image.new("RGBA", (64, 4), "white").save(root / "sb/rail.png")

style = SpriteFormat(texture=(64, 4))
lens = BeamProjector(texture=0, reference_scale=60)
track = Collector()
with sprite_stream(root) as stream:
    for ms in range(0, 1001, 20):
        camera = Camera(eye=(ms / 500 - 1, 0, -12), focal=720)
        lines = [(0, (-3, 0, 0), (3, 1.5 * sin(ms / 220), 2), 4, 1)]
        for item in track.packed(ms, lens.project(camera, lines)):
            stream.sprite("sb/rail.png", item.visit.fit(style), birth=item.order)
    for item in track.finish():
        stream.sprite("sb/rail.png", item.visit.fit(style), birth=item.order)
    report = stream.write_new(root / "hinge.osb")

preview = SpritePreview(root)
for frame in preview.sample((0, 250, 500, 750, 1000)).frames:
    preview.draw(frame).save(root / f"{frame.time_ms}.png")
print(report["commands"], "commands")
```

Each beam carries a feature ID, two world points, a stroke width and an opacity.
Here the camera projects one world unit at the origin to about 60 pixels. A
width of 4 therefore gives a line about four pixels wide. The projection records
how much the line narrows. The white rectangle used here keeps a constant width
along its length. To show the taper, choose a matching texture when a visit
closes. See the
[Edge of the World storyboard recipes](../../examples/edge-of-the-world/storyboard.md).

Use one `Collector` per ordered stream. Combine the packed rows from all batches
for a time before advancing the clock. Send empty frames too. A discontinuity
can close a visit in the middle of the loop. Always drain the final visits with
`finish()`. The stream sorts the submitted visits by layer and birth order
before writing. Read `item.visit.fit(style).error` for the residual at the input
samples after command rounding. Check between those samples separately.

`SpritePreview.sample` scans once for a sorted tuple of up to 1024 signed
millisecond times. Split a dense query if it exceeds 2097152 candidate rows,
262144 visible rows or 16 MiB of names. The returned frames include sprite lines
and channel values even when the sprite falls outside the image. The reader
needs the artwork only for `draw`. For one picture at a time, use
[check render](../agents/cli-contract.md#flat-sprite-preview).
