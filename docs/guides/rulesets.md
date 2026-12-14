# Read notes by ruleset

Use `read_phrase` to count attacks, inspect chords and select subdivisions. This
example needs a local copy of a native v14 difficulty. It reads the difficulty
file without opening the recording.

## Read a phrase

Save the following as `notes.py`. Run `python notes.py "/path/to/Hard.osu"` with
a difficulty that has notes between 60 and 68 seconds. Adjust the times to
select a different part of the song.

```python
import sys
from pathlib import Path

from beatwright.imports.rhythm import read_phrase

score = read_phrase(Path(sys.argv[1]), 60000, 68000)
print(score.ruleset, len(score.attacks), len(score.attack_times))
```

The ruleset ID is `osu`, `taiko`, `catch` or `mania`. The two counts are
individual notes and distinct onset times. A four-note chord contributes four
notes and one onset. The end time is exclusive.

| Mode         | Use attacks for                   | Other events                                     |
| ------------ | --------------------------------- | ------------------------------------------------ |
| osu!standard | Circles and slider heads          | Slider paths, repeats and tails                  |
| Taiko        | Hits, rolls and swells            | Roll ticks and required hit counts               |
| Catch        | Fruit and stream or shower starts | Fruit inside streams, droplets and bananas       |
| Mania        | Taps and hold heads               | Notes in the same chord, held notes and releases |

## Use the rhythm in your own scene

