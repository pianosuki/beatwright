# Lyric editor reference

`beatwright lyrics PROJECT` serves one page from a loopback FastAPI app. The
command prints a URL with a per-run token. Every route requires the token. The
first visit with that URL stores it in an `HttpOnly` cookie. The editor serves
audio and background files only when they resolve inside the project directory.
For the workflow, see
[Timing lyrics](https://github.com/pianosuki/beatwright/blob/main/docs/guides/timing-lyrics.md).
For the write path and timeline staleness, see
[Lyric editor architecture](https://github.com/pianosuki/beatwright/blob/main/docs/architecture/lyrics-editor.md).

## Routes

```text
GET    /                        lyrics.html
GET    /lyrics/{asset}          page assets
GET    /api/lyrics-state        compact project and lyric view
GET    /api/snap                snap one millisecond value to the project grid
GET    /api/media/audio         project audio, range requests
GET    /api/media/background    project background, if present
POST   /api/import-lyrics       append phrase-per-line cues
POST   /api/import-timing       import a Beatwright timing document
PATCH  /api/words/{id}          text, timing, lead
POST   /api/words/move          move a selection by one delta
POST   /api/lines               add a line on the active grid
POST   /api/words/insert        insert one grid interval beside or within a cue
POST   /api/words               add a cue at explicit times
POST   /api/words/remove        remove a selection in one revision
DELETE /api/words/{id}          remove one cue
POST   /api/words/{id}/split    split at a millisecond
POST   /api/words/merge         merge adjacent cues
POST   /api/tracks              create a track with a name, optional role and language
PATCH  /api/tracks/{id}         update name, role, language, color or visibility in changes
POST   /api/tracks/{id}/move    reorder a track by index or direction
DELETE /api/tracks/{id}         remove a track and optionally its lyrics
POST   /api/history/undo        undo one edit
POST   /api/history/redo        redo one edit
```

For optional routes, see [Automatic timing requests](#automatic-timing-requests)
and [Passage previews](#passage-previews).

`POST /api/words/merge` takes `word_ids` in lyric order. Supply at least two
consecutive cues in one line. You can also pass `first_id` and `second_id` for a
pair. Optional `text` replaces the joined words. By default, character imports
join without spaces and whitespace imports use one space between words.

`POST /api/tracks/{id}/move` accepts either the zero-based destination `index`
or a `direction` of `"up"` or `"down"`. A move takes one undo step regardless of
distance.

Both import routes take a `track_id`. Pass `null` to create a track in the same
revision. Automatic timings require a new or empty track. To delete a track that
contains lyrics, include `"remove_phrases": true` in the request body.

`POST /api/lines` accepts `track_id` (or `null` for a new track), `text`,
`start_ms`, `split_mode` (`whitespace` or `character`) and an optional
`divisor`. The line must fit between existing lines. Each cue occupies one
interval. `POST /api/words/insert` accepts `word_id`, `text`, `position` and an
optional `divisor`. Positions `before` and `after` require free space. Positions
`start` and `end` shorten the selected cue by one interval. Both routes return
the new cue's `word_id` in `detail`. Removing the last cue through the editor
also removes its line.

Every write takes the expected project revision. A stale write returns 409 with
the current revision. The page fetches fresh state and retries a text or timing
edit once when the cue's text, onset and release are unchanged. Lead edits also
check both representations of the affected lead (milliseconds and beats). An
unresolved conflict stops queued writes. Copy any unsaved edits before
reloading. Each successful write returns the new compact state and its ETag.

A group move returns `detail.moved_count` and the IDs of the cues that moved. If
the offset snaps every cue back to its original position, the revision, review
flags and undo history stay unchanged.

The state ETag includes the project revision, the audio cache key, background
availability and whether the timeline is stale. The key depends on the audio
path, file size and modification time. A read with a matching ETag returns 304.
Before returning state, the project loader completes a valid pending journal
when the directory is writable.

The server reads audio and background paths from the project record and opens
those files read-only. Clients supply no paths. The editor shares
`LocalAccessMiddleware` with the preview to check the loopback client, Host and
Origin.

## State shape

`lyrics-state` carries project identity, canvas, media status, tempo map,
tracks, sections, settings, phrases, cue windows, pending reimport decisions,
validation issues and history counts. It also reports whether history needs
normalization, plus timeline status and the recompile command. The response
omits imported asset tables, scene configuration and compiled timeline data.

The state includes word onset, release, lead in and out, fades and review
status. Words from an alignment can carry read-only `review_flags`. Repeat links
belong to phrases. The full evidence stays in the lyric records on disk. Cue
times are integer milliseconds on disk. Grid-based edits use the server's exact
`MusicalClock` to snap times. Direct timing fields accept whole milliseconds.
For automatic cues, any new onset or release must land on a supported tick.

## Keyboard

These shortcuts apply outside text inputs and open dialogs.

| Key                   | Action                                                               |
| --------------------- | -------------------------------------------------------------------- |
| Space                 | Play or pause                                                        |
| Up / Down             | Select the previous or next cue. Shift extends the selection.        |
| Left / Right          | Scrub by the current subdivision. Shift scrubs ten steps.            |
| Ctrl+Left / Right     | Nudge the selection by the subdivision. Ctrl+Shift nudges ten steps. |
| `[` / `]`             | Snap onset or release to the grid at the playhead.                   |
| Home / End            | Seek to the start or end                                             |
| `S`                   | Split at the playhead                                                |
| `M`                   | Merge consecutive selected cues on one line                          |
| Delete                | Remove the selection                                                 |
| `F`                   | Select the next flagged cue on a visible track.                      |
| `P`                   | Replay the selected word with 500 ms on each side.                   |
| `T`                   | Snap the selected word to the grid at the playhead.                  |
| `R`                   | Review the current flagged word and go to the next flag.             |
| `L`                   | Loop the selected line                                               |
| Ctrl+Z / Ctrl+Shift+Z | Undo and redo                                                        |
| Escape                | Cancel a drag, clear the selection, or close a dialog                |

The timeline is focusable and shows a focus ring. Text inputs and open dialogs
keep their native keys. Elsewhere the page handles Space, the arrows and
Home/End. A polite live region announces selection changes.

## Import and tokenization

Import is an explicit action. The default splits on whitespace. Character mode
uses one cue per non-space grapheme. Use it for Japanese lines without spaces.
The project records the split mode on the phrase and uses it on reimport.

The editor places pasted lyrics on the project grid and marks them proposed
until you edit or review them. Character cues can have touching core spans. The
issues panel reports `core_overlap` warnings by track and phrase.

### Timing files

`POST /api/import-timing` takes a revision, a `track_id` and the original UTF-8
JSON as `text`. Use `null` for the track ID to create a track in the same
revision. The browser sends file contents only. The CLI accepts the same file
with `beatwright lyric timing PROJECT TRACK_ID FILE --revision N`.

The [timed lyrics example](../../examples/timed-lyrics/README.md#timing-file)
shows a plain document. Each phrase contains at least one cue. A file can have
up to 4,096 cues and 1 MiB. Cues start as proposals.

For automatic timings, include an `alignment` object alongside `schema_version`
and `phrases`. Set `language` to `en`, `ja` or `pt-BR` and `audio_sha256` to the
lowercase SHA-256 digest of the original recording bytes. The recording must
match the project's linked audio. Use an empty track. Times must be nonnegative,
in performance order and free of overlaps.

Automatic timing supports quantized music only. The project tempo map supplies
the beat offset, tempo changes and meter. The browser sends the current grid as
`divisor` on import, passage preview and move. Omit it to use the project
setting (default 2). Set that with
[`beatwright project snap`](cli.md#beatwright-project-snap). Allowed values are
1, 2, 3, 4, 6, 8, 12 and 16.

The server snaps both ends before it returns a preview or writes the import. At
a 3:2 tempo change, the incoming pulse can land on a triplet just before the
change. The default grid also recognizes that pickup. If the cues cannot fit,
the request fails without changing the project. Plain timing files preserve the
supplied millisecond values.

Each automatic cue also needs a `flags` array. Use `[]` for no flags or a
combination of these values without duplicates.

| Flag                  | What to check                                                           |
| --------------------- | ----------------------------------------------------------------------- |
| `check_lyrics`        | Check whether the lyric sheet matches the recording, including repeats. |
| `timing_disagreement` | Estimates for one word differ.                                          |
| `phrase_disagreement` | Estimates differ across a run of words. Listen to the line.             |
| `rhythm_deviation`    | The word falls outside a nearby pulse.                                  |
| `repeat_variation`    | Another occurrence of this line has different timing.                   |
| `inferred_repeat`     | The aligner inferred another occurrence of this line.                   |

The editor shows flags on proposed cues. Reviewing a cue keeps the original
evidence in the project. The file import never marks a cue as reviewed.

### Local models

The `alignment` extra installs uv. First setup installs a shared CPU environment
(about 1.1 GB on disk) and the files needed for the selected language. Allow
additional space for the package cache and temporary files.

| Language                       | Models                                                    | First model download |
| ------------------------------ | --------------------------------------------------------- | -------------------- |
| English (`en`)                 | [Music lyrics CTC][ctc] and [Spleeter][sp] for held notes | 2.40 GB              |
| Japanese (`ja`)                | [RomajiASR][rom] and [Spleeter][sp]                       | 254 MB               |
| Brazilian Portuguese (`pt-BR`) | [Music lyrics CTC][ctc]                                   | 2.33 GB              |

Models are shared across languages. Check the linked publishers' terms before
use. Beatwright verifies each download against its SHA-256 digest. Run
`beatwright lyric status ja --verify` to recheck the installed files or
`beatwright lyric setup ja` to repair them.

The worker reads a local WAV, Ogg, Opus, MP3, FLAC or M4A file. It keeps audio
analysis under `$XDG_DATA_HOME/beatwright/alignment/features` (default
`~/.local/share/beatwright/alignment/features`). Treat that folder as private.
English and Japanese analysis includes an isolated vocal recording. Changes to
lyrics or tempo can reuse the same analysis. Close the editor and stop any
timing jobs before removing the features directory to clear it. Removing the
parent `alignment` directory also removes installed models and the worker
environment.

### Automatic timing requests

The CLI enables `project.auto_timing` when the optional installer is available.
An embedded editor opts in with `create_app(..., automatic=True)`. The browser
cannot supply executable code, download URLs or audio paths.

- `GET /api/alignment/status?language=ja` reports setup status, missing model
  bytes and sources without downloading anything.
- `POST /api/alignment/start` takes `revision`, `language`, `text`, optional
  `divisor` and optional `install` (default false). It returns a `job` ID.
  Clients can supply their own fresh ID (32 lowercase hex digits) to cancel even
  if the start response is lost. Only `install: true` permits setup. One job
  runs at a time.
- `GET /api/alignment/jobs/{job}` returns `state` and `message`. States are
  `running`, `ready`, `cancelled` and `error`. A ready draft includes counts for
  `lines`, `words` and `flags`.
- `POST /api/alignment/cancel` takes `job` and discards the draft. The response
  waits for the worker to exit. Repeating a cancellation is safe. The session
  keeps up to eight recent jobs so tabs can review separate drafts.
- `POST /api/alignment/apply` takes `job` and `revision`. It checks the project
  revision and recording again. Supply the ID of an empty track in `track_id` to
  fill it. Omit the field or pass `null` to create a track.

### Passage previews

The local worker handles passage previews for automatic tracks. An embedded
editor can supply its own trusted `align` callback to `create_app`. It receives
a list of lines and two integer millisecond bounds and returns an automatic
timing document for the linked recording. Both options set `project.retiming` in
editor state and enable two routes.

- `POST /api/retime/preview` takes `revision`, `phrase_ids`, `start_ms`,
  `end_ms` and `text`. Choose consecutive automatic lines on one track within
  one section. Limits are 60 seconds, 64 lines, 512 words and 5,000 characters.
  The new words must match the supplied text and fit between the neighboring
  cues. When the passage contains reviewed words, keep the wording and line
  breaks unchanged. Each reviewed cue bounds the search on either side and keeps
  its timing and display settings. The response contains `draft` and `phrases`.
- `POST /api/retime/apply` takes `revision` and the latest `draft` ID from this
  server. It rechecks the revision and recording, then replaces the passage in
  one undo step. A new preview supersedes the previous one. Matching words keep
  their IDs, lead times and fades.

## Failure handling

| Failure                 | Behavior                                                                                                                           |
| ----------------------- | ---------------------------------------------------------------------------------------------------------------------------------- |
| Missing audio           | The page opens with playback and waveform disabled. You can still edit timing. A banner points to `beatwright track relink-audio`. |
| Missing background      | The stage stays dark without raising an error.                                                                                     |
| Invalid project         | The command exits with the project error before serving                                                                            |
| Stale revision          | The page keeps unsaved field text, shows the conflict and offers to reload.                                                        |
| Waveform decode failure | The page hides the waveform and shows a message. Timing and playback stay available.                                               |
| Import over 1 MiB       | The server rejects the import and reports the limit.                                                                               |
| Linked repeat           | The page disables structural edits and explains why. Timing and text follow the override rules.                                    |
| Pending reimport        | A read-only banner points to `beatwright lyric resolve`.                                                                           |

[ctc]: https://huggingface.co/mrfakename/w2v-bert-2.0-music-lyrics-ctc
[rom]: https://github.com/Xiantaidu/RomajiASR
[sp]: https://huggingface.co/csukuangfj/sherpa-onnx-spleeter-2stems
