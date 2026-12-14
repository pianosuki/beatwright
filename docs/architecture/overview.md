# Architecture overview

The core wheel contains the pure Python `beatwright` package for authoring,
inspection and validation. Rendering, preview and export also need the engine
wheel, which supplies the native evaluator, the Wasm kernel and the timeline
worker. `beatwright.runtime.engine` locates and verifies the evaluator bundle.
The timeline worker has a separate identity check before use.

## Packages

| Unit              | Responsibility                                                                                         |
| ----------------- | ------------------------------------------------------------------------------------------------------ |
| `model`           | Exact values, curves, time, limits and shared records                                                  |
| `author`          | The Python scene API, including the scene root, factories and the compile entry                        |
| `project`         | Project files, revisions, assets and the musical clock                                                 |
| `compiler`        | Capture inputs, run declared Python in a child process, lower scenes and publish a complete generation |
| `runtime`         | Validate draw scenes, own native handles and read compiled timeline pages                              |
| `render`          | Shape text, prepare images and paths, and render sampled frames                                        |
| `preview`         | Check local requests, serve a generation and release resources when the session ends                   |
| `alignment`       | Install optional models, run the CPU worker and quantize lyric drafts                                  |
| `lyrics`          | Serve the local lyric editor and apply revisioned timing and wording edits                             |
| `imports`         | Read beatmaps and convert source storyboard data                                                       |
| `adapters`        | Input-adapter contracts that keep the core independent of source formats                               |
| `targets`         | Plan and publish video, playback or osu! delivery, with storyboard readback over the shared reader     |
| `demo`            | The bundled demo project                                                                               |
| `capabilities`    | The machine-readable catalog and the doctor checks                                                     |
| `net`             | Loopback validation shared by both servers                                                             |
| `cli`             | Parse commands and dispatch them                                                                       |
| `engine` (bundle) | The verified native and Wasm payload, shipped by the engine wheel                                      |

## The import rule

The model holds shared records for the exact evaluator, draw scenes,
composition, text runs, text requests and paint partitions. It imports only the
standard library, so other packages can import it without creating a cycle. The
renderer and runtime both use these records. The runtime uses the renderer to
reproduce and decode sources when verifying new publication data.

`make check` compares package imports with `tools/imports-baseline.txt` and
checks the graph for cycles. Adding an edge fails the check. When you remove an
edge, remove its baseline entry too.

## Runtime shape

The Rust evaluator supplies the same numerical operations to PyO3 and
WebAssembly. A dedicated browser worker owns the Wasm instance and the player
follows the audio clock. Python scene compilation runs separately, so the last
successful generation remains available during an edit.

The playback build samples a compiled sprite timeline into a paged vector track
under `PROJECT/playback`. The preview verifies the track against the timeline
content digest and draws its image quads with WebGL. The exact native sampler
handles timeline inspection without a playback track. See [Preview](preview.md).

Video draws the native generation at each exact frame time. The osu! adapter
plans its delivery separately and reports changes to timing and appearance.
Exports publish output directories with a manifest. A failed export leaves the
previous delivery intact.

The lyric editor runs on its own loopback server with a separate player. It uses
the project's revisioned writes. See [Lyric editor](lyrics-editor.md).
