# Glossary

| Term          | Meaning                                                                                                                                         |
| ------------- | ----------------------------------------------------------------------------------------------------------------------------------------------- |
| Project       | One directory with `project.json`, `lyrics.json` and scene modules                                                                              |
| Revision      | The integer a project write must match. The project rejects stale revisions.                                                                    |
| Generation    | One complete published build of a project, addressed by its digest                                                                              |
| Scene         | A canvas and ordered drawables on the project clock, built by `build(ctx)`                                                                      |
| Timeline      | Drawables on the project clock. `build_timeline(ctx)` can produce a sprite timeline that compiles to flat images, or a connected path timeline. |
| Timeline page | One compiled slice of a timeline, stored under `timeline/`                                                                                      |
| Playback page | One slice of a paged playback track, two seconds by default, under `playback/`                                                                  |
| Plan          | The osu! adapter's decision list for one delivery, before it writes                                                                             |
| Cue           | One timed lyric unit, stored as a word in the lyric model                                                                                       |
| Phrase        | An ordered group of cues, usually one line                                                                                                      |
| Track         | A lyric track. A playback track and an audio recording are always named as such                                                                 |
| Delivery      | One target output such as a video, osu! storyboard or playback track                                                                            |
| Readback      | Rendering a built artifact to compare it with the native scene                                                                                  |
| Fidelity      | The accepted deviation between the authored path and a delivery                                                                                 |
| Engine        | The native evaluator and Wasm kernel. The engine wheel also ships the timeline worker.                                                          |
| Bundle        | The engine files and their manifest, installed from the engine wheel or built by `make dev`                                                     |
