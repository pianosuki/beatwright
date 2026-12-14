# Timing lyrics

Use the lyric editor to write lines and adjust cue timing against the waveform.
The editor saves changes to `project.json` and `lyrics.json` without running
project code.

```sh
beatwright lyrics PROJECT
```

Open the printed address. The editor and the scene preview are separate
processes. Run `beatwright preview PROJECT --trust` in another window when the
you want to see the animation. Pause expensive preview builds while timing
lyrics.

## The recording

The editor only plays audio inside the project directory. If you used
`beatwright init Song --audio song.wav` with an external recording, copy it into
the project and update the link. Choose an unused filename.

```sh
cp -n song.wav Song/song.wav
beatwright track relink-audio Song Song/song.wav --revision current
beatwright lyrics Song
```

The original recording stays in place. Choose the same recording for automatic
timing.

## The page

The stage shows one row per visible track with the words around the playhead.
Use it to time cues. Use the scene preview to see the scene.

The timeline opens with four seconds visible. Wheel and arrow keys scrub between
grid points. Alt+wheel zooms and Ctrl+wheel changes the subdivision, which runs
from 1/1 to 1/16 including the triplets 1/3, 1/6 and 1/12. The playhead stays
centred and the cue lanes scroll under it.

Each visible track with lyrics has its own timeline lane. Drag the left edge of
a cue to change its start or the right edge to change its end. Drag the middle
to move both together. The editor snaps the edit to the grid when you release.

The lower row shows **Tracks**, **Lyrics** and **Cue properties**. Click a word
in the lyrics to select it and seek to its start. Edit its text and timing on
the right. Click a timestamp to select the first cue in a line, or Shift-click
the timestamp to select the whole line.

In the lyrics or timeline, Ctrl-click (Cmd-click on macOS) to add or remove
individual cues. Shift-click to select a range on one track. You can also drag
from empty space on the timeline to select cues. Drag the middle of any selected
cue to move the group, or enter an offset in milliseconds in **Cue properties**.

Lead values accept milliseconds or written beats. Beat values accept decimals or
fractions such as `1/2` and follow the tempo map. Playback speed runs from 0.25x
to 2x. The loop control repeats the selected line with a short pre-roll and
post-roll and is disabled without a selection.

Save status, undo and redo counts, validation issues and a preview-build banner
sit in the header. The editor saves once per gesture and updates optimistically.

## Manage tracks

Click the **Tracks** heading to collapse or expand the left panel. The browser
remembers your choice when you reload the page.

- **+** adds a track. Click an empty track to import lyrics into it.
- Click a populated track to select the cue nearest the playhead without
  seeking.
- The eye shows or hides a track. Hidden and empty tracks stay in the panel and
  take up no space on the stage or timeline.
- Drag the dotted handle to reorder tracks. You can also choose **Move up** or
  **Move down** from the **•••** menu.
- Choose **••• → Edit track** to change the name, role or language. The same
  menu lets you delete a track after confirmation. **Undo** restores the track
  and its lyrics.

## Edit lines and cues

Choose **Add line** above the lyrics. You can start with an empty project. Pick
a track, enter one line and choose **Words separated by spaces** or
**Characters**. Use **Playhead** or **After selected line** to set the start.
Beatwright snaps it to the active grid and assigns one interval per cue. At 120
BPM on grid 1/2, each cue lasts 250 ms.

Click a word to open **Cue properties**. Choose **Add cue** to insert a cue
before or after it. If there is no gap, you can take the first or last grid
interval from the selected cue. This shortens that cue. Choose a finer grid if
it lasts only one interval. Other cues keep their timing.

To merge cues, select two or more consecutive words on one line. Check **Merged
text** and edit the spacing if needed. Choose **Merge** or press `M`. The merged
cue starts with the first word and ends with the last, even if you selected them
in reverse order.

**Delete cue** removes the selected word. Removing the last word also removes
its line. To remove a whole line, select a word in it and choose **Delete line**
above the lyrics. Check the text before confirming. Each edit takes one **Undo**
to reverse. Unlink repeated lines before changing their cue count.

## Import

### Paste lyrics

Choose **Import → Paste lyrics**, select an existing track or **New track** and
set the starting time. You can import directly into a blank project. Paste one
phrase per line. **Words** splits on whitespace. **Characters** splits each
non-space grapheme, which works for Japanese lines without spaces. Check the
line and cue counts before importing. Beatwright remembers the split mode on
reimport.

Pasted cues start on the project grid. Adjacent character cues can touch, so the
issues panel may show `core_overlap` warnings. You can still save.

### Import timed lyrics

