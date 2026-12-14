# Environment

Beatwright targets Linux x86-64 with glibc 2.34 or newer and standard-GIL
CPython 3.15. The core wheel is pure Python. The ABI-specific engine wheel
contains the native evaluator, the Wasm kernel and the timeline worker.

## Required tools

| Tool                                      | Needed for                                           | Check                                    |
| ----------------------------------------- | ---------------------------------------------------- | ---------------------------------------- |
| FFmpeg and FFprobe with `libx264` and AAC | Video export                                         | `beatwright doctor PROJECT --json`       |
| FFmpeg and ffprobe                        | Decoding a recording for automatic lyric timing      | `ffmpeg -version`, `ffprobe -version`    |
| `alignment` extra                         | Installing the CPU timing worker and language models | `beatwright lyric status ja`             |
| FriBidi (`libfribidi0`, `fribidi`)        | Text shaping                                         | `beatwright doctor PROJECT --json`       |
| Chromium                                  | `make check-browser`, the headed preview benchmark   | `BEATWRIGHT_CHROMIUM` selects the binary |
| Node and npm                              | Building the browser pages from a checkout           | `make dev`                               |

## Variables

The optional [lyric timing models](lyrics-editor.md#local-models) and private
audio analysis live in `$XDG_DATA_HOME/beatwright/alignment`. The default is
`~/.local/share/beatwright/alignment`.

| Variable                       | Default              | Effect                                                                            |
| ------------------------------ | -------------------- | --------------------------------------------------------------------------------- |
| `BEATWRIGHT_ENGINE_BUNDLE`     | the installed engine | Selects a development bundle manifest built by `make dev`                         |
| `BEATWRIGHT_TIMELINE_RASTER`   | the installed worker | Selects a timeline raster worker in a checkout                                    |
| `BEATWRIGHT_VIDEO_WORKERS`     | `min(4, CPUs)`       | Raster workers for one video build. `0` selects the default.                      |
| `BEATWRIGHT_WORKER_MEMORY_MIB` | `4096`               | Address-space limit for the scene worker, in MiB                                  |
| `BEATWRIGHT_WORKER_PROCESSES`  | `4096`               | Process limit for the scene worker                                                |
| `BEATWRIGHT_INPUT_MIB`         | `1024`               | Operator cap on a project's captured input budget, in MiB                         |
| `BEATWRIGHT_EXTERNAL_MIB`      | `4096`               | Operator cap on a project's external media budget, in MiB                         |
| `BEATWRIGHT_LEASED_MIB`        | `8192`               | Operator cap on a project's leased input budget, in MiB                           |
| `BEATWRIGHT_TIMEOUT_SECONDS`   | `1800`               | Operator cap on a project's scene-build timeout                                   |
| `BEATWRIGHT_ARTWORK_PIXELS`    | 64 Mi-pixels         | Advisory for decoded artwork, up to 1 Gi-pixels                                   |
| `BEATWRIGHT_ARTWORK_BYTES`     | 64 MiB               | Advisory for encoded artwork, up to 1 GiB                                         |
| `BEATWRIGHT_FORMAT`            | unset                | `json` selects JSON output on commands that support it                            |
| `BEATWRIGHT_PYTHON`            | `.venv/bin/python`   | Interpreter used by the browser test and benchmark helpers                        |
| `NO_COLOR`                     | unset                | Disables automatic colors in diagnostics. `--color` set to `always` overrides it. |

A source checkout can also load the bundle built in its package tree. Each PNG
must fit within 16 MiB and 4 Mi-pixels. The artwork variables set the
verification advisory and bound prepared raster work. A build can fail if the
prepared set needs more than those settings allow.

## Exit codes

| Code  | Meaning                            |
| ----- | ---------------------------------- |
| `0`   | Success                            |
| `1`   | A refusal or a failed build        |
| `2`   | Invalid usage                      |
| `3`   | A preflight check that cannot pass |
| `4`   | A revision conflict                |
| `70`  | An internal error                  |
| `130` | Interrupted                        |

`beatwright capabilities --json` prints the same table as `exit_codes` together
with the command catalog.
