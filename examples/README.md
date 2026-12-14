# Examples

## Start a project

Install Beatwright using the [installation guide](../docs/guides/install.md).
The CLI includes these templates. Run the commands outside your map folder and
choose a new project directory for each one.

| Task                                                               | Command                                                                                                      |
| ------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------ |
| [Move a rectangle](../docs/guides/first-scene.md)                  | `beatwright init first-scene`                                                                                |
| [Follow the tempo](../docs/guides/first-scene.md#follow-the-tempo) | `beatwright init beats --template beat-timing --bpm 120`                                                     |
| [Pulse on mapped attacks](../docs/guides/beatmap-phrase.md)        | `beatwright init pulses --from-osu "../song/Hard.osu" --template map-rhythm --start-ms 60000 --end-ms 68000` |

Open the generated `scenes/main.py`. Try a new rectangle color, a different
tempo for the bars or a longer pulse. Use the same map to compare bars and
pulses. Listen for a rest and an offbeat hit. The bars keep time through the
rest. The pulse waits for the next hit.

## Short examples

| Task                                                            | First edit                                                                                       |
| --------------------------------------------------------------- | ------------------------------------------------------------------------------------------------ |
| [Sync animation and music from one score](score-sync/README.md) | Change one note in Debussy’s *Première Arabesque* and replay the opening bar.                    |
| [Time lyrics](timed-lyrics/README.md)                           | Change when the second cue appears. The Japanese font is included.                               |
| [Compile a timeline](compiled-timeline/README.md)               | Change the fade on one image and sample a frame.                                                 |
| [Compare Python and Rust](rust-extension/README.md)             | Build the optional extension and run `python -m film.water --compare` from `edge-of-the-world/`. |

## Full projects

| Project                                          | What to try                                                                                                                  | Required media                                                        |
| ------------------------------------------------ | ---------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------- |
| [Edge of the World](edge-of-the-world/README.md) | Change a [film shot](edge-of-the-world/film.md) or rebuild the [submitted osu! storyboard](edge-of-the-world/storyboard.md). | [Original `.osz`](https://osu.ppy.sh/beatmapsets/2595254#osu/5796914) |
| [The Empress](the-empress/README.md)             | Adjust a lyric cue and inspect the surrounding line.                                                                         | [Original `.osz`](https://osu.ppy.sh/beatmapsets/2355444#osu/5071829) |

[Installation](../docs/guides/install.md#local-example-archives) covers the
separate downloads for Score Sync and both full projects.
