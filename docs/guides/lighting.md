# Lighting and masks

Render a sky, a tinted highlight and a masked view as PNG files. Install the
[Beatwright engine](install.md) and [Geomotif](spatial.md#create-the-project)
for the panorama. The mask example only needs Beatwright and Pillow.

## Carry a sky through a camera turn

Save this example as `sky.py` and run `python sky.py`. The panorama follows the
camera's orientation and stays at infinity as the camera moves. This small gray8
texture has a bright band at the equator. The glow comes after the sky so it can
brighten the horizon.

```python
from fractions import Fraction
from math import tau

from geomotif.spatial import Camera
from PIL import Image

from beatwright.author import Canvas, at_ms
from beatwright.author.paths import Panorama, PathExposure, PathFrame, capture_paths

pixels = bytes(max(0, 180 - 26 * abs(y - 16) - x % 32) for y in range(32) for x in range(128))
sky = Panorama(128, 32, pixels)


def horizon(t: Fraction, frame: PathFrame) -> None:
    camera = Camera(eye=(0, 0, -5), focal=500, roll=float(t) / 5000)
    frame.panorama("dawn", camera, rotation=tau * float(t) / 8000)
    frame.glow("sun", 480, 270, 65, opacity=0.8)


shot = capture_paths(
    horizon, canvas=Canvas(960, 540), during=(at_ms(0), at_ms(1000)), fps=60, panorama=sky
)
negative = PathExposure(dark=227, light=24, wipe=(320, 48))
picture = shot.render(500, width=1280, exposure=negative)
assert len(picture) == 1280 * 720
Image.frombytes("L", (1280, 720), picture).save("sky.png")
```

Supply one byte per pixel, top row first. The image wraps horizontally. The
default north points up the world y axis. Texture height follows the sine of
latitude, with the equator halfway down. Increase `vertical_scale` from 0.5 to
confine the image to a narrower band. The image can use up to 16 MiB. Its bytes
count once against the clip limit. Every panorama call counts as one run and one
vertex. It needs a perspective lens. The lens normally controls how often the
painter samples the exact ray direction. Use `sample_step=1` for every output
pixel, or choose a fixed spacing up to 16 for a moving lens.

`PathExposure` maps zero and full coverage to the chosen gray levels before
rounding. During a wipe the outer area uses the opposite levels. The two numbers
in `wipe` are the front radius and the width of the soft edge, in canvas units.
Increase the radius on the song clock. Omit `wipe` for a finished inversion. Set
`block=2` to give each group of four output pixels a common weight when matching
a subsampled video effect.

For a worked example of moving world generation to an optional Rust extension,
[draw the river](../../examples/rust-extension/README.md).

## Color a highlight on the beat

Start with the clip from
[Render connected paths](paths.md#render-connected-paths). Append the next two
blocks to the standalone `stroke.py` and run it in a fresh directory. The cross
glow spreads horizontally and vertically. The tint colors only the bright
pixels.

```python
from beatwright.author.paths import PathExposure, PathTint

accent = PathExposure(
    dark=24,
    light=227,
    block=2,
    cross_glow=(0.47, 2, 7),
    tint=PathTint(yuv=(91, 98, 220), gain=1.8, ring=(265, 118, 0.45)),
)
frame = clip.render(451, width=1280, exposure=accent, format="yuv420p")
assert len(frame) == 1280 * 720 * 3 // 2
```

The three glow settings give strength, near distance and far distance. Both
distances use canvas units. The first pass gathers light horizontally. The
second adds the vertical arms of the cross. It takes eight extra units of paint
work per output pixel and a temporary float plane.

The tint uses a YUV color supplied in the output's own code values. These values
give a red accent in limited-range BT.601. Coverage times `gain`, capped at one,
controls how much color each pixel receives. Multiply it by `opacity` to fade
the accent. The optional ring gives a radius, a Gaussian falloff width in canvas
units and a fraction of the strength to keep away from the ring. Use
`fade=(235, amount)` without tint to approach paper white on the last note.

`gray8` and `yuv420p` have the same Y plane. The latter requires even output
dimensions and appends U and V at half width and height. Each chroma sample
averages the tint over four pixels before rounding. Choose output levels and
encoder metadata for the intended color space. The renderer leaves the range and
matrix under your control.

Use `format="rgb24"` for a still of limited-range BT.601 video. It converts the
encoded 2 × 2 chroma blocks to interleaved red, green and blue bytes. It also
needs even dimensions and one extra unit of work per pixel. For instance, with
Pillow installed you can save the same frame as a PNG.

```python
from PIL import Image

pixels = clip.render(451, width=1280, exposure=accent, format="rgb24")
Image.frombytes("RGB", (1280, 720), pixels).save("accent.png")
```

## Look through a moving window

Save the block as `mask.py` and run `python mask.py`. Each `PathMask` shows the
same view through a different polygon. The outer mask inverts the view. The
inner mask restores its original brightness. See
[crossing.py](../../examples/edge-of-the-world/film/crossing.py) for an example
with two moving cameras.

```python
from fractions import Fraction

from PIL import Image

from beatwright.author import Canvas, at_ms
from beatwright.author.paths import PathFrame, PathMask, capture_paths


def distance(now: Fraction, frame: PathFrame) -> None:
    frame.disk("lamp", 320, 180, 60)
    frame.glow("halo", 320, 180, 140, opacity=0.85)


def crossing(now: Fraction, frame: PathFrame) -> None:
    frame.face("wall", ((0, 0), (640, 0), (640, 360), (0, 360)), level=0.25)
    r = 10 + 100 * float(now / 1000)
    outer = ((120, 180), (320, 40), (520, 180), (320, 320))
    inner = ((320 - r, 180), (320, 180 - r), (320 + r, 180), (320, 180 + r))
    frame.window(
        "door",
        distance,
        masks=[PathMask(outer, inverted=True), PathMask(inner)],
    )


clip = capture_paths(crossing, canvas=Canvas(640, 360), during=(at_ms(0), at_ms(1000)), fps=30)
assert clip.inspect(500).ids == ("wall", "door")
pixels = clip.render(500, width=640)
Image.frombytes("L", (640, 360), pixels).save("mask.png")
```

The window uses the parent clock, canvas and panorama. Its drawing starts with
zero coverage. The painter applies masks in order, weighting partial horizontal
pixels at each edge. A later stroke goes in front of the result. Exposure, cross
glow and tint run once, after both views meet.

Use `with_paths` to replace the whole window by name. Its masks and second view
count toward the frame's work, vertex and byte limits. Each view has a separate
run count. One additional float plane is live while the window is being painted.
Windows may sit side by side. Nesting one inside another raises an error.
