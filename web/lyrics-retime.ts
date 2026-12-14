/** Listen to a passage and compare a new timing draft before saving it. */
import { formatTime } from "./grid.js";
import { element, retimeLines } from "./lyrics-dom.js";
import type { Phrase, Word } from "./lyrics-types.js";

type Cue = Pick<Word, "text" | "onset_ms" | "release_ms">;
type Draft = { draft: string; phrases: Cue[][] };
const dialog = element("retime-dialog", HTMLDialogElement);
const first = element("retime-first", HTMLSelectElement);
const last = element("retime-last", HTMLSelectElement);
const start = element("retime-start", HTMLInputElement);
const end = element("retime-end", HTMLInputElement);
const text = element("retime-text", HTMLTextAreaElement);
const hint = element("retime-hint", HTMLElement);
const fit = element("retime-fit", HTMLButtonElement);
const compare = element("retime-compare", HTMLElement);
const original = element("retime-original", HTMLInputElement);
const status = element("retime-status", HTMLElement);
const cues = element("retime-cues", HTMLElement);
const player = element("retime-audio", HTMLAudioElement);
const listen = element("retime-listen", HTMLButtonElement);
const preview = element("retime-try", HTMLButtonElement);
const apply = element("retime-apply", HTMLButtonElement);
const cancel = element("retime-close", HTMLButtonElement);
const reset = element("retime-reset", HTMLButtonElement);

function millis(input: HTMLInputElement): number {
  const hit = /^(?:(\d+):)?(\d{1,2})(?:\.(\d{1,3}))?$/.exec(input.value.trim());
  if (!hit || Number(hit[2]) >= 60)
    throw new Error("Use minutes and seconds, for example 1:23.500.");
  return (
    (Number(hit[1] ?? 0) * 60 + Number(hit[2])) * 1000 +
    Number((hit[3] ?? "").padEnd(3, "0"))
  );
}

