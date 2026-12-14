# Lyric editor

`beatwright lyrics` runs on a separate loopback server. It reads and writes
project records through `beatwright.project`. Its requests use project data
without running project Python or rendering scenes. For the timing workflow, see
[Timing lyrics](../guides/timing-lyrics.md).

## Revisioned writes

Every edit is a revisioned write through `beatwright.project`. The server
returns the current revision if it rejects a stale write. The page fetches fresh
state and retries a text or timing edit once if the cue's text, onset and
release are unchanged. A lead edit also checks the original millisecond and beat
values for that edge. If the retry would overwrite another edit, the page stops
the queue and displays the unsaved values.

The editor writes a drag once, on release. Timing fields save on change. Text
saves after 600 ms of idle time or on blur or Enter. It defers scheduling text
saves during IME composition.

## Automatic timing

Each session runs one job at a time. Separate tabs keep their own drafts. The
browser supplies a lyric sheet, language, grid and project revision. The server
resolves the audio from the project and checks the file and duration before
allowing setup.

`beatwright.alignment` runs a separate Python 3.12 process for each step. The
first process decodes the recording and saves acoustic scores. The English and
Japanese models also separate vocals to estimate held notes. A second process
matches the words to the scores. Changes to the sheet or tempo reuse the audio
analysis. A different recording, model, dependency lock or worker invalidates
it.

Only the host quantizes the result. The editor holds the draft in memory until
the user selects a new or empty track and applies the draft. The server checks
the revision and recording again before saving. Cancelling stops the subprocess
group and discards the draft. Completed audio analysis survives cancellation.
See [local models](../reference/lyrics-editor.md#local-models) for storage and
removal.

## Timing imports

The server and CLI use the same timing reader. The browser passes the original
JSON text so duplicate fields can be rejected before an edit. It never sends a
local path. The reader validates every cue and checks the recording digest for
automatic timings. If the import creates a track, the reader commits it and its
cues together.

Automatic imports and passage previews share one quantizer. It considers nearby
ticks for all the starts together. Two starts can compete for the same tick, so
it keeps the cheapest ordered path and reserves a tick for the final release. It
fits each end between its start and the next start. A reviewed word splits the
search into two independent passages. Audio bounds can fall between beats. The
quantizer rounds inward at those bounds.

The editor uses a separate cookie name for each port. Opening a second project
on the same host keeps the first project's session active.

## History

The project stores a bounded record-diff history in `project.json`. Each entry
holds the changed records by ID, the state hashes before and after the edit, and
the operation kind. The project caps history by entry count and bytes. Undo and
redo reject a patch if its state hash differs from the current state.

The first write to a project with full-snapshot history normalizes the history.
The page shows a preparing status during that write.

## Timeline staleness

A compiled sprite timeline stores cue wording in glyph rasters and cue windows
in its page rows. A wording or timing edit makes the registration stale until
`beatwright timeline compile` runs again. The editor shows a stale badge and the
recompile command. A legacy registration with neither an input digest nor a
project revision also shows as stale until the next compile.

The editor checks the project and lyric records and the installed manifest
digest. `inspect` and timeline delivery also check captured sources. A source
edit can make delivery refuse the timeline until it is recompiled, even when the
editor's records still match.

## Page reuse

A cold compile builds every sprite page and the page index. A page identity
covers its ordered items, resolved cue wording, fonts, fidelity classes, target,
global ordinal and producer identity. `timeline/page-inputs.json` maps each
input digest to a verified page digest. With all other inputs fixed, a wording
edit rebuilds the pages that contain the changed cue and copies the rest from
the previous verified publication. The compiler verifies new pages and uses
digest checks for the copied pages and artwork, so unchanged pages and PNGs need
no new decode.

Page reuse still runs the project's `build_timeline` Python. It skips lowering
and revalidating the contents of reused pages, while publication still checks
their bytes.

## Transport

The editor has its own transport because the preview's module-level player
exports no clock API. Cue times are integer milliseconds on disk. Grid-based
edits use the server's exact `MusicalClock`. The timing fields accept whole
milliseconds. Automatically timed cues must stay on the beat grid. Wheel and
drag scrubbing use the local tempo map without writing project records. The
editor seeks the audio element when scrubbing settles.

The server reads audio and background files from paths in the project record and
keeps the files read-only. Clients supply no paths. See the routes and state
shape in the [reference](../reference/lyrics-editor.md).
