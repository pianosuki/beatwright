# Project files

`beatwright init` creates the project directory. Revisioned operations update
the project records. Those records can refer to media or declared Python
dependencies outside the directory.

```text
PROJECT/
  project.json          records, settings, media paths, history
  lyrics.json           tracks' phrases, words, cue times and review state
  scenes/               Python scene and timeline modules
    __init__.py
    main.py
  assets/imported/      artwork and fonts registered by the CLI
  sources/lyrics/       lyric text imported from files
  media/                audio and background imported from an osu! beatmap
  timeline/             compiled timeline pages, written by timeline compile
  playback/             paged playback track, written by build playback
  build/                delivery output, written by build
  .cache/assets/        prepared path rasters, keyed by content digest
  .gitignore
```

The scaffold's `.gitignore` excludes `build/`, `playback/`, `.cache/`, the
journal and both backup files. `project.json` and `lyrics.json` are the records
the editor changes. The CLI can also create source and output files, which have
their own commands. Keep the project records and authored inputs under source
control.

Before replacing the records, a write copies the previous complete pair to
`.project.backup.json` and `.lyrics.backup.json`, then records the new pair in
`.transaction.json`. On a writable project, the next read finishes a valid
pending transaction. If the two record revisions still disagree, loading fails
and asks you to restore the backups.

The `canvas` is the logical grid every drawable draws on, 960 by 540 by default.
Direct osu! timeline delivery requires the 960-by-540 reference stage exactly.
The osu! scene planner can fit a different canvas to that stage.

`data/` and `scenes/` are the default source roots. Set the roots for the scene
build with `beatwright project scenes`. The capture includes files from declared
roots. A missing file outside those roots can produce a diagnostic listing them.
Project Python retains the invoking account's access to the host filesystem.

## project.json

| Key                                 | Contents                                                                                                                             |
| ----------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------ |
| `schema_version`                    | Project schema version. The reader rejects an unsupported version.                                                                   |
| `id`, `name`, `revision`            | Identity and the revision every write must match                                                                                     |
| `canvas`                            | Logical canvas size and space                                                                                                        |
| `tempo_map`                         | Exact tempo segments with `start_ms`, `quarter_ms`, numerator and denominator                                                        |
| `sections`, `markers_ms`            | Section windows and named times                                                                                                      |
| `tracks`                            | Lyric tracks with language, role and visibility                                                                                      |
| `media`                             | `audio_path` and `background_path`. The server opens the media read-only.                                                            |
| `settings`                          | Editor and project preferences such as `snap_divisor`                                                                                |
| `source`                            | The osu! source record, when the project was imported                                                                                |
| `imported_assets`, `imported_fonts` | Registered artwork and fonts                                                                                                         |
| `history`                           | Bounded record-diff history. Undo and redo each hold up to 50 entries, with an 8 MiB combined budget. The oldest entries drop first. |

`revision` increases with every record write. A command that edits records takes
the expected revision and rejects a stale value. See
[Authoring](https://github.com/pianosuki/beatwright/blob/main/docs/guides/authoring.md#revisions).

## lyrics.json

Phrases hold their track, source line, split mode, words and optional repeat
link. A word carries `text`, `onset_ms`, `release_ms`, lead in and out, fades,
`review_status`, evidence and its ID. Times are integer milliseconds on disk.
Grid-based edits snap through the project's exact clock.

## Generated directories

| Directory      | Producer                      | Contents                                                |
| -------------- | ----------------------------- | ------------------------------------------------------- |
| `timeline/`    | `beatwright timeline compile` | Page files, `manifest.json` and `page-inputs.json`      |
| `playback/`    | `beatwright build playback`   | Page files (two seconds by default) and `manifest.json` |
| `build/osu/`   | `beatwright build osu`        | The `.osb`, its textures and `manifest.json`            |
| `build/video/` | `beatwright build video`      | The MP4 and its manifest                                |

A registered compiled timeline takes precedence over the scene build for
preview, video and osu! delivery. Its record holds the project revision and
digests of the records and sources used in the compile. The editor can report
staleness after a lyric edit, and delivery can reject a timeline after a source
edit.

The full set of environment variables that bound these builds is in
[Environment](environment.md).
