# Beatwright documentation

[Install Beatwright](guides/install.md) and
[animate a rectangle](guides/first-scene.md) without a song or a map. If you
have a beatmap,
[make a short video that follows the notes](guides/beatmap-phrase.md).

## Examples

| Project                                                      | Topics                                          | Video                                                  | Beatmap                                                    |
| ------------------------------------------------------------ | ----------------------------------------------- | ------------------------------------------------------ | ---------------------------------------------------------- |
| [Edge of the World](../examples/edge-of-the-world/README.md) | 3D camera, lighting and storyboard optimization | [YouTube](https://www.youtube.com/watch?v=xrK2z_qml9o) | [osu!](https://osu.ppy.sh/beatmapsets/2595254#osu/5796914) |
| [The Empress](../examples/the-empress/README.md)             | Word timing, typography and lighting            | [YouTube](https://www.youtube.com/watch?v=Xm3c6WzAJSQ) | [osu!](https://osu.ppy.sh/beatmapsets/2355444#osu/5071829) |

[Score Sync](../examples/score-sync/README.md) generates music and animation
from one score. Edit a note in Debussy's *Première Arabesque* to change both.

Check the [example list](../examples/README.md) for required files.

## Guides

| Page                                                 | Purpose                                                         |
| ---------------------------------------------------- | --------------------------------------------------------------- |
| [Install](guides/install.md)                         | Requirements, the two wheels, and `beatwright doctor`           |
| [First scene](guides/first-scene.md)                 | Create, edit, preview and export a project                      |
| [Animate a beatmap phrase](guides/beatmap-phrase.md) | Import a map, pulse on its attacks and check both exports       |
| [Build from Python](guides/python-builds.md)         | Set up a project, compile, read frames and export from a script |
| [Authoring](guides/authoring.md)                     | Time, motion, text, artwork, timelines and revisions            |
| [Preview and export](guides/preview-and-export.md)   | Preview controls, playback tracks, video and osu! delivery      |
| [Timing lyrics](guides/timing-lyrics.md)             | The lyric editor's timing workflow                              |
| [Audition in osu!](guides/audition-in-osu.md)        | Install and check a delivered storyboard in the game            |
| [Animate a wireframe](guides/spatial.md)             | Move a camera and project 3D strokes onto the canvas            |
| [Producing a storyboard](guides/agentic-workflow.md) | Plan a build, export it and recover from errors                 |

## Rhythm and 3D

| Task                                                                  | Offline command               |
| --------------------------------------------------------------------- | ----------------------------- |
| [Select notes, holds and subdivisions by ruleset](guides/rulesets.md) | `beatwright guide rulesets`   |
| [Measure jumps and slider directions](guides/map-figures.md)          | `beatwright guide figures`    |
| [Fit wireframe motion](guides/motion-fitting.md)                      | `beatwright guide motion`     |
| [Render connected paths](guides/paths.md)                             | `beatwright guide paths`      |
| [Project 3D geometry and test visibility](guides/projection.md)       | `beatwright guide projection` |
| [Apply lighting and masks](guides/lighting.md)                        | `beatwright guide lighting`   |
| [Write sprites directly](guides/direct-sprites.md)                    | `beatwright guide sprites`    |

## Agents

Run `beatwright guide agent` for the [quickstart](agents/quickstart.md) or
`beatwright guide` for all offline topics. The
[CLI contract](agents/cli-contract.md) defines JSON responses, failure codes,
exit statuses and server readiness.

- [Optimize an osu! storyboard](guides/optimize.md) or use
  `beatwright guide optimize`.
- [Troubleshoot a build](guides/troubleshooting.md) or use
  `beatwright guide troubleshooting`.

## Reference

| Page                                        | Purpose                                                |
| ------------------------------------------- | ------------------------------------------------------ |
| [CLI](reference/cli.md)                     | Every command, option and default (generated)          |
| [Authoring API](reference/author-api.md)    | Every name in `beatwright.author.__all__` (generated)  |
| [Python build API](reference/build-api.md)  | Supported imports and build signatures (generated)     |
| [Project files](reference/project-files.md) | What lives in a project directory                      |
| [Environment](reference/environment.md)     | Platform, tools and environment variables              |
| [Fidelity](reference/fidelity.md)           | Delivery tolerances and osu! adapter limits            |
| [Lyric editor](reference/lyrics-editor.md)  | Routes, state shape, keyboard and failures             |
| [Glossary](reference/glossary.md)           | Project, generation, scene, timeline, page, cue, track |

## Architecture

| Page                                          | Purpose                                           |
| --------------------------------------------- | ------------------------------------------------- |
| [Overview](architecture/overview.md)          | Packages, the import rule and the two wheels      |
| [Preview](architecture/preview.md)            | The read-only player and the playback track       |
| [Lyric editor](architecture/lyrics-editor.md) | Revisioned writes, history and timeline staleness |
| [Performance](architecture/performance.md)    | Preview timing targets and manual checks          |
| [Spatial work](architecture/spatial.md)       | Where to implement geometry and how to test it    |

[Architecture decisions](architecture/adr/index.md) explain the alternatives and
tradeoffs behind the design.

## Releases

Use the [release checklist](guides/release-checklist.md) to prepare a release.
The [release record](releases/1.0.0.md) lists the files, reference hashes and
platform test results.