[Import a time range](beatmap-phrase.md#make-the-first-cut) with
`beatwright init`. The default scene and `beat-timing` template also capture the
phrase when you supply a difficulty and a window. In the scene's `build`
function, read the project copy instead of the original file.

```python
from beatwright.author.rhythm import Phrase

score = Phrase.from_data(ctx.data("data/phrase.json"))
hits = score.attacks
pulses = score.attack_times
chords = [(group[0].time_ms, len(group)) for group in score.chords]
held_at_cut = [hit for hit in score.sustains if hit.time_ms < score.start_ms]
releases = [hit.end_ms for hit in score.releases]
```

Use `pulses` for a single camera kick per instant. Use `hits` when every note
should move something. Chords group exact ties, so a fast roll stays a roll. The
head's raw hitsound mask is `hit.sound`. A clap has bit 8 set. Listen before
choosing which instrument to follow.

For a smaller shot, try `score.window(62000, 64000)` within the example above. A
hold from 61 to 63 seconds stays open at the cut. Its release still lands at 63
seconds. A new tap at that instant appears in the attack list independently. A
hold that ends exactly at the cut contributes only a release. A hold that ends
exactly at 64 seconds releases in the next shot. Times stay on the original song
clock. For fractional milliseconds use `at_ms(str(hit.time_ms))`.

## Follow a mania chord

Append this block to `notes.py` and pass a mania difficulty. The first loop
prints the onset and zero-based columns of each chord. Single notes are absent
from `score.chords`. The second loop prints the interval to light for each hold.

```python
for group in score.chords:
    print(group[0].time_ms, sorted(note.column for note in group))

for note in score.sustains:
    print("hold", note.column, max(note.time_ms, score.start_ms), note.end_ms)
```

The second loop includes holds already in progress when the shot begins. If you
light one column per note, draw those holds from the first frame without
triggering another attack.

## Read sliders and holds

For slider paths, repeats, ticks and spinner boundaries, use `read_rhythm` from
the same module on standard maps. For native mania head samples and scroll speed
at each onset use `read_mania`. Scroll speed has no effect on the end of a hold.
A filename overrides the normal sample lookup. Additional sounds such as claps
still use their own bank. The legacy decoder resolves a hold’s head sample at
the end of the hold plus 5 ms. The release is silent. Hand-edited mania sliders,
spinners and ambiguous object types are unsupported.

For the order of a star or a sequence of slider directions, see
[Measure beatmap patterns](map-figures.md).

## Play a taiko phrase

Append this block to `notes.py` and pass a taiko difficulty. Each hit, roll and
swell has one attack. A finish strengthens a hit or roll. For a scene that moves
once per hit and lights individual ribs on a roll, keep the two lists separate.

```python
hits = [n for n in score.attacks if n.kind == "hit"]
rim_times = [n.time_ms for n in hits if n.drum.side == "rim"]
strong = [n.time_ms for n in score.attacks if n.drum.strong]
waves = [(t.time_ms, t.parent_id, t.index) for t in score.subdivisions]
swells = [(n.time_ms, n.end_ms, n.drum.required_hits) for n in score.sustains if n.kind == "swell"]
```

A roll tick keeps its index within its original roll, even when the cut starts
halfway through. The first tick coincides with the roll attack. A final tick can
fall just after the roll ends. Keep it in the wave even when the parent is
outside the shot. A swell gives you a required hit count without individual
times.

For samples, use `read_taiko(path).objects`. Native rolls take the object's
sound mask and sample banks. The first slider node can have a different mask. A
roll's duration depends on the authored distance and speed at the start. Later
speed changes leave its tick spacing intact.

The capture keeps fractional ticks. If a scene uses those for secondary
animation, check for collisions when rounding to storyboard milliseconds.

## Follow a catch stream

For a catch difficulty, append this block to the original `notes.py`. To put a
flash on each mapped onset, loop over `score.attacks`. The stream head is also
the first playable fruit. Adding the head a second time doubles the flash. For
an accent at every playable fruit, combine standalone fruit with the fruit
inside streams.

```python
fruit = [a.time_ms for a in score.attacks if a.kind == "fruit"]
fruit.extend(
    c.time_ms for c in score.subdivisions if c.kind in ("head_fruit", "repeat_fruit", "tail_fruit")
)
fruit.sort()
drops = [c for c in score.subdivisions if c.kind in ("droplet", "tiny_droplet")]
bananas = [c for c in score.subdivisions if c.kind == "banana"]
```

A cut can begin on a repeat or in the middle of a shower. Follow `parent_id` and
`index` to keep motion in phase across cuts. Each index counts every child of
the parent, including tiny droplets. Use the stored timestamps. The final crop
of tiny droplets depends on an invisible timing point near the tail. Banana
spacing uses a separate clock, so the first banana can arrive just ahead of the
shower.

For sounds, `read_catch(path).objects` keeps the body sample apart from the head
and other fruit. Read `child.cue` for time and identity, `child.sound` for the
mask and `child.sample` for the sample source. Tiny droplets are silent.
Droplets use the stream banks for slider ticks. Bananas use the shower's normal
bank and volume with the banana lookup.

The reader uses native timing and leaves playfield positions out of the shot.
Use a single L, B, P or C path with integer anchors. Curved paths require a
declared distance. A repeated final anchor can prevent extension. The reader
rejects ambiguous curved lengths and zero-length streams.

## Bring your own cue reader

Run `beatwright capabilities --json` to see `data.rulesets`. To check an
expected native mode, pass `--ruleset mania` to both `rhythm` and `init` with
the window. A mismatch stops the import. Beatwright never looks for Python
modules in a map or an archive.

For your own format, call a decoder explicitly from a trusted preparation
script. This example reads a list of wind chime strikes with no playfield,
columns or instrument samples. Run it in an empty directory.

```python
import json
from pathlib import Path

from beatwright.author.rhythm import Attack
from beatwright.imports.capture import Events, RhythmAdapter, capture_bytes


def decode(payload: bytes) -> Events:
    return Events(Attack(i, int(t), "strike") for i, t in enumerate(payload.split()))


chimes = RhythmAdapter("study.chimes", "1", "times-ms", decode, attacks=("strike",))
take = capture_bytes(chimes, b"120 480 600 960", 0, 1000)
Path("data").mkdir()
Path("sources").mkdir()
Path("data/phrase.json").write_text(json.dumps(take.phrase.to_data()))
Path("sources/rhythm.json").write_text(json.dumps(take.to_data()))
```

Load the same v1 phrase with `Phrase.from_data` in the scene. Declare span kinds
in both `attacks` and `spans`. List generated cue kinds in `subdivisions`. A
decoder supplies events for the song. The shared reader selects the window,
including earlier spans and fractional cue times. To compare another take in
Python, call
`beatwright.imports.refresh.compare_captures(take, edited_phrase, next_take)`.
Review `report` before using `merged`. A conflict leaves `merged` empty. Custom
readers stay local to the calling script.
