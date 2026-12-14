# Measure beatmap patterns

Read slider directions and the order of jumps without using playfield
coordinates as positions in your scene. Follow the
[Edge of the World setup](../../examples/edge-of-the-world/README.md#setup) to
get the Duality difficulty. Put the two code blocks in `figures.py` beside
`beatmap.osu` and run `python figures.py` from that directory. The checks use
this particular map. For all four modes, see [ruleset data](rulesets.md).

## Take a rhythm from a beatmap

Use the rhythm reader to plan a shot on your own copy of an osu!standard v14
difficulty. Reading the beatmap does not open the song, textures or samples. The
result keeps the file order in `objects` and the song order in `cues`.

```python
from pathlib import Path

from beatwright.imports.rhythm import read_rhythm

music = read_rhythm(Path("beatmap.osu"))
attacks = music.active(63877, 78877)
for hit in attacks[:8]:
    print(hit.time, hit.kind, hit.sv, hit.spans)
```

`active` selects circles and slider heads in a half-open interval. If a slider
starts before that interval and ends inside it, its tail is in the cue list and
the slider is absent from `attacks`. Use these two views to drive different
kinds of motion. A repeat or tail can guide an existing line. Only the head
launches a new spark in the
[river scene](../../examples/edge-of-the-world/film.md#river-and-first-launch).

A slider's `points` describe one unstacked span, with the far end corrected to
the distance played. The final tail of a two-span slider is back at the head.
[The score](../../examples/edge-of-the-world/film/score.py) uses the far end to
recover direction. It removes the figure's location and changes the sign of y so
the launch vector points up in world space. Cue times can include fractions of a
millisecond. A cue carries the raw hitsound mask and a resolved sample record.
The filename is data, never a path the reader opens.

The reader accepts UTF-8 files up to 8 MiB and linear, Bézier and perfect-circle
paths. A slider needs an authored tempo. Unsupported modes, versions and curve
types raise `ValueError`. The reader leaves out mods, stacking, judgement-only
ticks, skin lookup and continuous slider audio.

## Measure a star without copying its position

The sixteen attacks before the second launch in Duality trace a growing star.
When the melody returns, five attacks visit the same spokes in reverse.

```python
from beatwright.imports.phrases import spoke_figure

launch = spoke_figure(music.active(185752, 187627), sides=5)
reply = spoke_figure(music.active(191377, 193252), sides=5)
assert launch.order[:5] == (0, 2, 4, 1, 3)
assert reply.order == (0, 3, 1, 4, 2)
print(launch.reach[0], launch.reach[-1])
```

The first head sets spoke zero. Each radius is a fraction of the largest in that
phrase. Use `times` to schedule the strokes. Choose your own origin and rotation
for the drawing. Positive steps run clockwise in the map's downward y axis. To
measure a figure around a different point, supply `center=(x, y)`. A half turn
has no unambiguous winding. The reader rejects it, repeated directions and turns
that drift by more than `tolerance` spokes.

[The second chamber](../../examples/edge-of-the-world/film/second.py) also
selects five string plucks by inspecting the sample set, index and clap flag on
the head of each slider.