export function openPassage(
  track: Phrase[],
  id: string,
  lastId: string,
  revision: number,
  divisor: number,
  audio: HTMLAudioElement,
  save: (draft: string) => Promise<void>,
): void {
  if (dialog.open) return;
  const startIndex = track.findIndex((row) => row.id === id);
  const endIndex = track.findIndex((row) => row.id === lastId);
  if (startIndex < 0 || endIndex < startIndex) return;
  let existing: Phrase[] = [];
  let draft: Draft | null = null;
  let busy = false;
  let until = 0;
  let frame = 0;
  let buttons: [Cue, HTMLButtonElement][] = [];
  let active: HTMLButtonElement | null = null;
  const events = new AbortController();
  const options = { signal: events.signal };
  const audioLength = Number.isFinite(audio.duration)
    ? Math.round(audio.duration * 1000)
    : 86_400_000;
  player.src = "/api/media/audio";
  player.volume = audio.volume;
  player.playbackRate = audio.playbackRate;
  function message(value: string, error = false): void {
    status.textContent = value;
    status.classList.toggle("error", error);
  }
  function failure(error: unknown): void {
    if (!events.signal.aborted)
      message(error instanceof Error ? error.message : String(error), true);
  }
  function highlight(): void {
    const position = player.currentTime * 1000;
    const target = player.paused
      ? null
      : (buttons.find(
          ([cue]) => position >= cue.onset_ms && position < cue.release_ms,
        )?.[1] ?? null);
    if (target === active) return;
    active?.classList.remove("sung");
    active = target;
    if (active) {
      active.classList.add("sung");
      const box = active.getBoundingClientRect(),
        viewport = cues.getBoundingClientRect();
      if (box.bottom > viewport.bottom || box.top < viewport.top)
        cues.scrollTop += box.top - viewport.top;
    }
  }
  function stop(): void {
    cancelAnimationFrame(frame);
    player.pause();
    highlight();
    listen.textContent = "▶ Listen";
  }
  function poll(): void {
    if (player.paused || player.currentTime * 1000 >= until) {
      stop();
      return;
    }
    highlight();
    frame = requestAnimationFrame(poll);
  }
  function play(from: number, to: number): void {
    stop();
    until = to;
    player.currentTime = Math.max(0, from) / 1000;
    listen.textContent = "Stop";
    void player
      .play()
      .then(() => {
        cancelAnimationFrame(frame);
        poll();
      })
      .catch((error: unknown) => {
        if (error instanceof DOMException && error.name === "AbortError")
          return;
        stop();
        failure(error);
      });
  }
  function draw(): void {
    const rows =
      !draft || original.checked
        ? existing.map((row) => row.words)
        : draft.phrases;
    buttons = [];
    cues.replaceChildren();
    active = null;
    const saved = existing.flatMap((line) => line.words);
    const proposed = rows.flat();
    // Only compare one-to-one positions. An inserted or removed word shifts the rest.
    const comparable =
      proposed.length === saved.length &&
      proposed.every((cue, i) => saved[i].text === cue.text);
    let index = 0;
    for (const line of rows) {
      const row = document.createElement("div");
      for (const cue of line) {
        const button = document.createElement("button");
        button.type = "button";
        button.textContent = cue.text;
        button.className = "ghost";
        button.title = `Play ${cue.text} at ${formatTime(cue.onset_ms)}`;
        const prior = saved[index++];
        if (comparable && prior.review_status === "reviewed") {
          button.classList.add("fixed");
          button.title += " (reviewed, timing fixed)";
          button.textContent += " ✓";
        } else if (draft && !original.checked && comparable) {
          const delta = cue.onset_ms - prior.onset_ms;
          if (delta) {
            const amount = delta < 0 ? `−${-delta} ms` : `+${delta} ms`;
            button.title += ` (${amount})`;
            if (Math.abs(delta) >= 200) {
              const marker = document.createElement("span");
              marker.className = "timing-shift";
              marker.textContent = " " + amount;
              button.append(marker);
            }
          }
        }
        button.addEventListener("click", () =>
          play(cue.onset_ms - 350, cue.release_ms + 350),
        );
        buttons.push([cue, button]);
        row.append(button);
      }
      cues.append(row);
    }
    highlight();
  }
  function previewMessage(): void {
    const shifted = cues.querySelectorAll(".timing-shift").length;
    message(
      shifted
        ? `Preview ready. ${shifted === 1 ? "One word moved" : shifted + " words moved"} by at least 200 ms. Click a word to hear it.`
        : "Preview ready. Listen before applying. Undo restores the original lines.",
    );
  }
  function originalText(): string {
    return existing
      .map((row) => row.words.map((word) => word.text).join(" "))
      .join("\n");
  }
  function controls(): void {
    for (const input of [start, end, text, reset, preview, original, fit])
      input.disabled = busy;
    const words = existing.flatMap((row) => row.words);
    const pinned = words.filter((w) => w.review_status === "reviewed").length;
    text.readOnly = pinned > 0;
    if (pinned && pinned === words.length) preview.disabled = true;
    hint.textContent =
      `Grid 1/${divisor}. ` +
      (pinned === 0
        ? "One line per phrase. Put a space between cues."
        : pinned === words.length
          ? "Every word is reviewed. Uncheck Reviewed on the words you want to retime."
          : "Reviewed words (✓) stay fixed. Select only unreviewed lines to edit the lyrics.");
    // Replacing the line range would discard the user's typed corrections.
    first.disabled = last.disabled = busy || text.value !== originalText();
    apply.disabled = busy || !draft || original.checked;
    compare.hidden = !draft;
  }
  function invalidate(): void {
    stop();
    if (draft) {
      draft = null;
      original.checked = false;
      draw();
    }
    controls();
    message(
      text.value === originalText()
        ? "Select a word to hear it. Nothing changes until you apply."
        : "Preview your edits or reset to select different lines.",
    );
  }
  function select(): void {
    const a = first.selectedIndex,
      b = last.selectedIndex;
    existing = track.slice(a, b + 1);
    const from = existing[0].words[0]?.onset_ms ?? 0;
    const to = existing.at(-1)?.words.at(-1)?.release_ms ?? from + 1000;
    const before = track[a - 1]?.words.at(-1)?.release_ms ?? 0;
    const after = track[b + 1]?.words[0]?.onset_ms ?? audioLength;
    fit.hidden =
      (before >= from - 650 && after <= to + 650) ||
      after - before > 60000 ||
      before >= after;
    fit.title = `Use the entire interval from ${formatTime(before)} to ${formatTime(after)}`;
    start.value = formatTime(Math.max(before, from - 650));
    end.value = formatTime(Math.min(after, to + 650, audioLength));
    text.value = originalText();
    invalidate();
    draw();
  }
  function range(): [number, number] {
    const a = millis(start),
      b = millis(end);
    if (a >= b || b > audioLength)
      throw new Error("Choose an increasing time range within the recording.");
    if (b - a > 60_000) throw new Error("Choose up to one minute of audio.");
    return [a, b];
  }
  function audition(): void {
    if (!player.paused) {
      stop();
      return;
    }
    try {
      play(...range());
    } catch (error) {
      failure(error);
    }
  }
  async function propose(): Promise<void> {
    invalidate();
    busy = true;
    controls();
    message("Timing the selected lines…");
    try {
      const [start_ms, end_ms] = range();
      const response = await fetch("/api/retime/preview", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          revision,
          divisor,
          phrase_ids: existing.map((row) => row.id),
          text: text.value,
          start_ms,
          end_ms,
        }),
        signal: events.signal,
      });
      const data = await response.json();
      if (!response.ok)
        throw new Error(data.detail ?? "Could not time these lines.");
      if (events.signal.aborted) return;
      draft = data as Draft;
      draw();
      previewMessage();
    } catch (error) {
      failure(error);
    } finally {
      if (!events.signal.aborted) {
        busy = false;
        controls();
      }
    }
  }
  function close(): void {
    stop();
    events.abort();
    player.removeAttribute("src");
    player.load();
    dialog.close();
    retimeLines.focus();
  }
  async function accept(): Promise<void> {
    if (!draft || busy || original.checked) return;
    stop();
    busy = true;
    controls();
    cancel.disabled = true;
    message("Saving…");
    try {
      await save(draft.draft);
      close();
    } catch (error) {
      failure(error);
    } finally {
      busy = false;
      cancel.disabled = false;
      controls();
    }
  }
  for (const menu of [first, last]) {
    menu.replaceChildren(
      ...track.map(
        (phrase, i) =>
          new Option(
            `${i + 1}. ${phrase.words.map((w) => w.text).join(" ")}`,
            String(i),
          ),
      ),
    );
    menu.selectedIndex = menu === first ? startIndex : endIndex;
    menu.addEventListener(
      "change",
      () => {
        if (first.selectedIndex > last.selectedIndex) {
          (menu === first ? last : first).selectedIndex = menu.selectedIndex;
        }
        select();
      },
      options,
    );
  }
  original.checked = false;
  cancel.disabled = false;
  original.addEventListener(
    "change",
    () => {
      draw();
      controls();
      if (original.checked)
        message("Saved timing. Uncheck to return to the preview.");
      else previewMessage();
    },
    options,
  );
  for (const input of [start, end, text])
    input.addEventListener("input", invalidate, options);
  fit.addEventListener(
    "click",
    () => {
      start.value = formatTime(
        track[first.selectedIndex - 1]?.words.at(-1)?.release_ms ?? 0,
      );
      end.value = formatTime(
        track[last.selectedIndex + 1]?.words[0]?.onset_ms ?? audioLength,
      );
      invalidate();
    },
    options,
  );
  reset.addEventListener("click", select, options);
  preview.addEventListener("click", () => void propose(), options);
  listen.addEventListener("click", audition, options);
  apply.addEventListener("click", () => void accept(), options);
  cancel.addEventListener("click", close, options);
  dialog.addEventListener(
    "cancel",
    (event) => {
      event.preventDefault();
      if (!cancel.disabled) close();
    },
    options,
  );
  select();
  dialog.showModal();
}
