# Troubleshoot a build

Run these checks in the same environment that produced the error. Replace
`PROJECT` with your project directory. These commands read the records and media
without running scene Python.

```sh
beatwright doctor PROJECT --json
beatwright inspect PROJECT --json
beatwright validate PROJECT --json
```

Check `data.checks.ready` for the intended target, `data.project.revision` for
the latest edit, and any issues from validation. Keep the original error and the
command that produced it.

## When a build fails

Read the command's response before retrying. Exit 0 means the command completed.
Check any verdict in the result. For exit 3, read the failed check on stdout.

| Error                | Next step                                                                                                                                                                                           |
| -------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `stale_revision`     | Run `inspect`, compare the other edit and retry once with `project.revision` if the edit still applies. If a conflict recurs, check which process is editing the project.                           |
| `stale_timeline`     | Run the recompile command in the message. Use `--allow-stale-timeline` only to export the earlier build deliberately.                                                                               |
| `scene_build_failed` | Find `scene_file` and `line` for each entry in `error.details`. The message repeats `file:line`. Fix the module without editing project records. Run `scene list` and `validate` before rebuilding. |
| `missing_media`      | Check `doctor PROJECT` and use `beatwright track relink-audio` or `track relink-background` to repair the path. Leave the scene alone.                                                              |
| `unsupported_target` | Run `plan` and choose from `operations[].alternatives`.                                                                                                                                             |

If a scene exceeds its compile budget, retry with other builds stopped. Check
the number of samples and inspect loops before
[raising the project’s time limit](optimize.md#time-a-timeline-edit).

A syntax error in an edited source file can also stop a compiled timeline
export. Check that `scene list` succeeds and `validate` reports no
`scene_syntax` issues. If preview is running, inspect `/api/preview-state` for
the current generation, error details and worker log. If the problem persists,
include the original error and a minimal scene in the bug report. Remove private
filenames and media.

## Revisions and concurrent edits

Use the revision you read for each managed edit. The lyric editor writes to the
same files. A conflict means the project changed, so read it again before
applying another edit. `--revision current` reads the revision just before
writing. It cannot tell you what changed since you last inspected the project.

If Beatwright reports a conflicting interrupted transaction, keep a copy of the
entire project, including hidden files. Compare `project.json` and `lyrics.json`
with the two backup files and `.transaction.json`. Restore a matching pair in a
separate folder before resuming work. A journal from a different project or an
older revision cannot recover newer edits.

## Staleness

| Artifact           | Becomes stale when                                            | Detect with                                     |
| ------------------ | ------------------------------------------------------------- | ----------------------------------------------- |
| Scene build        | A scene source file is saved                                  | `scene list` recompiles and the preview reloads |
| Compiled timeline  | The inputs change or the installed manifest no longer matches | `inspect` → `timeline.stale`                    |
| Last osu! delivery | Any input the build captured changes after the build          | `inspect` → `delivery.stale`, `changed`         |

Run `inspect` to read `project.revision`, `timeline` (`sha256`, `revision`,
`stale`) and `delivery` (`path`, `stale`, `changed`). `delivery.changed` names
the captured entries that moved since the build. The build also records the
installed Python package names and versions. Installing an extension can
invalidate the export with no file edits. Verify the archive in the build
environment or rebuild and check it again. Keep separate environments for
concurrent jobs that need different packages.

A stale compiled timeline is refused by `build`, `plan` and `estimate` with
`code: "stale_timeline"`. Recompile it, or pass `--allow-stale-timeline` to
deliver an older build whose files still match its registration. The lyric
editor checks the records and manifest. Use `inspect` to check the Python
sources too.

Undo restores project records. If you undo a recompile, the previous manifest
may no longer be on disk. Recompile to regenerate the missing output. Keep
authored files outside `timeline/`. If Beatwright finds an unexpected file
there, move it to a safe location before retrying. A folder named
`.previous-timeline-*` may contain a previous generation whose ownership
Beatwright could not verify.

## What cannot be delivered

The osu! format has no general affine transform. Large command counts can slow
playback. Run `plan` to check which parts of your scene need a raster image or a
rewrite.

| Construct                                    | Outcome                     |
| -------------------------------------------- | --------------------------- |
| Animated motion maps                         | Use a compiled timeline     |
| Animated opacity products                    | No direct command available |
| A clipped region or overlapping static layer | Needs a PNG raster          |
| Moving groups                                | Needs a raster or a rewrite |
| Fractional times and color effects           | Limited command support     |

Preview and video still use the full native scene. The plan names the scene and
operation it cannot deliver, and lists other ways to export it in
`alternatives`.

## Limits

| Limit                    | Value                                     |
| ------------------------ | ----------------------------------------- |
| Scene compile budget     | 6 s per build                             |
| Captured inputs          | 64 MiB                                    |
| Copied external media    | 1 GiB                                     |
| Video workers            | 4, or `BEATWRIGHT_VIDEO_WORKERS`          |
| Decoded artwork advisory | 64 Mi-pixels and 64 MiB, raisable to 1 Gi |
| Per-image PNG admission  | 16 MiB and 4 Mi-pixels, hard              |

Project Python runs as the invoking account with the inherited environment. The
worker has no sandbox. Review the project before compiling it. `inspect` and
`validate` never run project code.
