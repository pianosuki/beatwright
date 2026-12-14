# Timed lyrics

Show two Japanese cues, with a 50 ms gap between them. The example includes
[Noto Sans CJK JP](font/README.md) and its [license](font/LICENSE). Run these
commands from the repository root with Beatwright and the `engine` and `editor`
extras installed. Choose a new project directory.

```sh
beatwright init "Timed lyrics"
beatwright track add "Timed lyrics" "歌詞" --language ja --revision 0 --json
```

Copy `data.track.id` from the JSON response and use it in place of `TRACK_ID`
below. The revision values assume these are the only changes to the project.
Allow 20 seconds for the first build to load the 16 MB Japanese font.

```sh
beatwright lyric timing "Timed lyrics" TRACK_ID examples/timed-lyrics/timing.json --revision 1
beatwright import font "Timed lyrics" jp examples/timed-lyrics/font/NotoSansCJKjp-Regular.otf --revision 2
cp examples/timed-lyrics/main.py "Timed lyrics/scenes/main.py"
beatwright project scenes "Timed lyrics" scenes.main --build-seconds 20 --revision 3
beatwright preview "Timed lyrics" --trust
```

Open the printed URL and seek to `0:00.700` to see `まで`. The Python scene uses
cue IDs to read the current wording and timing. If a revision conflicts, run
`beatwright inspect` with the project path and check the current state before
retrying.

## Move the second cue

Stop the preview with Ctrl+C. Run `beatwright inspect "Timed lyrics" --json` and
copy the `id` of `まで` from `data.lyrics.phrases[0].words[1]`. Replace `CUE_ID`
below. This moves both ends of the cue by 200 ms.

```sh
beatwright cue move "Timed lyrics" 200 CUE_ID --revision 4
beatwright preview "Timed lyrics" --trust
```

At 700 ms the screen should be empty. The first cue ends at 570 ms and the
second runs from 820 to 1400 ms. The gap grows from 50 to 250 ms.

## Timing file

`beatwright lyric timing` reads explicit cue times from `timing.json`. The file
has one schema version and one list of phrases. Each phrase lists its cues in
order.

```json
{
  "schema_version": 1,
  "phrases": [
    [
      {"text": "夜明け", "onset_ms": 100, "release_ms": 570},
      {"text": "まで", "onset_ms": 620, "release_ms": 1200}
    ]
  ]
}
```

`text` holds one cue's wording. `onset_ms` and `release_ms` are integer
milliseconds on the project clock. Keep the file at or below 1 MiB and use
unique keys in each object. This plain file keeps the supplied cue times
regardless of the project's snap grid.
