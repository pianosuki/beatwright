import { addButton, element, saveStatus } from "./lyrics-dom.js";
import type { Detail, State, WordEntry } from "./lyrics-types.js";

type Mode = "line" | "cue" | "delete";
interface Editor {
  state(): State;
  anchor(): WordEntry | null;
  time(): number;
  grid(): number;
  prepare(): Promise<void>;
  snap(time: number, mode: "nearest" | "forward"): Promise<number>;
  write(
    path: string,
    method: "POST",
    body: Record<string, unknown>,
    options: { expectedRevision: number; onSuccess: (detail: Detail) => void },
  ): Promise<boolean>;
  select(id: string): void;
}

export function bindInsert(editor: Editor) {
  const addLine = element("line-add", HTMLButtonElement);
  const deleteLine = element("line-delete", HTMLButtonElement);
  const dialog = element("edit-lyrics", HTMLDialogElement);
  const form = element("lyric-form", HTMLFormElement);
  const title = element("edit-lyrics-title", HTMLElement);
  const input = element("lyric-text", HTMLInputElement);
  const position = element("cue-position", HTMLSelectElement);
  const start = element("line-start", HTMLInputElement);
  const track = element("line-track", HTMLSelectElement);
  const split = element("line-split", HTMLSelectElement);
  const playhead = element("start-playhead", HTMLButtonElement);
  const after = element("start-after", HTMLButtonElement);
  const note = element("lyric-note", HTMLElement);
  const error = element("lyric-error", HTMLElement);
  const cancel = element("lyric-cancel", HTMLButtonElement);
  const apply = element("lyric-apply", HTMLButtonElement);
  let mode: Mode;
  let anchor: WordEntry | null;
  let revision: number;
  let busy = false;
  let afterTime = 0;
  let atTime = 0;

  function describe() {
    error.textContent = "";
    const grid = "1/" + editor.grid();
    if (mode === "line")
      note.textContent = `One ${grid} grid interval per cue. The start snaps to the grid.`;
    else if (mode === "cue" && anchor) {
      const taking = ["start", "end"].includes(position.value);
      note.textContent = taking
        ? `This shortens “${anchor.word.text}” by one ${grid} grid interval.`
        : `Uses one free ${grid} grid interval beside “${anchor.word.text}”.`;
    } else if (anchor) {
      const phrase = anchor.phrase;
      const text = phrase.words
        .map((w) => w.text)
        .join(phrase.split_mode === "character" ? "" : " ");
      note.textContent = `Remove “${text}” from ${anchor.track.name}? Undo restores the whole line.`;
    }
  }

  function updateTrack() {
    after.hidden = anchor?.track.id !== track.value;
    if (after.hidden) start.value = String(atTime);
    describe();
  }

  async function open(next: Mode) {
    if (dialog.open || busy) return;
    busy = true;
    try {
      await editor.prepare();
      anchor = editor.anchor();
      if (next !== "line" && !anchor) return;
      mode = next;
      const { project, lyrics } = editor.state();
      revision = project.revision;
      form.reset();
      title.textContent = apply.textContent =
        mode === "cue"
          ? "Add cue"
          : mode === "line"
            ? "Add line"
            : "Delete line";
      apply.classList.toggle("danger", mode === "delete");
      element("new-line-fields", HTMLElement).hidden = mode !== "line";
      element("new-cue-fields", HTMLElement).hidden = mode !== "cue";
      element("lyric-text-label", HTMLElement).hidden = input.disabled =
        mode === "delete";
      element("lyric-label", HTMLElement).textContent =
        mode === "line" ? "Lyrics" : "Cue text";
      start.disabled = mode !== "line";
      start.required = mode === "line";
      if (mode === "line") {
        const tracks = project.tracks.filter((t) => t.visible);
        track.replaceChildren(
          ...tracks.map((t) => new Option(t.name, t.id)),
          new Option("New track", "new"),
        );
        track.value =
          anchor?.track.id ??
          tracks.find((t) => !lyrics.phrases.some((p) => p.track_id === t.id))
            ?.id ??
          tracks[0]?.id ??
          "new";
        atTime = editor.time();
        const times = anchor?.phrase.words;
        const last =
          times?.reduce((end, w) => Math.max(end, w.release_ms), 0) ?? 0;
        afterTime = last;
        if (last && (await editor.snap(last, "nearest")) !== last)
          afterTime = await editor.snap(last, "forward");
        start.value = String(
          times && atTime >= times[0].onset_ms && atTime < last
            ? afterTime
            : atTime,
        );
        split.value = anchor?.phrase.split_mode ?? "whitespace";
        updateTrack();
      }
      describe();
      dialog.showModal();
      if (mode === "delete") cancel.focus();
      else input.focus();
    } catch (e) {
      saveStatus.textContent =
        e instanceof Error ? e.message : "Could not start the edit";
      saveStatus.classList.add("error");
    } finally {
      busy = false;
    }
  }
  playhead.addEventListener("click", () => {
    start.value = String(atTime);
    describe();
  });
  after.addEventListener("click", () => {
    start.value = String(afterTime);
    describe();
  });
  track.addEventListener("change", updateTrack);
  position.addEventListener("change", describe);
  form.addEventListener("input", () => {
    error.textContent = "";
  });
  addButton.addEventListener("click", () => void open("cue"));
  addLine.addEventListener("click", () => void open("line"));
  deleteLine.addEventListener("click", () => void open("delete"));
  cancel.addEventListener("click", () => dialog.close());
  dialog.addEventListener("cancel", (e) => {
    if (busy) e.preventDefault();
  });
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (busy) return;
    const text = input.value.trim();
    if (mode !== "delete" && !text) {
      input.focus();
      error.textContent = "Enter lyrics first.";
      return;
    }
    const divisor = editor.grid();
    const path =
      mode === "line"
        ? "/api/lines"
        : mode === "cue"
          ? "/api/words/insert"
          : "/api/words/remove";
    const body =
      mode === "line"
        ? {
            track_id: track.value === "new" ? null : track.value,
            text,
            start_ms: start.valueAsNumber,
            split_mode: split.value,
            divisor,
          }
        : mode === "cue"
          ? {
              word_id: anchor?.word.id,
              position: position.value,
              text,
              divisor,
            }
          : { word_ids: anchor?.phrase.words.map((word) => word.id) };
    busy = form.inert = true;
    const ok = await editor.write(path, "POST", body, {
      expectedRevision: revision,
      onSuccess: (detail) => {
        if (typeof detail.word_id === "string") editor.select(detail.word_id);
      },
    });
    busy = form.inert = false;
    if (ok) dialog.close();
    else error.textContent = saveStatus.textContent;
  });
  return {
    update(oneLine: boolean, locked: boolean) {
      addLine.disabled = false;
      deleteLine.hidden = !oneLine;
      deleteLine.disabled = locked;
      deleteLine.title = locked
        ? "Unlink the repeat to delete this line"
        : "Remove the selected line and all of its cues";
    },
  };
}