Choose **Import → Timing file (JSON)** and pick a
[Beatwright timing file](../../examples/timed-lyrics/README.md#timing-file).
Select a track or choose **New track**. A plain timing file keeps the supplied
timestamps. Undo removes the import and any track it created in one step.

### Automatic timing

**Automatic timing requires a quantized song.** Set the project tempo and beat
offset before importing. Include any tempo changes. Play the track and check
that the beat ticks line up near both the start and the end. The editor cannot
follow free tempo or detect a missing tempo change.

Start with **Grid 1/2**. In 4/4 this gives you quarter notes and eighth notes
(white and red ticks). Choose **1/3** or **1/6** for triplets, or **1/4** for
sixteenth notes. Both ends of each automatic cue snap to the grid. A short gap
before the next word can close so the words meet. If the words won't fit, choose
a finer grid or widen the passage.

Install the optional [alignment extra](install.md) on Linux x86-64. Keep the
recording inside the project for browser editing. For example, for a song at 120
BPM with the first beat at zero:

```sh
uv pip install "beatwright[editor,alignment]"
beatwright init Song --bpm 120
cp song.flac Song/
beatwright track relink-audio Song Song/song.flac --revision current
beatwright lyrics Song
```

1. Choose **Import → Auto-time**. Check the tempo and grid. Choose English,
   Japanese or Brazilian Portuguese.
1. Paste the words or open a UTF-8 text file. Write one sung phrase per line in
   performance order, including repeats. Use spaces between words. Japanese text
   can run together. Blank lines and section headings like `[Chorus]` are
   skipped. The limits are 5,000 characters and eight minutes of audio.
1. Check the [model downloads](../reference/lyrics-editor.md#local-models).
   Approve setup if prompted, then choose **Start auto-timing**. The first pass
   can take several minutes. You can cancel it and keep editing.
1. Check the word and flag counts. Under **Track**, pick an empty track or **New
   track**. You can change your choice without running the analysis again.
   Choose **Add to track** or **Add to new track** to save. **Undo** reverses
   the import in one step. **Discard draft** leaves the project unchanged.

For example, this sheet creates two phrases:

```text
[Verse]
The last train leaves at nine
I still have time
```

For a command-line draft, use the same recording and a text file. Substitute
`ja` or `pt-BR` for `en` as needed.

```sh
beatwright lyric status en
beatwright lyric setup en
beatwright lyric align Song words.txt --language en --revision current --output draft.json
```

Import the draft with **Import → Timing file (JSON)** on an empty track. It only
works with the matching recording. Omit `--output` to add a new track directly.
Once setup finishes, timing and corrections work offline.

In Python, use the
[alignment API](../reference/build-api.md#beatwrightalignment) after setup. This
example leaves the project unchanged until you call `draft.apply()`.

```python
from pathlib import Path
from beatwright.alignment import Task, align
from beatwright.project import load_project

folder = Path("Song")
project, _ = load_project(folder)
text = Path("words.txt").read_text(encoding="utf-8")
draft = align(folder, project["revision"], text, "en", task=Task(progress=print))
print(draft.summary())
```

### Review the results

Select **Next flag** or press **F** to jump half a second before a flagged word
on a visible track. The inspector explains why the word was flagged. Press
**Space** to listen and **L** to loop the line. Edit the text or timing, or
check **Reviewed** if it sounds right. Undo restores the flag. Listen to the
unflagged words too.

### Correct a word on the beat grid

Choose the subdivision under **Grid**. Select a word and press **P** to hear it
with half a second on either side. Use **Ctrl+Left** or **Ctrl+Right** to move
it to the previous or next grid point.

For a larger move, play the passage and press **T** or click **Snap to
playhead** when you hear the word. Its start snaps to the nearest grid point and
the end moves with it. For automatic cues, the end also snaps to the selected
grid. Press **\[** or **\]** to snap just the start or end to the grid at the
playhead.

Press **R** to accept a flagged word and jump to the next one. **F** skips the
word and leaves it flagged.

### Retime a passage

With the alignment extra installed, select an automatically timed cue and choose
**Retime lines** above the lyrics. To fill in the first and last lines, select a
range within one section before opening the dialog. Check the audio bounds and
correct the text. Use a space between cues, including Japanese words. Each line
makes one phrase. A preview can cover up to one minute on a single track.

Choose **Preview timing** and **Listen**. Click any word to replay it. When the
words match, the preview labels starts that moved by at least 200 ms. A minus
sign means earlier and a plus sign means later. Switch on **Show saved timing**
to compare the same recording with the original cues. Switch back and choose
**Apply timing** to save. Undo restores the whole passage. Cancel leaves the
project untouched.

Reviewed words (✓) stay at their saved times. Beatwright times the remaining
words between them. To change wording, select lines without reviewed words.
**Use full gap** extends the audio range to the neighboring cues when there’s
room for missing lyrics. You can always make manual corrections without
installing models.

## After an edit

A registered compiled timeline bakes cue wording into glyph rasters, so a
wording or timing edit makes it stale until `beatwright timeline compile` runs
again. The editor shows a stale badge and the recompile command. The next
compile reuses verified pages and rebuilds only the pages that contain the
changed cue. See [Lyric editor architecture](../architecture/lyrics-editor.md).

## When something fails

- **Missing audio.** [Copy and relink the recording](#the-recording). A waveform
  decode failure hides the waveform. You can still edit and play the recording
  if the browser supports it.
- **Concurrent edits.** Copy the unsaved values shown in the banner before
  choosing **Discard and reload**. Check what changed and reapply any edits you
  want to keep.
- **Import limit.** Split text files larger than 1 MiB before importing.
- **Linked repeats.** Unlink the repeat before adding or removing cues.
- **Reimport decisions.** Run `beatwright lyric resolve --help` to see how to
  keep or replace a reviewed line.

The routes, the state shape and the full keyboard map are in the
[lyric editor reference](../reference/lyrics-editor.md).
