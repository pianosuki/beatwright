# CLI reference

Run `beatwright --list` for subcommands or `beatwright COMMAND --help` for
flags. Every command accepts `--json`, `-q`/`--quiet`, `-v`/`--verbose` and
`--no-progress`. See [Global options](#global-options) for details. Put
`--color` before the command to control diagnostic colors.

## Commands

| Command                                        | Purpose                                                      |
| ---------------------------------------------- | ------------------------------------------------------------ |
| [`build`](#beatwright-build)                   | Export a storyboard, video or playback track                 |
| [`capabilities`](#beatwright-capabilities)     | List available commands or inspect one command               |
| [`check`](#beatwright-check)                   | Verify playback and osu! delivery                            |
| [`cue`](#beatwright-cue)                       | Add, remove, split, merge or move display cues               |
| [`demo`](#beatwright-demo)                     | Create an eight-second demo with audio                       |
| [`doctor`](#beatwright-doctor)                 | Check local tools and optional project media                 |
| [`estimate`](#beatwright-estimate)             | Measure storyboard size or estimate video size               |
| [`guide`](#beatwright-guide)                   | Read an offline guide                                        |
| [`import`](#beatwright-import)                 | Manage project artwork and fonts                             |
| [`init`](#beatwright-init)                     | Create a project, optionally from audio or an osu! beatmap   |
| [`inspect`](#beatwright-inspect)               | Show project settings, revision and stale builds             |
| [`jobs`](#beatwright-jobs)                     | Inspect video export jobs                                    |
| [`library`](#beatwright-library)               | Find song folders, mapsets and difficulties                  |
| [`lyric`](#beatwright-lyric)                   | Import lyrics and review changes                             |
| [`lyrics`](#beatwright-lyrics)                 | Edit lyric text and timing in the browser                    |
| [`package`](#beatwright-package)               | Archive a build                                              |
| [`plan`](#beatwright-plan)                     | Check whether the project can export to osu!                 |
| [`preview`](#beatwright-preview)               | Preview Python scenes with audio and live reload             |
| [`project`](#beatwright-project)               | Edit project records                                         |
| [`refresh-rhythm`](#beatwright-refresh-rhythm) | Compare a saved phrase with a revised map and review changes |
| [`repeat`](#beatwright-repeat)                 | Link repeated lyric patterns                                 |
| [`rhythm`](#beatwright-rhythm)                 | Read attacks from a v14 beatmap without creating a project   |
| [`scene`](#beatwright-scene)                   | List or inspect compiled scenes                              |
| [`timeline`](#beatwright-timeline)             | Compile and inspect the native timeline                      |
| [`track`](#beatwright-track)                   | Edit lyric tracks                                            |
| [`validate`](#beatwright-validate)             | List timing and reference issues                             |

## Global options

| Option            | Default | Description                                        |
| ----------------- | ------- | -------------------------------------------------- |
| `--json`          |         | Print the result as JSON                           |
| `-q`, `--quiet`   |         | Hide the summary                                   |
| `-v`, `--verbose` |         | Add detail to the output                           |
| `--no-progress`   |         | Suppress progress on stderr                        |
| `--version`       |         | Print the version and exit                         |
| `--color`         | `auto`  | Use color for diagnostics (auto respects NO_COLOR) |

## `beatwright build`

Export a storyboard, video or playback track.

The forms 'build video PROJECT' and 'build PROJECT --target video' are
equivalent. The same applies to osu and playback.

```text
usage: beatwright build {osu,video,playback} PROJECT --output OUTPUT [options]
       beatwright build PROJECT --target {osu,video,playback} --output OUTPUT [options]
       beatwright build osu PROJECT (--check | --measure) [options]
       beatwright build PROJECT --target osu (--check | --measure) [options]
```

| Option                        | Default | Description                                                                     |
| ----------------------------- | ------- | ------------------------------------------------------------------------------- |
| `--target`                    |         | Output format                                                                   |
| `--output`                    |         | Directory for the exported files                                                |
| `--name`                      |         | Storyboard name without .osb (defaults to the imported metadata when available) |
| `--package-to`                |         | Write an archive at this fresh path                                             |
| `--package`                   | false   | Package the osu! build with its source mapset as an .osz                        |
| `--replace-source-storyboard` | false   | Omit an existing .osb from the packaged archive                                 |
| `--budget-bytes`              |         | Limit the projected osu! mapset size                                            |
| `--width`                     |         | Video pixel width                                                               |
| `--height`                    |         | Video pixel height                                                              |
| `--fps`                       |         | Video or playback frames per second                                             |
| `--page-seconds`              |         | Playback-track page duration in seconds (default 2)                             |
| `--crf`                       |         | H.264 quality setting (lower values give higher quality)                        |
| `--start-ms`                  |         | Start the video at this song time in milliseconds                               |
| `--end-ms`                    |         | Stop before this song time in milliseconds                                      |
| `--draft`                     | false   | Render at half resolution with the ultrafast preset                             |
| `--timeline`                  |         | Export a compiled timeline                                                      |
| `--timeline-sha256`           |         | Expected timeline manifest SHA-256                                              |
| `--allow-stale-timeline`      | false   | Export the previous timeline even if the project has changed                    |
| `--direct-only`               | false   | Reject groups and layers that need static raster images                         |
| `--check`                     | false   | Check osu! support without exporting files. Omit --output                       |
| `--measure`                   | false   | Measure osu! export size in a temporary directory. Omit --output                |

## `beatwright capabilities`

List available commands or inspect one command.

```text
usage: beatwright capabilities [-h] [--json] [-q] [-v] [--no-progress]
                               [path ...]
```

## `beatwright check`

Verify playback and osu! delivery.

```text
usage: beatwright check [-h] [--json] [-q] [-v] [--no-progress]
                        {playback,archive,optimize,experiment,budget,profile,save,render,compare,audit,compare-timeline} ...
```

## `beatwright check archive`

Compare each archived file with the export and its source mapset.

```text
usage: beatwright check archive [-h] [--json] [-q] [-v] [--no-progress]
                                [--replace-source-storyboard]
                                directory delivery archive
```

| Option                        | Default | Description                            |
| ----------------------------- | ------- | -------------------------------------- |
| `--replace-source-storyboard` | false   | Expect the original .osb to be omitted |

## `beatwright check audit`

Compare the storyboard with the scene at several times.

```text
usage: beatwright check audit [-h] [--json] [-q] [-v] [--no-progress]
                              [--max-frames MAX_FRAMES]
                              directory folder
```

| Option         | Default | Description                         |
| -------------- | ------- | ----------------------------------- |
| `--max-frames` | `24`    | Maximum number of frames to compare |

## `beatwright check budget`

Measure the mapset before and after ZIP compression.

```text
usage: beatwright check budget [-h] [--json] [-q] [-v] [--no-progress]
                               [--delivery DELIVERY] [--raw-limit RAW_LIMIT]
                               [--archive-limit ARCHIVE_LIMIT]
                               [--archive ARCHIVE] [--project-save]
                               mapset
```

| Option            | Default | Description                                                                         |
| ----------------- | ------- | ----------------------------------------------------------------------------------- |
| `--delivery`      |         | Include a separate directory with one .osb and sb/\*.png                            |
| `--raw-limit`     |         | Maximum unpacked size in bytes                                                      |
| `--archive-limit` |         | Maximum .osz size in bytes                                                          |
| `--archive`       |         | Keep the measured archive at a new .osz path                                        |
| `--project-save`  | false   | Also estimate an unsaved linear Sprite export after the observed osu!stable rewrite |

## `beatwright check compare`

Compare a storyboard frame with the original scene.

```text
usage: beatwright check compare [-h] [--json] [-q] [-v] [--no-progress]
                                directory folder time_ms
```

## `beatwright check compare-timeline`

Compare the compiled timeline with its exported osu! sprites.

```text
usage: beatwright check compare-timeline [-h] [--json] [-q] [-v]
                                         [--no-progress]
                                         [--max-frames MAX_FRAMES]
                                         [--at-ms AT_MS]
                                         [--checkpoints CHECKPOINTS]
                                         [--attacks ATTACKS]
                                         [--frames-out FRAMES_OUT]
                                         directory folder
```

| Option          | Default | Description                                                                   |
| --------------- | ------- | ----------------------------------------------------------------------------- |
| `--max-frames`  |         | Automatic checkpoint limit (2 to 128, default 24)                             |
| `--at-ms`       |         | Check only this millisecond (repeat up to 128 times, sorted and deduplicated) |
| `--checkpoints` |         | Check 1 to 65536 song times in milliseconds from a JSON array                 |
| `--attacks`     |         | Check every attack time in a captured v1 phrase                               |
| `--frames-out`  |         | Write each frame as JSON Lines to a new file with --checkpoints or --attacks  |

## `beatwright check experiment`

Review a change against a pinned set and visual cues.

```text
usage: beatwright check experiment [-h] [--json] [-q] [-v] [--no-progress]
                                   [--measurements MEASUREMENTS]
                                   [--project-save]
                                   stage baseline candidate brief output
```

| Option           | Default | Description                                                           |
| ---------------- | ------- | --------------------------------------------------------------------- |
| `--measurements` |         | JSON list of manual client measurements                               |
| `--project-save` | false   | Estimate how saving each linear export in osu!stable changes its size |

## `beatwright check optimize`

Try smaller linear sprite exports from one pinned baseline.

```text
usage: beatwright check optimize [-h] [--json] [-q] [-v] [--no-progress]
                                 [--merge-motion UNITS] [--round-motion UNITS]
                                 [--labels LABELS] [--only-feature NAME]
                                 [--protect-feature NAME]
                                 [--protect-ms START END]
                                 [--measurements MEASUREMENTS]
                                 [--project-save] [--max-seconds MAX_SECONDS]
                                 [--max-output-mib MAX_OUTPUT_MIB]
                                 stage baseline brief output
```

| Option              | Default | Description                                                   |
| ------------------- | ------- | ------------------------------------------------------------- |
| `--merge-motion`    | `[]`    | Try merging position commands within this error in osu! units |
| `--round-motion`    | `[]`    | Try rounding shared positions within this error in osu! units |
| `--labels`          |         | Sprite labels matching the baseline storyboard                |
| `--only-feature`    | `[]`    | Limit changes to these feature labels                         |
| `--protect-feature` | `[]`    | Keep these feature labels unchanged                           |
| `--protect-ms`      | `[]`    | Keep commands touching this interval unchanged                |
| `--measurements`    |         | Client measurements for the reference and trials              |
| `--project-save`    | false   | Estimate each stable editor rewrite                           |
| `--max-seconds`     | `600`   | Stop starting new trials after this many seconds              |
| `--max-output-mib`  | `2048`  | Limit the saved packages and reviews in MiB                   |

## `beatwright check playback`

Verify a playback track against the current compiled timeline.

```text
usage: beatwright check playback [-h] [--json] [-q] [-v] [--no-progress]
                                 [--at-ms AT_MS]
                                 directory [track]
```

| Option    | Default | Description                                     |
| --------- | ------- | ----------------------------------------------- |
| `--at-ms` |         | Read the nearest stored frame at this song time |

## `beatwright check profile`

Measure sprite and command peaks in an osu! storyboard.

```text
usage: beatwright check profile [-h] [--json] [-q] [-v] [--no-progress]
                                storyboard
```

## `beatwright check render`

Render one frame of an exported storyboard as a PNG.

```text
usage: beatwright check render [-h] [--json] [-q] [-v] [--no-progress]
                               [--linear] [--width WIDTH]
                               folder time_ms output
```

| Option     | Default | Description                                               |
| ---------- | ------- | --------------------------------------------------------- |
| `--linear` | false   | Preview a flat linear Sprite export over black            |
| `--width`  |         | Preview width in pixels. Requires --linear (default 1280) |

## `beatwright check save`

Compare flat, linear Sprite tracks before and after an editor save.

```text
usage: beatwright check save [-h] [--json] [-q] [-v] [--no-progress]
                             before after
```

## `beatwright cue`

Add, remove, split, merge or move display cues.

```text
usage: beatwright cue [-h] [--json] [-q] [-v] [--no-progress]
                      {add,remove,split,merge,move} ...
```

## `beatwright cue add`

Add a display cue.

```text
usage: beatwright cue add [-h] [--json] [-q] [-v] [--no-progress]
                          [--after-id AFTER_ID] --revision REVISION
                          directory phrase_id text onset_ms release_ms
```

| Option       | Default | Description                                                    |
| ------------ | ------- | -------------------------------------------------------------- |
| `--after-id` |         | Insert the cue after this cue ID                               |
| `--revision` |         | Expected revision number or 'current' to read it at write time |

## `beatwright cue merge`

Merge two display cues.

```text
usage: beatwright cue merge [-h] [--json] [-q] [-v] [--no-progress]
                            [--text TEXT] --revision REVISION
                            directory first_id second_id
```

| Option       | Default | Description                                                    |
| ------------ | ------- | -------------------------------------------------------------- |
| `--text`     |         | Text for the merged cue                                        |
| `--revision` |         | Expected revision number or 'current' to read it at write time |

## `beatwright cue move`

Shift display cues in time.

```text
usage: beatwright cue move [-h] [--json] [-q] [-v] [--no-progress]
                           --revision REVISION
                           directory delta_ms word_ids [word_ids ...]
```

| Option       | Default | Description                                                    |
| ------------ | ------- | -------------------------------------------------------------- |
| `--revision` |         | Expected revision number or 'current' to read it at write time |

## `beatwright cue remove`

Remove a display cue.

```text
usage: beatwright cue remove [-h] [--json] [-q] [-v] [--no-progress]
                             --revision REVISION
                             directory word_id
```

| Option       | Default | Description                                                    |
| ------------ | ------- | -------------------------------------------------------------- |
| `--revision` |         | Expected revision number or 'current' to read it at write time |

## `beatwright cue split`

Split a display cue.

```text
usage: beatwright cue split [-h] [--json] [-q] [-v] [--no-progress]
                            --revision REVISION
                            directory word_id split_ms first_text second_text
```

| Option       | Default | Description                                                    |
| ------------ | ------- | -------------------------------------------------------------- |
| `--revision` |         | Expected revision number or 'current' to read it at write time |

## `beatwright demo`

Create an eight-second demo with audio.

```text
usage: beatwright demo [-h] [--json] [-q] [-v] [--no-progress] [directory]
```

## `beatwright doctor`

Check local tools and optional project media.

```text
usage: beatwright doctor [-h] [--json] [-q] [-v] [--no-progress] [directory]
```

## `beatwright estimate`

Measure storyboard size or estimate video size.

```text
usage: beatwright estimate [-h] [--json] [-q] [-v] [--no-progress]
                           --target {osu,video} [--name NAME]
                           [--budget-bytes BUDGET_BYTES] [--direct-only]
                           [--allow-stale-timeline]
                           directory
```

| Option                   | Default | Description                                                                |
| ------------------------ | ------- | -------------------------------------------------------------------------- |
| `--target`               |         | Output format                                                              |
| `--name`                 |         | Storyboard name without .osb                                               |
| `--budget-bytes`         |         | Compare the size with this budget in bytes                                 |
| `--direct-only`          | false   | Reject groups and layers that need static raster images                    |
| `--allow-stale-timeline` | false   | Estimate the size of the previous timeline even if the project has changed |

## `beatwright guide`

Read an offline guide.

```text
usage: beatwright guide [-h] [--json] [-q] [-v] [--no-progress] [--list |
                        --section SECTION]
                        [topic]
```

| Option      | Default | Description                              |
| ----------- | ------- | ---------------------------------------- |
| `--list`    | false   | List sections of this topic              |
| `--section` |         | Show one section using a key from --list |

## `beatwright import`

Manage project artwork and fonts.

```text
usage: beatwright import [-h] [--json] [-q] [-v] [--no-progress]
                         {art,font,list,remove} ...
```

## `beatwright import art`

Import a PNG or JPEG into the project.

```text
usage: beatwright import art [-h] [--json] [-q] [-v] [--no-progress]
                             [--also ID PATH] [--replace] --revision REVISION
                             directory asset_id source_path
```

| Option       | Default | Description                                                         |
| ------------ | ------- | ------------------------------------------------------------------- |
| `--also`     |         | Add another image to the same undoable edit. Repeat for more images |
| `--replace`  | false   | Replace the image registered under this ID                          |
| `--revision` |         | Expected revision number or 'current' to read it at write time      |

## `beatwright import font`

Import a TTF or OTF font into the project.

```text
usage: beatwright import font [-h] [--json] [-q] [-v] [--no-progress]
                              [--replace] --revision REVISION
                              directory font_id source_path
```

| Option       | Default | Description                                                    |
| ------------ | ------- | -------------------------------------------------------------- |
| `--replace`  | false   | Replace the font registered under this ID                      |
| `--revision` |         | Expected revision number or 'current' to read it at write time |

## `beatwright import list`

List registered artwork and fonts.

```text
usage: beatwright import list [-h] [--json] [-q] [-v] [--no-progress]
                              directory
```

## `beatwright import remove`

Remove an image or font by ID.

```text
usage: beatwright import remove [-h] [--json] [-q] [-v] [--no-progress]
                                --revision REVISION
                                directory {art,font} asset_id
```

| Option       | Default | Description                                                    |
| ------------ | ------- | -------------------------------------------------------------- |
| `--revision` |         | Expected revision number or 'current' to read it at write time |

## `beatwright init`

Create a project, optionally from audio or an osu! beatmap.

Pulse on each mapped attack. Times are in song milliseconds. beatwright init
pulses --from-osu "../song/Hard.osu" --template map-rhythm --start-ms 60000
--end-ms 68000 beatwright build video pulses --output pulses/build/cut
--start-ms 60000 --end-ms 68000 Run beatwright guide map-rhythm for editing and
verification steps.

```text
usage: beatwright init [-h] [--json] [-q] [-v] [--no-progress] [--name NAME]
                       [--audio AUDIO] [--bpm BPM] [--signature SIGNATURE]
                       [--from-osu SOURCE_OSU]
                       [--template {scene,beat-timing,map-rhythm}]
                       [--ruleset {osu,taiko,catch,mania}]
                       [--difficulty DIFFICULTY] [--start-ms START_MS]
                       [--end-ms END_MS]
                       directory
```

| Option         | Default | Description                                                                    |
| -------------- | ------- | ------------------------------------------------------------------------------ |
| `--name`       |         | Project name (defaults to the directory name)                                  |
| `--audio`      |         | Recording used by the project                                                  |
| `--bpm`        |         | Tempo in beats per minute (default 120)                                        |
| `--signature`  |         | Time signature as numerator/denominator (default 4/4)                          |
| `--from-osu`   |         | Import timing and media from a .osu difficulty or .osz archive                 |
| `--template`   | `scene` | Use beat-timing for the tempo or map-rhythm for note onsets in a v14 map       |
| `--ruleset`    |         | Reject a map written for a different ruleset. Beatwright does not convert maps |
| `--difficulty` |         | Path to the .osu file in the archive (default first path in sorted order)      |
| `--start-ms`   |         | Start at this song time in milliseconds                                        |
| `--end-ms`     |         | Stop before this song time in milliseconds                                     |

## `beatwright inspect`

Show project settings, revision and stale builds.

```text
usage: beatwright inspect [-h] [--json] [-q] [-v] [--no-progress] directory
```

## `beatwright jobs`

Inspect video export jobs.

```text
usage: beatwright jobs [-h] [--json] [-q] [-v] [--no-progress]
                       {list,show,cancel} ...
```

## `beatwright jobs cancel`

Cancel a saved video export job.

```text
usage: beatwright jobs cancel [-h] [--json] [-q] [-v] [--no-progress]
                              directory job_id
```

## `beatwright jobs list`

List saved video export jobs.

```text
usage: beatwright jobs list [-h] [--json] [-q] [-v] [--no-progress] directory
```

## `beatwright jobs show`

Inspect a saved video export job.

```text
usage: beatwright jobs show [-h] [--json] [-q] [-v] [--no-progress]
                            directory job_id
```

## `beatwright library`

Find song folders, mapsets and difficulties.

```text
usage: beatwright library [-h] [--json] [-q] [-v] [--no-progress]
                          {difficulties,folders,mapsets} ...
```

## `beatwright library difficulties`

List difficulty paths in the order used for selection.

```text
usage: beatwright library difficulties [-h] [--json] [-q] [-v] [--no-progress]
                                       source_osu
```

## `beatwright library folders`

List detected osu! song folders.

```text
usage: beatwright library folders [-h] [--json] [-q] [-v] [--no-progress]
```

## `beatwright library mapsets`

Search an imported song library by page.

```text
usage: beatwright library mapsets [-h] [--json] [-q] [-v] [--no-progress]
                                  [--query QUERY] [--limit LIMIT]
                                  [--offset OFFSET]
                                  folder
```

| Option     | Default | Description               |
| ---------- | ------- | ------------------------- |
| `--query`  |         | Filter the mapset list    |
| `--limit`  | `50`    | Maximum mapsets to return |
| `--offset` | `0`     | Number of mapsets to skip |

## `beatwright lyric`

Import lyrics and review changes.

```text
usage: beatwright lyric [-h] [--json] [-q] [-v] [--no-progress]
                        {setup,status,align,import,timing,reimport,resolve} ...
```

## `beatwright lyric align`

Time a lyric sheet against the recording and project grid.

```text
usage: beatwright lyric align [-h] [--json] [-q] [-v] [--no-progress]
                              --language {en,ja,pt-BR} --revision REVISION
                              [--grid {1,2,3,4,6,8,12,16}] [--install]
                              [--output OUTPUT] [--recover]
                              directory source
```

| Option       | Default | Description                                                     |
| ------------ | ------- | --------------------------------------------------------------- |
| `--language` |         | Sung language                                                   |
| `--revision` |         | Expected revision number or 'current' to read it at write time  |
| `--grid`     |         | Subdivisions per beat (defaults to project grid)                |
| `--install`  | false   | Allow first-use downloads of runtime and model files            |
| `--output`   |         | Save a new timing JSON file and leave the project unchanged     |
| `--recover`  | false   | Try restoring omitted repeated phrases in English or Portuguese |

## `beatwright lyric import`

Import one lyric phrase per line.

```text
usage: beatwright lyric import [-h] [--json] [-q] [-v] [--no-progress]
                               [--anchor-ms ANCHOR_MS] --revision REVISION
                               directory track_id source
```

| Option        | Default | Description                                                    |
| ------------- | ------- | -------------------------------------------------------------- |
| `--anchor-ms` | `0`     | Start the lyrics at this song time in milliseconds             |
| `--revision`  |         | Expected revision number or 'current' to read it at write time |

## `beatwright lyric reimport`

Compare a revised lyric file with the imported phrases.

```text
usage: beatwright lyric reimport [-h] [--json] [-q] [-v] [--no-progress]
                                 --source-name SOURCE_NAME --revision REVISION
                                 directory track_id source
```

| Option          | Default | Description                                                    |
| --------------- | ------- | -------------------------------------------------------------- |
| `--source-name` |         | Name of the lyric source to update                             |
| `--revision`    |         | Expected revision number or 'current' to read it at write time |

## `beatwright lyric resolve`

Keep current cues or apply one changed lyric line.

```text
usage: beatwright lyric resolve [-h] [--json] [-q] [-v] [--no-progress]
                                --revision REVISION
                                directory phrase_id {keep,apply}
```

| Option       | Default | Description                                                    |
| ------------ | ------- | -------------------------------------------------------------- |
| `--revision` |         | Expected revision number or 'current' to read it at write time |

## `beatwright lyric setup`

Install the optional CPU worker and lyric timing models.

```text
usage: beatwright lyric setup [-h] [--json] [-q] [-v] [--no-progress]
                              [--from-dir FROM_DIR] [--offline]
                              {en,ja,pt-BR}
```

| Option       | Default | Description                                           |
| ------------ | ------- | ----------------------------------------------------- |
| `--from-dir` |         | Read pinned model files from a local directory        |
| `--offline`  | false   | Use cached Python packages and local model files only |

## `beatwright lyric status`

Check the local lyric timing models.

```text
usage: beatwright lyric status [-h] [--json] [-q] [-v] [--no-progress]
                               [--verify]
                               {en,ja,pt-BR}
```

| Option     | Default | Description                                        |
| ---------- | ------- | -------------------------------------------------- |
| `--verify` | false   | Check model contents against their SHA-256 digests |

## `beatwright lyric timing`

Import explicit lyric cue times from UTF-8 JSON.

```text
usage: beatwright lyric timing [-h] [--json] [-q] [-v] [--no-progress]
                               --revision REVISION
                               directory track_id source
```

| Option       | Default | Description                                                    |
| ------------ | ------- | -------------------------------------------------------------- |
| `--revision` |         | Expected revision number or 'current' to read it at write time |

## `beatwright lyrics`

Edit lyric text and timing in the browser.

```text
usage: beatwright lyrics [-h] [--json] [-q] [-v] [--no-progress] [--host HOST]
                         [--port PORT]
                         directory
```

| Option   | Default     | Description                           |
| -------- | ----------- | ------------------------------------- |
| `--host` | `127.0.0.1` | Loopback address for the local server |
| `--port` | `8766`      | Loopback port (default 8766)          |

## `beatwright package`

Archive a build.

```text
usage: beatwright package [-h] [--json] [-q] [-v] [--no-progress] {osu} ...
```

## `beatwright package osu`

Archive an imported mapset with a built storyboard.

```text
usage: beatwright package osu [-h] [--json] [-q] [-v] [--no-progress]
                              [--replace-source-storyboard]
                              directory delivery output
```

| Option                        | Default | Description                             |
| ----------------------------- | ------- | --------------------------------------- |
| `--replace-source-storyboard` | false   | Omit the original .osb from the archive |

## `beatwright plan`

Check whether the project can export to osu!.

```text
usage: beatwright plan [-h] [--json] [-q] [-v] [--no-progress] --target {osu}
                       [--direct-only] [--allow-stale-timeline]
                       directory
```

| Option                   | Default | Description                                                |
| ------------------------ | ------- | ---------------------------------------------------------- |
| `--target`               |         | Output format                                              |
| `--direct-only`          | false   | Reject groups and layers that need static raster images    |
| `--allow-stale-timeline` | false   | Plan the previous timeline even if the project has changed |

## `beatwright preview`

Preview Python scenes with audio and live reload.

```text
usage: beatwright preview [-h] [--json] [-q] [-v] [--no-progress] [--trust]
                          [--host HOST] [--port PORT] [--timeline TIMELINE]
                          [--timeline-sha256 TIMELINE_SHA256]
                          directory
```

| Option              | Default     | Description                                              |
| ------------------- | ----------- | -------------------------------------------------------- |
| `--trust`           | false       | Run the project's Python with your account's permissions |
| `--host`            | `127.0.0.1` | Loopback address for the local server                    |
| `--port`            | `8765`      | Loopback port (default 8765)                             |
| `--timeline`        |             | Preview a compiled native timeline                       |
| `--timeline-sha256` |             | Expected timeline manifest SHA-256                       |

## `beatwright project`

Edit project records.

```text
usage: beatwright project [-h] [--json] [-q] [-v] [--no-progress]
                          {name,canvas,snap,profile,scenes,timeline,tempo} ...
```

## `beatwright project canvas`

Edit project name, canvas or default snap grid.

```text
usage: beatwright project name DIR NAME --revision REV
       beatwright project snap DIR DIVISOR --revision REV
       beatwright project canvas DIR WIDTH HEIGHT --revision REV
       beatwright set-settings DIR JSON --revision REV
```

| Option       | Default | Description                                                    |
| ------------ | ------- | -------------------------------------------------------------- |
| `--revision` |         | Expected revision number or 'current' to read it at write time |

## `beatwright project name`

Set the display name.

```text
usage: beatwright project name [-h] [--json] [-q] [-v] [--no-progress]
                               --revision REVISION
                               directory NAME
```

| Option       | Default | Description                                                    |
| ------------ | ------- | -------------------------------------------------------------- |
| `--revision` |         | Expected revision number or 'current' to read it at write time |

## `beatwright project profile`

Save export settings for one target.

```text
usage: beatwright project profile [-h] [--json] [-q] [-v] [--no-progress]
                                  --revision REVISION
                                  directory {osu,video} profile
```

| Option       | Default | Description                                                    |
| ------------ | ------- | -------------------------------------------------------------- |
| `--revision` |         | Expected revision number or 'current' to read it at write time |

## `beatwright project scenes`

Set scene modules and source directories.

```text
usage: beatwright project scenes [-h] [--json] [-q] [-v] [--no-progress]
                                 [--root ROOTS] [--python-dependency PATH |
                                 --clear-python-dependencies]
                                 [--input-bytes INPUT_BYTES]
                                 [--build-seconds BUILD_SECONDS]
                                 --revision REVISION
                                 directory entries [entries ...]
```

| Option                        | Default | Description                                                                                   |
| ----------------------------- | ------- | --------------------------------------------------------------------------------------------- |
| `--root`                      |         | Directory to capture with the scenes. Repeat for each root                                    |
| `--python-dependency`         |         | Include a Python package directory or module file. Repeat to supply the full replacement list |
| `--clear-python-dependencies` |         | Clear the list of Python dependencies to capture                                              |
| `--input-bytes`               |         | Input limit in bytes (defaults to the saved limit)                                            |
| `--build-seconds`             |         | Build time limit in seconds (defaults to the saved limit)                                     |
| `--revision`                  |         | Expected revision number or 'current' to read it at write time                                |

## `beatwright project snap`

Set the default snap grid.

```text
usage: beatwright project snap [-h] [--json] [-q] [-v] [--no-progress]
                               --revision REVISION
                               directory DIVISOR
```

| Option       | Default | Description                                                    |
| ------------ | ------- | -------------------------------------------------------------- |
| `--revision` |         | Expected revision number or 'current' to read it at write time |

## `beatwright project tempo`

Replace the native tempo map from JSON.

```text
usage: beatwright project tempo [-h] [--json] [-q] [-v] [--no-progress]
                                --revision REVISION [--rationale RATIONALE]
                                directory source
```

| Option        | Default | Description                                                    |
| ------------- | ------- | -------------------------------------------------------------- |
| `--revision`  |         | Expected revision number or 'current' to read it at write time |
| `--rationale` |         | Explain the change. Required for an imported tempo map         |

## `beatwright project timeline`

Set the Python module that builds the timeline.

```text
usage: beatwright project timeline [-h] [--json] [-q] [-v] [--no-progress]
                                   --revision REVISION
                                   directory module
```

| Option       | Default | Description                                                    |
| ------------ | ------- | -------------------------------------------------------------- |
| `--revision` |         | Expected revision number or 'current' to read it at write time |

## `beatwright refresh-rhythm`

Compare a saved phrase with a revised map and review changes.

```text
usage: beatwright refresh-rhythm [-h] [--json] [-q] [-v] [--no-progress]
                                 [--difficulty DIFFICULTY] [--base BASE]
                                 [--accept ACCEPT] [--output OUTPUT]
                                 directory source_osu
```

| Option         | Default | Description                                                          |
| -------------- | ------- | -------------------------------------------------------------------- |
| `--difficulty` |         | Path to the revised .osu file in the archive (default original path) |
| `--base`       |         | Original .osu for an older v1 phrase without sources/rhythm.json     |
| `--accept`     |         | SHA-256 from a review with no conflicts. Requires --output           |
| `--output`     |         | New directory outside the project. Requires --accept                 |

## `beatwright repeat`

Link repeated lyric patterns.

```text
usage: beatwright repeat [-h] [--json] [-q] [-v] [--no-progress]
                         {link,unlink,propagate,revert} ...
```

## `beatwright repeat link`

Link a later phrase to an earlier pattern.

```text
usage: beatwright repeat link [-h] [--json] [-q] [-v] [--no-progress]
                              --revision REVISION
                              directory source_phrase_id target_phrase_id
```

| Option       | Default | Description                                                    |
| ------------ | ------- | -------------------------------------------------------------- |
| `--revision` |         | Expected revision number or 'current' to read it at write time |

## `beatwright repeat propagate`

Apply the source pattern to a repeat.

```text
usage: beatwright repeat propagate [-h] [--json] [-q] [-v] [--no-progress]
                                   --revision REVISION
                                   directory target_phrase_id
```

| Option       | Default | Description                                                    |
| ------------ | ------- | -------------------------------------------------------------- |
| `--revision` |         | Expected revision number or 'current' to read it at write time |

## `beatwright repeat revert`

Revert one word override.

```text
usage: beatwright repeat revert [-h] [--json] [-q] [-v] [--no-progress]
                                --revision REVISION
                                directory target_phrase_id word_id
```

| Option       | Default | Description                                                    |
| ------------ | ------- | -------------------------------------------------------------- |
| `--revision` |         | Expected revision number or 'current' to read it at write time |

## `beatwright repeat unlink`

Keep cues and remove a repeat link.

```text
usage: beatwright repeat unlink [-h] [--json] [-q] [-v] [--no-progress]
                                --revision REVISION
                                directory target_phrase_id
```

| Option       | Default | Description                                                    |
| ------------ | ------- | -------------------------------------------------------------- |
| `--revision` |         | Expected revision number or 'current' to read it at write time |

## `beatwright rhythm`

Read attacks from a v14 beatmap without creating a project.

```text
usage: beatwright rhythm [-h] [--json] [-q] [-v] [--no-progress]
                         [--ruleset {osu,taiko,catch,mania}]
                         [--difficulty DIFFICULTY] --start-ms START_MS
                         --end-ms END_MS
                         source_osu
```

| Option         | Default | Description                                                                    |
| -------------- | ------- | ------------------------------------------------------------------------------ |
| `--ruleset`    |         | Reject a map written for a different ruleset. Beatwright does not convert maps |
| `--difficulty` |         | Path to the .osu file in the archive (default first path in sorted order)      |
| `--start-ms`   |         | Start at this song time in milliseconds                                        |
| `--end-ms`     |         | Stop before this song time in milliseconds                                     |

## `beatwright scene`

List or inspect compiled scenes.

```text
usage: beatwright scene [-h] [--json] [-q] [-v] [--no-progress]
                        {list,inspect} ...
```

## `beatwright scene inspect`

Sample one compiled scene.

```text
usage: beatwright scene inspect [-h] [--json] [-q] [-v] [--no-progress]
                                [--time-ms TIME_MS] [--element-id ELEMENT_ID]
                                directory scene_id
```

| Option         | Default | Description                              |
| -------------- | ------- | ---------------------------------------- |
| `--time-ms`    |         | Sample at this song time in milliseconds |
| `--element-id` |         | Inspect this element                     |

## `beatwright scene list`

List compiled scenes.

```text
usage: beatwright scene list [-h] [--json] [-q] [-v] [--no-progress] directory
```

## `beatwright timeline`

Compile and inspect the native timeline.

```text
usage: beatwright timeline [-h] [--json] [-q] [-v] [--no-progress]
                           {compile,verify,frame} ...
```

## `beatwright timeline compile`

Compile the project timeline into pages.

```text
usage: beatwright timeline compile [-h] [--json] [-q] [-v] [--no-progress]
                                   --revision REVISION
                                   directory
```

| Option       | Default | Description                                                    |
| ------------ | ------- | -------------------------------------------------------------- |
| `--revision` |         | Expected revision number or 'current' to read it at write time |

## `beatwright timeline frame`

Read compiled frame metadata. For a storyboard PNG use beatwright check render.

```text
usage: beatwright timeline frame [-h] [--json] [-q] [-v] [--no-progress]
                                 [--index INDEX] [--fps FPS]
                                 directory time_ms
```

| Option    | Default | Description                            |
| --------- | ------- | -------------------------------------- |
| `--index` |         | Use frame N at the rate given by --fps |
| `--fps`   |         | Frames per second for --index          |

## `beatwright timeline verify`

Verify every compiled timeline page and its artwork.

```text
usage: beatwright timeline verify [-h] [--json] [-q] [-v] [--no-progress]
                                  --timeline-sha256 TIMELINE_SHA256
                                  directory timeline
```

| Option              | Default | Description                                 |
| ------------------- | ------- | ------------------------------------------- |
| `--timeline-sha256` |         | Use timeline_sha256 from the compile result |

## `beatwright track`

Edit lyric tracks.

```text
usage: beatwright track [-h] [--json] [-q] [-v] [--no-progress]
                        {add,patch,move,remove,relink-audio,relink-background} ...
```

## `beatwright track add`

Add a lyric track.

```text
usage: beatwright track add [-h] [--json] [-q] [-v] [--no-progress]
                            [--color COLOR] [--role ROLE]
                            [--language LANGUAGE] [--hidden]
                            --revision REVISION
                            directory name
```

| Option       | Default   | Description                                                    |
| ------------ | --------- | -------------------------------------------------------------- |
| `--color`    | `#77bfff` | Track color in hexadecimal RGB                                 |
| `--role`     | `lead`    | Role of the lyric track                                        |
| `--language` |           | Language of this track                                         |
| `--hidden`   | false     | Start with this track hidden                                   |
| `--revision` |           | Expected revision number or 'current' to read it at write time |

## `beatwright track move`

Move a lyric track up or down.

```text
usage: beatwright track move [-h] [--json] [-q] [-v] [--no-progress]
                             --revision REVISION
                             directory track_id {up,down}
```

| Option       | Default | Description                                                    |
| ------------ | ------- | -------------------------------------------------------------- |
| `--revision` |         | Expected revision number or 'current' to read it at write time |

## `beatwright track patch`

Edit lyric track metadata.

```text
usage: beatwright track patch [-h] [--json] [-q] [-v] [--no-progress]
                              --revision REVISION
                              directory track_id changes
```

| Option       | Default | Description                                                    |
| ------------ | ------- | -------------------------------------------------------------- |
| `--revision` |         | Expected revision number or 'current' to read it at write time |

## `beatwright track relink-audio`

Locate moved project audio.

```text
usage: beatwright track relink-audio [-h] [--json] [-q] [-v] [--no-progress]
                                     --revision REVISION
                                     directory audio
```

| Option       | Default | Description                                                    |
| ------------ | ------- | -------------------------------------------------------------- |
| `--revision` |         | Expected revision number or 'current' to read it at write time |

## `beatwright track relink-background`

Locate a moved project background.

```text
usage: beatwright track relink-background [-h] [--json] [-q] [-v]
                                          [--no-progress] --revision REVISION
                                          directory background
```

| Option       | Default | Description                                                    |
| ------------ | ------- | -------------------------------------------------------------- |
| `--revision` |         | Expected revision number or 'current' to read it at write time |

## `beatwright track remove`

Remove a lyric track.

```text
usage: beatwright track remove [-h] [--json] [-q] [-v] [--no-progress]
                               [--with-phrases] --revision REVISION
                               directory track_id
```

| Option           | Default | Description                                                    |
| ---------------- | ------- | -------------------------------------------------------------- |
| `--with-phrases` | false   | Remove the track and its phrases                               |
| `--revision`     |         | Expected revision number or 'current' to read it at write time |

## `beatwright validate`

List timing and reference issues.

```text
usage: beatwright validate [-h] [--json] [-q] [-v] [--no-progress] directory
```
