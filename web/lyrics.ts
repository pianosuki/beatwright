import {
  formatSeconds,
  formatTenths,
  formatTime,
  segments,
  step,
  ticks,
  wheelDelta,
  wheelSteps,
  zoomSpan,
  type GridSegment,
} from "./grid.js";

import { bindInsert } from "./lyrics-insert.js";
import { bindTracks } from "./lyrics-tracks.js";
import { bindAlignment } from "./lyrics-align.js";
import { openPassage } from "./lyrics-retime.js";
import { bindWheelSeek, shouldCaptureKey } from "./input.js";
import { DIVISORS, syncTransportSelects } from "./transport.js";

import type {
  Track,
  Word,
  Phrase,
  Issue,
  State,
  Detail,
  WriteResponse,
  WordEntry,
  StageRecord,
  StageTrack,
  CachedWaveform,
} from "./lyrics-types.js";
import {
  element,
  projectName,
  saveStatus,
  saveAnnouncer,
  timelineBadge,
  issuesButton,
  issueCount,
  undoButton,
  redoButton,
  undoCount,
  redoCount,
  helpButton,
  nextFlag,
  wordHere,
  hearWord,
  retimeLines,
  reviewReason,
  importKind,
  timingFile,
  textOptions,
  timingOptions,
  importButton,
  banners,
  stagePanel,
  stage,
  stageHint,
  timeline,
  selectionAnnouncer,
  ruler,
  waveform,
  waveformStatus,
  lanes,
  marquee,
  playButton,
  timeLabel,
  timeAnnouncer,
  durationLabel,
  speedSelect,
  snapSelect,
  loopButton,
  volumeInput,
  audio,
  inspector,
  inspectorEmpty,
  reviewToggle,
  lineCount,
  inspectorBody,
  inspectorTrack,
  textInput,
  onsetInput,
  releaseInput,
  leadInInput,
  leadOutInput,
  leadUnit,
  reviewedInput,
  mergeText,
  multiRange,
  addButton,
  splitButton,
  mergeButton,
  deleteButton,
  inspectorStatus,
  multiPanel,
  multiCount,
  groupOffset,
  groupApply,
  groupDelete,
  multiStatus,
  lineList,
  importDialog,
  importForm,
  importTrack,
  importAnchor,
  importAnchorPlayhead,
  importText,
  importCount,
  importStatus,
  importCancel,
  importSubmit,
  issuesDialog,
  issuesList,
  issuesClose,
  helpDialog,
  helpClose,
} from "./lyrics-dom.js";

let current: State | null = null;
let etag: string | null = null;
let revision = 0;
let selected = new Set<string>();
let anchorId: string | null = null;
let rangeStartId: string | null = null;
let mergeKey = "";
let inspectorWordId: string | null = null;
let wordById = new Map<string, WordEntry>();
let ordered: WordEntry[] = [];
let time = 0;
let playing = false;
let pendingStart: symbol | null = null;
let speed = 1;
let span = 4000;
let divisor = 2;
let duration = 120000;
let lastFrame = performance.now();
let rulerCenter = 0;
let rulerTrack: HTMLElement | null = null;
let waveCenter = 0;
let buildWidth = 0;
let cueNodes = new Map<string, HTMLElement>();
let laneCues: HTMLElement[] = [];
let activeCues = new Set<string>();

let stageTracks: StageTrack[] = [];
let stageTimeline: { time: number; position: number }[] = [];
let loopWindow: { start: number; end: number } | null = null;
let loopEnabled = false;
let auditionEnd: number | null = null;
let waveformMin = new Float32Array(0);
let waveformMax = new Float32Array(0);
const waveformStepMs = 2;
let waveformJob: symbol | null = null;
let waveformError: string | null = null;
let audioReady = false;
let attachedKey: string | null = null;
let conflict = false;
let saveTimer: number | null = null;
let composing = false;
let leadUnitValue: "ms" | "beats" = "ms";
let writeChain: Promise<void> = Promise.resolve();
let structuralBusy = false;
let wheelResidual = 0;
let wheelMode: "seek" | "zoom" | "grid" | null = null;
let marqueeGesture: {
  pointer: number;
  x: number;
  y: number;
  additive: boolean;
  fromRuler: boolean;
} | null = null;
let cueGesture: {
  pointer: number;
  kind: "move" | "onset" | "release";
  startX: number;
  wordId: string;
  origin: Map<string, { onset: number; release: number }>;
  moved: boolean;
} | null = null;
let displayedTime = -1;
let announceTimer: number | null = null;

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

let announcedStatus = "";

function setStatus(message: string, error = false): void {
  saveStatus.textContent = message;
  saveStatus.classList.toggle("error", error);
  if (
    message === "Saving…" ||
    message.startsWith("Preparing") ||
    message.startsWith("Deleting")
  ) {
    announcedStatus = "";
  }
  if (
    message === "Saved" ||
    message === "No cues moved" ||
    message === "Reloaded" ||
    error ||
    message.startsWith("Conflict") ||
    message.startsWith("Delete failed")
  ) {
    if (message !== announcedStatus) {
      announcedStatus = message;
      saveAnnouncer.textContent = message;
    }
  }
}

function announceTime(): void {
  if (announceTimer !== null) window.clearTimeout(announceTimer);
  announceTimer = window.setTimeout(() => {
    announceTimer = null;
    timeAnnouncer.textContent = formatTime(time);
  }, 250);
}

function clamp(value: number, low: number, high: number): number {
  return Math.max(low, Math.min(high, value));
}

function trackFor(trackId: string): Track | null {
  return current?.project.tracks.find((track) => track.id === trackId) ?? null;
}

function visibleTracks(): Track[] {
  return (
    current?.project.tracks.filter(
      (track) => track.visible && phrasesForTrack(track.id).length > 0,
    ) ?? []
  );
}

function phrasesForTrack(trackId: string): Phrase[] {
  return (
    current?.lyrics.phrases.filter((phrase) => phrase.track_id === trackId) ??
    []
  );
}

function cueEntry(word: Word): number {
  return current?.cue_windows[word.id]?.entry_ms ?? word.onset_ms;
}

function cueExit(word: Word): number {
  return current?.cue_windows[word.id]?.exit_ms ?? word.release_ms;
}

function repeatSource(phraseId: string): boolean {
  return (
    current?.lyrics.phrases.some(
      (phrase) => phrase.repeat_link?.source_phrase_id === phraseId,
    ) ?? false
  );
}

function structuralLocked(phrase: Phrase): boolean {
  return Boolean(phrase.repeat_link) || repeatSource(phrase.id);
}

function anchorEntry(): WordEntry | null {
  return anchorId ? (wordById.get(anchorId) ?? null) : null;
}

function rebuildIndex(): void {
  wordById = new Map();
  ordered = [];
  if (!current) return;
  for (const track of visibleTracks()) {
    for (const phrase of phrasesForTrack(track.id)) {
      for (const word of phrase.words) {
        const entry = { word, phrase, track };
        wordById.set(word.id, entry);
        ordered.push(entry);
      }
    }
  }
  ordered.sort(
    (a, b) =>
      a.word.onset_ms - b.word.onset_ms || a.word.id.localeCompare(b.word.id),
  );
}

function installState(next: State, freshEtag: string | null = null): void {
  const first = current === null;
  current = next;
  revision = next.project.revision;
  if (freshEtag !== null) etag = freshEtag;
  if (first) {
    const preferred = next.project.settings.snap_divisor ?? 2;
    divisor = (DIVISORS as readonly number[]).includes(preferred)
      ? preferred
      : 2;
    snapSelect.value = String(divisor);
    syncTransportSelects();
  }
  rebuildIndex();
  const valid = new Set(wordById.keys());
  selected = new Set([...selected].filter((id) => valid.has(id)));
  if (anchorId && !valid.has(anchorId)) anchorId = [...selected][0] ?? null;
  duration = computeDuration();
  if (!rangeStartId || !selected.has(rangeStartId)) rangeStartId = anchorId;
  const loopAnchor = anchorEntry();
  if (loopEnabled && loopAnchor) loopWindow = lineWindow(loopAnchor);
  else if (loopEnabled && !loopAnchor) toggleLoop();
  renderHeader();
  renderStage();
  renderLanes();
  trackPanel.render();
  renderLines();
  renderInspector();
  renderIssues();
  renderBanners();
  installAudio();
  void loadWaveform();
  layout();
  updateSelectionStyles();
  if (importDialog.open && importKind.value === "auto") syncImportKind();
}

function computeDuration(): number {
  let end = 10000;
  if (current) {
    for (const entry of ordered)
      end = Math.max(end, entry.word.release_ms + 2000);
  }
  if (audioReady && Number.isFinite(audio.duration))
    end = Math.max(end, audio.duration * 1000);
  return end;
}

const reviewReasons: Record<string, string> = {
  check_lyrics: "Check the lyrics and repeats around this line.",
  timing_disagreement: "Timing estimates disagree on this word.",
  repeat_variation: "This word falls differently in a repeat.",
  phrase_disagreement:
    "Timing estimates disagree across this line. Try looping it.",
  inferred_repeat: "Check that this line repeats here.",
  rhythm_deviation:
    "This word falls outside the nearby pulse. Check the phrasing.",
};

function flagged(word: Word): boolean {
  return (
    word.review_status === "proposed" && Boolean(word.review_flags?.length)
  );
}

function reasons(word: Word): string {
  if (!flagged(word)) return "";
  return (word.review_flags ?? []).map((flag) => reviewReasons[flag]).join(" ");
}

function replayWord(): void {
  const entry = anchorEntry();
  if (!entry || selected.size !== 1 || hearWord.disabled) return;
  stopPlayback();
  seek(entry.word.onset_ms - 500);
  auditionEnd = entry.word.release_ms + 500;
  void playPause();
}

async function reviewAndContinue(): Promise<void> {
  const entry = anchorEntry();
  if (!entry || selected.size !== 1 || !flagged(entry.word)) return;
  const id = entry.word.id;
  const ok = await queueWrite(`/api/words/${id}`, "PATCH", {
    changes: { review_status: "reviewed" },
  });
  if (ok && anchorId === id) nextFlaggedCue();
}
wordHere.addEventListener("click", () => void moveOnGrid("playhead"));
hearWord.addEventListener("click", replayWord);

function selectedPassage() {
  const anchor = anchorEntry();
  if (!current?.project.retiming || !anchor) return null;
  const track = phrasesForTrack(anchor.track.id);
  const ids = new Set([...selected].map((id) => wordById.get(id)?.phrase.id));
  const lines = track.filter((line) => ids.has(line.id));
  if (
    lines.length !== ids.size ||
    !lines.length ||
    track.indexOf(lines.at(-1)!) - track.indexOf(lines[0]) + 1 !==
      lines.length ||
    lines.some(
      (line) =>
        structuralLocked(line) ||
        line.section_id !== anchor.phrase.section_id ||
        !line.words.every((word) => word.review_flags !== undefined),
    )
  )
    return null;
  return { track, first: lines[0].id, last: lines.at(-1)!.id };
}
retimeLines.addEventListener("click", async () => {
  stopPlayback();
  flushText();
  await writeChain;
  const passage = selectedPassage();
  if (!passage || conflict) return;
  const sourceRevision = revision;
  openPassage(
    passage.track,
    passage.first,
    passage.last,
    sourceRevision,
    divisor,
    audio,
    async (draft) => {
      if (conflict || revision !== sourceRevision)
        throw new Error("The project changed. Reopen these lines.");
      const ok = await queueWrite(
        "/api/retime/apply",
        "POST",
        { draft },
        {
          onSuccess(detail) {
            if (typeof detail.word_id === "string") {
              const entry = wordById.get(detail.word_id);
              if (entry) checkCue(entry);
            }
          },
        },
      );
      if (!ok)
        throw new Error(
          saveStatus.textContent || "Could not save the passage.",
        );
    },
  );
});
function checkCue(entry: WordEntry): void {
  if (auditionEnd !== null) stopPlayback();
  selectWord(entry.word.id);
  element("property-scroll", HTMLElement).scrollTop = 0;
  seek(Math.max(0, entry.word.onset_ms - 500));
}

function nextFlaggedCue(): void {
  const start = anchorId
    ? ordered.findIndex((entry) => entry.word.id === anchorId) + 1
    : 0;
  const entry = [...ordered.slice(start), ...ordered.slice(0, start)].find(
    (entry) => flagged(entry.word),
  );
  if (entry) checkCue(entry);
}
nextFlag.addEventListener("click", nextFlaggedCue);

function renderHeader(): void {
  if (!current) return;
  projectName.textContent = current.project.name;
  undoCount.textContent = String(current.history.undo_count);
  redoCount.textContent = String(current.history.redo_count);
  undoButton.disabled = current.history.undo_count === 0;
  redoButton.disabled = current.history.redo_count === 0;
  const flags = ordered.filter((entry) => flagged(entry.word)).length;
  nextFlag.hidden = flags === 0;
  nextFlag.textContent = `Next flag (${flags})`;
  const issueTotal = current.issues.length;
  issuesButton.hidden = issueTotal === 0;
  issueCount.textContent = String(issueTotal);
  const timeline = current.project.timeline;
  if (!timeline) {
    timelineBadge.hidden = true;
    timelineBadge.textContent = "";
    return;
  }
  timelineBadge.hidden = false;
  timelineBadge.textContent = timeline.stale
    ? "Timeline stale"
    : "Timeline current";
  timelineBadge.title = timeline.stale
    ? "You can keep editing. Recompile the timeline before previewing or exporting the updated lyrics."
    : "The compiled timeline matches the saved lyrics.";
  timelineBadge.classList.toggle("current", !timeline.stale);
}

function renderBanners(): void {
  banners.replaceChildren();
  if (!current) return;
  const add = (
    message: string,
    options: {
      error?: boolean;
      command?: string;
      action?: [string, () => void];
    } = {},
  ) => {
    const row = document.createElement("div");
    row.className = options.error ? "banner error" : "banner";
    const text = document.createElement("span");
    text.textContent = message;
    row.append(text);
    if (options.command) {
      const code = document.createElement("code");
      code.textContent = options.command;
      row.append(code);
    }
    if (options.action) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "ghost";
      button.textContent = options.action[0];
      button.addEventListener("click", options.action[1]);
      row.append(button);
    }
    banners.append(row);
  };
  if (!current.project.media.audio) {
    add(
      "No project audio. Copy the recording into the project folder and relink it.",
      {
        error: true,
        command:
          "beatwright track relink-audio PROJECT PROJECT/song.wav --revision current",
      },
    );
  }
  const mismatch = ordered.find(
    (entry) =>
      flagged(entry.word) && entry.word.review_flags?.includes("check_lyrics"),
  );
  if (mismatch) {
    add("Check for missing or extra lines before adjusting individual words.", {
      action: ["Go to line", () => checkCue(mismatch)],
    });
  }
  const pending = current.lyrics.reimport_pending ?? [];
  if (pending.length) {
    add(
      `${pending.length} reimport decision${pending.length === 1 ? "" : "s"} pending.`,
      {
        command: "beatwright lyric resolve",
      },
    );
  }
  const timeline = current.project.timeline;
  if (timeline?.stale) {
    add(
      timeline.revision === null
        ? "The compiled timeline has no recorded revision. Recompile it before previewing or exporting."
        : "The compiled timeline no longer matches the project. Recompile it before previewing or exporting.",
      { command: current.project.recompile_command },
    );
  }
  if (waveformError)
    add(`Waveform unavailable. ${waveformError}`, { error: true });
  if (conflict) {
    const drafts = [...unsaved.values()];
    add(
      drafts.length
        ? "Another writer changed the project. Copy unsaved edits before reloading."
        : "Another writer changed the project. Reload to continue.",
      {
        error: true,
        action: [
          drafts.length ? "Discard and reload" : "Reload",
          () => void reload(),
        ],
      },
    );
    for (const draft of drafts) add(draft, { error: true });
  }
}

function renderStage(): void {
  stage.replaceChildren();
  stageTracks = [];
  stageTimeline = [];
  stageHint.hidden = true;
  stageHint.textContent = "";
  if (!current) return;
  const tracks = visibleTracks();
  if (!tracks.length) {
    stageHint.textContent = current.lyrics.phrases.length
      ? "No visible lyrics"
      : "No lyrics yet";
    stageHint.hidden = false;
    return;
  }
  stage.style.setProperty("--stage-track-count", String(tracks.length));
  const canvas = document.createElement("canvas");
  const context = canvas.getContext("2d");
  if (!context) return;
  context.font = "600 34px system-ui, sans-serif";
  const byTime = new Map<number, StageRecord[]>();
  for (const track of tracks) {
    const row = document.createElement("div");
    row.className = "stage-row";
    const name = document.createElement("span");
    name.className = "stage-track";
    name.textContent = track.name;
    if (track.language) {
      const tag = document.createElement("small");
      tag.textContent = track.language;
      name.append(tag);
    }
    const ribbon = document.createElement("div");
    ribbon.className = "ribbon";
    const ribbonTrack = document.createElement("div");
    ribbonTrack.className = "ribbon-track";
    ribbon.append(ribbonTrack);
    row.append(ribbon);
    if (tracks.length > 1) row.append(name);
    stage.append(row);
    const words = phrasesForTrack(track.id)
      .flatMap((phrase) => phrase.words.map((word) => ({ word, phrase })))
      .sort(
        (a, b) =>
          a.word.onset_ms - b.word.onset_ms ||
          a.word.id.localeCompare(b.word.id),
      );
    if (!words.length) {
      stageTracks.push({
        row,
        ribbon,
        ribbonTrack,
        track,
        records: [],
        firstTime: 0,
        lastRelease: 0,
      });
      continue;
    }
    const records = words.map(({ word, phrase }) => {
      const width = Math.max(36, context.measureText(word.text).width);
      const record: StageRecord = {
        word,
        phrase,
        track,
        width,
        position: 0,
        node: null,
      };
      if (!byTime.has(word.onset_ms)) byTime.set(word.onset_ms, []);
      byTime.get(word.onset_ms)?.push(record);
      return record;
    });
    stageTracks.push({
      row,
      ribbon,
      ribbonTrack,
      track,
      records,
      firstTime: words[0]?.word.onset_ms ?? 0,
      lastRelease: words.reduce(
        (latest, item) => Math.max(latest, item.word.release_ms),
        Number.NEGATIVE_INFINITY,
      ),
    });
  }
  const times = [...byTime.keys()].sort((a, b) => a - b);
  const lastByTrack = new Map<string, StageRecord>();
  const anchors: { time: number; position: number }[] = [];
  for (const at of times) {
    const last = anchors.at(-1);
    let position = last ? last.position + (at - last.time) * 0.11 : 0;
    for (const record of byTime.get(at) ?? []) {
      const previous = lastByTrack.get(record.track.id);
      if (!previous) continue;
      const gap = previous.phrase.id === record.phrase.id ? 22 : 58;
      position = Math.max(
        position,
        previous.position + (previous.width + record.width) / 2 + gap,
      );
    }
    const currentByTrack = new Map<string, StageRecord>();
    for (const record of byTime.get(at) ?? []) {
      const previous = currentByTrack.get(record.track.id);
      record.position = previous
        ? previous.position + (previous.width + record.width) / 2 + 22
        : position;
      currentByTrack.set(record.track.id, record);
      lastByTrack.set(record.track.id, record);
    }
    anchors.push({ time: at, position });
  }
  stageTimeline = anchors;
  // Keep the cue nodes so playback can scroll each track with one transform.
  for (const track of stageTracks) {
    for (const record of track.records) {
      const node = document.createElement("span");
      node.className = "stage-word";
      node.dataset.wordId = record.word.id;
      node.textContent = record.word.text;
      node.title = `${record.word.text} · ${formatTime(record.word.onset_ms)} to ${formatTime(record.word.release_ms)}`;
      if (record.word.review_status === "proposed")
        node.classList.add("proposed");
      if (track.track.language) node.lang = track.track.language;
      node.addEventListener("click", (event) =>
        clickWord(record.word.id, event),
      );
      node.style.left = `${record.position}px`;
      node.style.opacity = "0";
      track.ribbonTrack.append(node);
      record.node = node;
    }
  }
  const first = Math.min(...stageTracks.map((track) => track.firstTime));
  const last = Math.max(...stageTracks.map((track) => track.lastRelease));
  if (Number.isFinite(first)) {
    stageHint.textContent = `Lyrics begin at ${formatSeconds(first)}`;
    stageHint.hidden = !(time < first - 3000 || time > last + 2500);
  }
  if (current.project.media.background) {
    stagePanel.style.backgroundImage =
      "linear-gradient(rgba(7,9,12,0.72), rgba(7,9,12,0.88)), url(/api/media/background)";
    stagePanel.style.backgroundSize = "cover";
    stagePanel.style.backgroundPosition = "center";
  } else {
    stagePanel.style.backgroundImage = "";
  }
  updateStage();
}

function stageCamera(
  anchors: { time: number; position: number }[],
  at: number,
): number {
  if (anchors.length === 1)
    return (anchors[0]?.position ?? 0) + (at - (anchors[0]?.time ?? 0)) * 0.11;
  let low = 0;
  let high = anchors.length - 1;
  while (low < high) {
    const middle = Math.floor((low + high + 1) / 2);
    if ((anchors[middle]?.time ?? 0) <= at) low = middle;
    else high = middle - 1;
  }
  const left = anchors[low];
  const right = anchors[Math.min(low + 1, anchors.length - 1)];
  if (!left || !right) return 0;
  if (left === right) return left.position + (at - left.time) * 0.11;
  return (
    left.position +
    ((at - left.time) / (right.time - left.time)) *
      (right.position - left.position)
  );
}

function firstVisibleRecord(records: StageRecord[], edge: number): number {
  let low = 0;
  let high = records.length;
  while (low < high) {
    const middle = Math.floor((low + high) / 2);
    if ((records[middle]?.position ?? 0) < edge) low = middle + 1;
    else high = middle;
  }
  return low;
}

function updateStage(): void {
  if (!current || !stageTimeline.length) return;
  const width = stage.clientWidth;
  if (!width) return;
  const first = Math.min(...stageTracks.map((track) => track.firstTime));
  const last = Math.max(...stageTracks.map((track) => track.lastRelease));
  if (Number.isFinite(first)) {
    stageHint.textContent =
      time < first - 3000
        ? `Lyrics begin at ${formatSeconds(first)}`
        : time > last + 2500
          ? "End of lyrics"
          : "";
    stageHint.hidden = !(time < first - 3000 || time > last + 2500);
  }
  const firstAnchor = stageTimeline[0];
  const lastAnchor = stageTimeline.at(-1);
  if (!firstAnchor || !lastAnchor) return;
  const camera =
    time < firstAnchor.time
      ? firstAnchor.position -
        Math.min((firstAnchor.time - time) * 0.11, width * 0.37)
      : time > lastAnchor.time
        ? lastAnchor.position +
          Math.min((time - lastAnchor.time) * 0.11, width * 0.37)
        : stageCamera(stageTimeline, time);
  for (const track of stageTracks) {
    const ribbonWidth = track.ribbon.clientWidth;
    if (!ribbonWidth) continue;
    track.row.style.opacity = String(
      Math.max(
        0,
        Math.min(
          1,
          (time - track.firstTime + 3000) / 1000,
          (track.lastRelease + 2500 - time) / 1000,
        ),
      ),
    );
    track.ribbonTrack.style.transform = `translateX(${ribbonWidth / 2 - camera}px)`;
    const edge = ribbonWidth / 2 + 130;
    const start = firstVisibleRecord(track.records, camera - edge);
    for (let index = start; index < track.records.length; index++) {
      const record = track.records[index];
      if (!record || record.position > camera + edge) break;
      const node = record.node;
      if (!node) continue;
      const x = ribbonWidth / 2 + record.position - camera;
      const proximity = Math.max(
        0,
        1 - Math.abs(x - ribbonWidth / 2) / (ribbonWidth / 2),
      );
      const attack = Math.max(
        0,
        Math.min(1, (time - record.word.onset_ms + 80) / 160),
      );
      const release = Math.max(
        0,
        Math.min(1, (cueExit(record.word) - time + 80) / 160),
      );
      const emphasis = Math.min(attack, release);
      const scale = 0.72 + 0.22 * proximity + 0.12 * emphasis;
      node.style.transform = `translate(-50%, -50%) scale(${scale})`;
      node.style.opacity = String(0.42 + 0.35 * proximity + 0.23 * emphasis);
      node.classList.toggle(
        "active",
        record.word.onset_ms <= time && time < record.word.release_ms,
      );
      node.classList.toggle("selected", selected.has(record.word.id));
    }
  }
}

function renderLanes(): void {
  lanes.replaceChildren();
  cueNodes = new Map();
  laneCues = [];
  const tracks = visibleTracks();
  timeline.style.setProperty("--lane-count", String(tracks.length));
  for (const track of tracks) {
    const lane = document.createElement("div");
    lane.className = "lane";
    lane.dataset.track = track.id;
    lane.setAttribute("role", "group");
    lane.setAttribute("aria-label", `${track.name} cues`);
    const label = document.createElement("div");
    label.className = "lane-label";
    label.textContent = label.title = track.name;
    const area = document.createElement("div");
    area.className = "lane-cues";
    for (const phrase of phrasesForTrack(track.id)) {
      for (const word of phrase.words) {
        const cue = document.createElement("div");
        cue.className = "cue";
        cue.id = `cue-${word.id}`;
        cue.dataset.wordId = word.id;
        cue.setAttribute("role", "button");
        cue.setAttribute("aria-pressed", "false");
        cue.tabIndex = -1;
        cue.setAttribute(
          "aria-label",
          `${word.text}, ${formatTime(word.onset_ms)} to ${formatTime(word.release_ms)}${word.review_status === "proposed" ? ", proposed" : ""}`,
        );
        cue.title = `${word.text}\n${formatTime(word.onset_ms)} to ${formatTime(word.release_ms)}`;
        if (word.review_status === "proposed") cue.classList.add("proposed");
        if (flagged(word)) {
          cue.classList.add("flagged");
          cue.title += "\n" + reasons(word);
          cue.setAttribute(
            "aria-label",
            cue.getAttribute("aria-label") + ", flagged. " + reasons(word),
          );
        }
        if (phrase.repeat_link) cue.classList.add("repeat");
        const text = document.createElement("span");
        text.textContent = word.text;
        cue.append(text);
        for (const edge of ["onset", "release"]) {
          const handle = document.createElement("span");
          handle.className = "cue-resize";
          handle.dataset.resize = edge;
          handle.title = "Drag to change " + edge;
          handle.setAttribute("aria-hidden", "true");
          cue.append(handle);
        }
        area.append(cue);
        cueNodes.set(word.id, cue);
      }
    }
    laneCues.push(area);
    if (tracks.length > 1) lane.append(label);
    lane.append(area);
    lanes.append(lane);
  }
}

const lineWords = new Map<string, HTMLElement>();

function renderLines(): void {
  lineList.replaceChildren();
  lineWords.clear();
  if (!current) return;
  const tracks = visibleTracks();
  const count = tracks.reduce(
    (sum, t) => sum + phrasesForTrack(t.id).length,
    0,
  );
  lineCount.textContent = count
    ? `${count} line${count === 1 ? "" : "s"} · ${ordered.length} cue${ordered.length === 1 ? "" : "s"}`
    : "";
  if (!tracks.length) {
    const empty = document.createElement("p");
    empty.className = "empty";
    empty.textContent = current.lyrics.phrases.length
      ? "Show a track to see its lyrics."
      : "Choose Add line to start typing or Import to load lyrics.";
    lineList.append(empty);
  }
  for (const track of tracks) {
    const phrases = phrasesForTrack(track.id);
    if (tracks.length > 1) {
      const heading = document.createElement("div");
      heading.className = "line-track";
      heading.textContent = track.name;
      lineList.append(heading);
    }
    for (const phrase of phrases) {
      if (!phrase.words.length) continue;
      const first = phrase.words[0];
      const button = document.createElement("button");
      button.type = "button";
      button.className = "line";
      if (phrase.words.every((word) => word.review_status === "proposed")) {
        button.classList.add("proposed");
      }
      if (phrase.words.some(flagged)) button.classList.add("flagged");
      const when = document.createElement("span");
      when.className = "when";
      when.textContent = formatTime(first ? first.onset_ms : 0);
      const words = document.createElement("span");
      words.className = "words";
      for (const word of phrase.words) {
        if (words.childElementCount && phrase.split_mode !== "character")
          words.append(" ");
        const token = document.createElement("span");
        token.textContent = word.text;
        token.dataset.cue = word.id;
        lineWords.set(word.id, token);
        words.append(token);
      }
      button.dataset.phraseId = phrase.id;
      button.title =
        "Ctrl-click to toggle a cue. Shift-click a word for a range or a timestamp for the line.";
      button.append(when, words);
      if (anchorId && phrase.words.some((word) => word.id === anchorId)) {
        button.setAttribute("aria-current", "true");
      }
      button.addEventListener("click", (event) => {
        flushText();
        const anchor = phrase.words[0]?.id ?? null;
        if (!anchor) return;
        const id =
          event.target instanceof HTMLElement
            ? event.target.dataset.cue
            : undefined;
        if (!id && event.shiftKey) {
          selectWord(anchor, {
            seek: true,
            ids: phrase.words.map((w) => w.id),
          });
        } else clickWord(id ?? anchor, event);
      });
      lineList.append(button);
    }
  }
}

function renderInspector(): void {
  if (!current) return;
  const ids = [...selected];
  const line = anchorEntry()?.phrase;
  const oneLine = line && ids.every((id) => wordById.get(id)?.phrase === line);
  lyricEdits.update(Boolean(oneLine), !!line && structuralLocked(line));
  retimeLines.hidden = !selectedPassage();
  if (ids.length < 2) mergeKey = "";
  reviewToggle.hidden = ids.length !== 1;
  inspectorTrack.textContent = "";
  loopButton.disabled = ids.length === 0;
  if (!ids.length) {
    inspectorWordId = null;
    inspectorEmpty.hidden = false;
    inspectorBody.hidden = true;
    multiPanel.hidden = true;
    return;
  }
  inspectorEmpty.hidden = true;
  if (ids.length > 1) {
    inspectorWordId = null;
    inspectorBody.hidden = true;
    multiPanel.hidden = false;
    multiCount.textContent = `${ids.length} cues selected`;
    const entries = ids
      .map((id) => wordById.get(id))
      .filter((entry): entry is WordEntry => Boolean(entry));
    const locked = entries.some((entry) => structuralLocked(entry.phrase));
    const from = Math.min(...entries.map((e) => e.word.onset_ms));
    const to = Math.max(...entries.map((e) => e.word.release_ms));
    multiRange.textContent = formatTime(from) + " – " + formatTime(to);
    const words = oneLine ? line.words.filter((w) => selected.has(w.id)) : [];
    const contiguous =
      oneLine &&
      line.words.indexOf(words.at(-1)!) - line.words.indexOf(words[0]) + 1 ===
        ids.length;
    const mergeable = contiguous && !locked;
    const key = JSON.stringify([ids, mergeable, words.map((w) => w.text)]);
    if (mergeKey !== key) {
      mergeKey = key;
      mergeText.value = mergeable
        ? words
            .map((w) => w.text)
            .join(line.split_mode === "character" ? "" : " ")
        : "";
    }
    mergeText.disabled = !mergeable || structuralBusy;
    mergeButton.disabled =
      mergeText.disabled ||
      !mergeText.value.trim() ||
      mergeText.value.length > 1024;
    groupDelete.disabled = locked || structuralBusy;
    groupApply.disabled = locked || structuralBusy;
    if (document.activeElement !== groupOffset) groupOffset.value = "0";
    multiStatus.textContent = locked
      ? "Unlink the repeat to edit these cues."
      : !contiguous
        ? "Merge requires consecutive cues on one line."
        : mergeText.value.length > 1024
          ? "Shorten the merged text to 1,024 characters."
          : "";
    return;
  }
  multiPanel.hidden = true;
  inspectorBody.hidden = false;
  const anchor = anchorEntry();
  const single = ids.length === 1 && anchor !== null;
  if (!anchor) return;
  // Tab can focus the next field while a retry is loading its peer value.
  // Preserve the field with unsaved input.
  const active =
    editing?.entry.word.id === anchor.word.id ? editing.field : null;
  inspectorWordId = anchor.word.id;
  hearWord.disabled = !current.project.media.audio;
  const linked = structuralLocked(anchor.phrase);
  wordHere.disabled = linked;
  reviewReason.textContent = reasons(anchor.word);
  reviewReason.hidden = !reviewReason.textContent;
  const repeatLabel = anchor.phrase.repeat_link
    ? "linked repeat"
    : repeatSource(anchor.phrase.id)
      ? "linked repeat source"
      : "";
  inspectorTrack.textContent =
    repeatLabel || `${anchor.word.release_ms - anchor.word.onset_ms} ms`;
  textInput.disabled = !single;
  onsetInput.disabled = !single;
  releaseInput.disabled = !single;
  leadInInput.disabled = !single;
  leadOutInput.disabled = !single;
  leadUnit.disabled = !single;
  reviewedInput.disabled = !single;
  if (!single) {
    if (active !== textInput) textInput.value = "";
    if (active !== onsetInput) onsetInput.value = "";
    if (active !== releaseInput) releaseInput.value = "";
    if (active !== leadInInput) leadInInput.value = "";
    if (active !== leadOutInput) leadOutInput.value = "";
    reviewedInput.checked = false;
  } else {
    if (active !== textInput) {
      const text = pendingText.get(anchor.word.id) ?? anchor.word.text;
      if (textInput.value !== text) textInput.value = text;
    }
    if (active !== onsetInput) onsetInput.value = String(anchor.word.onset_ms);
    if (active !== releaseInput)
      releaseInput.value = String(anchor.word.release_ms);
    const hasBeats =
      anchor.word.lead_in_beats !== undefined ||
      anchor.word.lead_out_beats !== undefined;
    if (active !== leadInInput && active !== leadOutInput)
      leadUnitValue = hasBeats ? "beats" : "ms";
    leadUnit.value = leadUnitValue;
    const leadIn =
      leadUnitValue === "beats"
        ? (anchor.word.lead_in_beats ?? "0")
        : String(anchor.word.lead_in_ms);
    const leadOut =
      leadUnitValue === "beats"
        ? (anchor.word.lead_out_beats ?? "0")
        : String(anchor.word.lead_out_ms);
    if (active !== leadInInput) leadInInput.value = leadIn;
    if (active !== leadOutInput) leadOutInput.value = leadOut;
    reviewedInput.checked = anchor.word.review_status === "reviewed";
  }
  splitButton.disabled = linked || !single;
  addButton.disabled = linked || !single;
  deleteButton.disabled = linked || structuralBusy;
}

function issueLabel(issue: Issue): string {
  switch (issue.kind) {
    case "core_overlap": {
      const track = issue.track_id ? trackFor(issue.track_id) : null;
      return `Overlap${track ? ` on ${track.name}` : ""}`;
    }
    case "invalid_lead":
      return "Invalid lead";
    case "invalid_span":
      return "Release does not follow onset";
    case "missing_track":
      return "Missing track";
    default:
      return issue.kind.replaceAll("_", " ");
  }
}

function issueText(issue: Issue): string {
  if (issue.message) return issue.message;
  if (issue.kind === "core_overlap") {
    const names = (issue.word_ids ?? [])
      .map((id) => wordById.get(id)?.word.text)
      .filter((text): text is string => Boolean(text));
    return names.length ? names.join(" / ") : "Adjacent cues overlap";
  }
  const word = issue.word_id ? wordById.get(issue.word_id) : null;
  if (word) return `${word.word.text} · ${formatTime(word.word.onset_ms)}`;
  return "";
}

function renderIssues(): void {
  issuesList.replaceChildren();
  if (!current) return;
  for (const issue of current.issues) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "issue";
    const kind = document.createElement("span");
    kind.className = "kind";
    kind.textContent = issueLabel(issue);
    const text = document.createElement("span");
    text.textContent = issueText(issue);
    button.append(kind, document.createElement("br"), text);
    const ids = issue.word_ids ?? (issue.word_id ? [issue.word_id] : []);
    if (ids.length && !wordById.has(ids[0])) {
      text.textContent = "Show this track to inspect the cue.";
      button.disabled = true;
    } else if (ids.length) {
      button.addEventListener("click", () => {
        issuesDialog.close();
        selectWord(ids[0] ?? "", { seek: true, ids });
      });
    }
    issuesList.append(button);
  }
  if (!current.issues.length) {
    const empty = document.createElement("p");
    empty.className = "muted";
    empty.textContent = "No validation issues.";
    issuesList.append(empty);
  }
}

function installAudio(): void {
  const key = current?.project.media.audio_key ?? null;
  if (key === attachedKey) return;
  attachedKey = key;
  stopPlayback();
  audioReady = false;
  waveformJob = null;
  waveformError = null;
  waveformMin = new Float32Array(0);
  waveformMax = new Float32Array(0);
  waveform.hidden = true;
  waveformStatus.hidden = true;
  if (key) audio.src = "/api/media/audio";
  else audio.removeAttribute("src");
  audio.load();
}

function waveformDatabase(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open("beatwright-lyrics", 1);
    request.onupgradeneeded = () => {
      request.result.createObjectStore("waveforms", { keyPath: "key" });
    };
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
}

async function readCachedWaveform(key: string): Promise<CachedWaveform | null> {
  const database = await waveformDatabase();
  return new Promise((resolve, reject) => {
    const request = database
      .transaction("waveforms", "readonly")
      .objectStore("waveforms")
      .get(key);
    request.onsuccess = () =>
      resolve((request.result as CachedWaveform) ?? null);
    request.onerror = () => reject(request.error);
  });
}

async function writeCachedWaveform(cache: CachedWaveform): Promise<void> {
  const database = await waveformDatabase();
  await new Promise<void>((resolve, reject) => {
    const transaction = database.transaction("waveforms", "readwrite");
    transaction.objectStore("waveforms").put(cache);
    transaction.oncomplete = () => resolve();
    transaction.onerror = () => reject(transaction.error);
  });
}

async function loadWaveform(): Promise<void> {
  if (!current?.project.media.audio || waveformJob || waveformMax.length)
    return;
  const job = Symbol();
  waveformJob = job;
  waveformStatus.hidden = false;
  const cacheKey = current.project.media.audio_key;
  if (cacheKey) {
    try {
      const cached = await readCachedWaveform(cacheKey);
      if (waveformJob !== job) return;
      if (cached?.version === 2 && cached.stepMs === waveformStepMs) {
        waveformMin = new Float32Array(cached.min);
        waveformMax = new Float32Array(cached.max);
        waveformError = null;
        waveform.hidden = false;
        drawWaveform(buildWidth / span, time);
        renderBanners();
        waveformJob = null;
        waveformStatus.hidden = true;
        return;
      }
    } catch {
      // A blocked or unavailable cache falls back to decoding.
    }
  }
  let context: AudioContext | null = null;
  try {
    const response = await fetch("/api/media/audio", { cache: "no-store" });
    if (!response.ok)
      throw new Error(`Could not load audio (HTTP ${response.status})`);
    const bytes = await response.arrayBuffer();
    if (waveformJob !== job) return;
    context = new AudioContext();
    const buffer = await context.decodeAudioData(bytes);
    if (waveformJob !== job) return;
    const bucketsPerSecond = 1000 / waveformStepMs;
    const count = Math.ceil(
      (buffer.length * bucketsPerSecond) / buffer.sampleRate,
    );
    const mins = new Float32Array(count);
    const maxs = new Float32Array(count);
    for (let ch = 0; ch < buffer.numberOfChannels; ch++) {
      const channel = buffer.getChannelData(ch);
      let sample = 0;
      for (let index = 0; index < count; index++) {
        let low = mins[index] ?? 0,
          high = maxs[index] ?? 0;
        // At 44.1 kHz a 2 ms window spans 88.2 samples. Rounding the
        // window size instead of each boundary accumulates drift.
        const end = Math.min(
          channel.length,
          Math.ceil(((index + 1) * buffer.sampleRate) / bucketsPerSecond),
        );
        for (; sample < end; sample++) {
          const value = channel[sample] ?? 0;
          if (value < low) low = value;
          if (value > high) high = value;
        }
        mins[index] = low;
        maxs[index] = high;
      }
    }
    waveformMin = mins;
    waveformMax = maxs;
    waveformError = null;
    waveform.hidden = false;
    drawWaveform(buildWidth / span, time);
    renderBanners();
    if (cacheKey) {
      try {
        await writeCachedWaveform({
          key: cacheKey,
          version: 2,
          stepMs: waveformStepMs,
          min: mins,
          max: maxs,
        });
      } catch {
        // The waveform is still usable when the cache cannot be written.
      }
    }
  } catch (error) {
    if (waveformJob !== job) return;
    waveformError = errorMessage(error);
    waveform.hidden = true;
    renderBanners();
  } finally {
    await context?.close();
    if (waveformJob === job) {
      waveformJob = null;
      waveformStatus.hidden = true;
    }
  }
}

function grid(): GridSegment[] {
  return segments(current?.project.tempo_map);
}

function drawRuler(pxPerMs: number, center: number): void {
  if (!rulerTrack) {
    rulerTrack = document.createElement("div");
    rulerTrack.className = "ruler-track";
    ruler.append(rulerTrack);
  }
  const nodes: HTMLElement[] = [];
  const rows = grid();
  const viewStart = center - span;
  const viewEnd = center + span;
  for (const [index, segment] of rows.entries()) {
    const beat = segment.beat / divisor;
    for (const { position, kind } of ticks(segment, rows[index + 1]?.start, {
      from: Math.max(viewStart, segment.start),
      to: viewEnd,
      divisor,
      stride: beat * pxPerMs < 7 ? divisor : 1,
      limit: 1200 - nodes.length,
      allowNegative: false,
    })) {
      const node = document.createElement("div");
      node.className = `tick ${kind}`;
      node.style.left = `${position * pxPerMs}px`;
      if (
        kind === "bar" &&
        beat * divisor * segment.beatsPerBar * pxPerMs > 70 &&
        position >= Math.min(0, segment.start)
      ) {
        const label = document.createElement("span");
        label.className = "tick-label";
        label.textContent = formatTenths(position);
        node.append(label);
      }
      nodes.push(node);
    }
  }
  rulerTrack.replaceChildren(...nodes);
  rulerCenter = center;
}

function drawWaveform(pxPerMs: number, center: number): void {
  if (!waveformMax.length || !buildWidth) {
    waveform.hidden = true;
    return;
  }
  waveform.hidden = false;
  const windowMs = span * 4;
  const start = center - windowMs / 2;
  const width = Math.max(1, Math.round(windowMs * pxPerMs));
  const height = 44;
  waveform.width = width;
  waveform.height = height;
  waveform.style.left = `${start * pxPerMs}px`;
  waveform.style.width = `${width}px`;
  const context = waveform.getContext("2d");
  if (!context) return;
  context.clearRect(0, 0, width, height);
  context.fillStyle = "rgba(255,255,255,0.1)";
  context.fillRect(0, height / 2, width, 1);
  context.fillStyle = "rgba(119,191,255,0.38)";
  const middle = height / 2;
  for (let x = 0; x < width; x++) {
    const at = start + x / pxPerMs;
    const first = Math.max(0, Math.floor(at / waveformStepMs));
    const stop = Math.min(
      waveformMax.length,
      Math.ceil((at + 1 / pxPerMs) / waveformStepMs),
    );
    if (first >= stop) continue;
    let low = 0,
      high = 0;
    for (let index = first; index < stop; index++) {
      low = Math.min(low, waveformMin[index] ?? 0);
      high = Math.max(high, waveformMax[index] ?? 0);
    }
    const top = middle - high * middle * 0.92;
    const bottom = middle - low * middle * 0.92;
    context.fillRect(x, top, 1, Math.max(1, bottom - top));
  }
  waveCenter = center;
}

function positionGeometry(): void {
  if (!current) return;
  const width = timeline.clientWidth;
  if (!width) return;
  buildWidth = width;
  const pxPerMs = buildWidth / span;
  for (const [id, node] of cueNodes) {
    const entry = wordById.get(id);
    if (!entry) continue;
    node.style.left = `${entry.word.onset_ms * pxPerMs}px`;
    node.style.width = `${Math.max(12, (entry.word.release_ms - entry.word.onset_ms) * pxPerMs)}px`;
  }
  drawRuler(pxPerMs, time);
  drawWaveform(pxPerMs, time);
  const shift = buildWidth / 2 - time * pxPerMs;
  if (rulerTrack) rulerTrack.style.transform = `translateX(${shift}px)`;
  waveform.style.transform = `translateX(${shift}px)`;
  for (const area of laneCues) area.style.transform = `translateX(${shift}px)`;
}

function layout(): void {
  if (!current) return;
  positionGeometry();
  renderTime();
  updateActive();
  updateSelectionStyles();
}

function updateActive(): void {
  const nextCues = new Set<string>();
  for (const [id, entry] of wordById) {
    if (time >= cueEntry(entry.word) && time < cueExit(entry.word))
      nextCues.add(id);
  }
  for (const id of activeCues)
    if (!nextCues.has(id)) cueNodes.get(id)?.classList.remove("active");
  for (const id of nextCues)
    if (!activeCues.has(id)) cueNodes.get(id)?.classList.add("active");
  activeCues = nextCues;
  let nextPhrase: string | null = null;
  for (const entry of wordById.values()) {
    const first = entry.phrase.words[0];
    const last = entry.phrase.words.at(-1);
    if (!first || !last) continue;
    if (time >= cueEntry(first) && time < cueExit(last)) {
      nextPhrase = entry.phrase.id;
      break;
    }
  }
  for (const line of lineList.querySelectorAll<HTMLElement>(".line")) {
    line.classList.toggle("playing", line.dataset.phraseId === nextPhrase);
  }
}

function updateSelectionStyles(): void {
  trackPanel.highlight(anchorEntry()?.track.id);
  for (const track of stageTracks)
    for (const record of track.records)
      record.node?.classList.toggle("selected", selected.has(record.word.id));
  for (const [id, node] of cueNodes) {
    node.classList.toggle("selected", selected.has(id));
    node.setAttribute("aria-pressed", selected.has(id) ? "true" : "false");
  }
  for (const [id, node] of lineWords)
    node.classList.toggle("selected", selected.has(id));
  const phraseId = anchorEntry()?.phrase.id;
  for (const button of lineList.querySelectorAll<HTMLElement>(".line")) {
    button.setAttribute(
      "aria-current",
      String(button.dataset.phraseId === phraseId),
    );
  }
}

function clickWord(id: string, event: MouseEvent): void {
  const toggle = event.ctrlKey || event.metaKey;
  selectWord(id, {
    toggle,
    range: event.shiftKey,
    seek: !event.shiftKey && !toggle,
  });
}

function selectWord(
  id: string,
  options: {
    seek?: boolean;
    toggle?: boolean;
    range?: boolean;
    ids?: string[];
  } = {},
): void {
  const target = wordById.get(id);
  if (!target) return;
  flushText();
  const pivot = rangeStartId ? wordById.get(rangeStartId) : null;
  if (options.range && pivot && pivot.track.id === target.track.id) {
    const lane = phrasesForTrack(target.track.id).flatMap((line) => line.words);
    const a = lane.indexOf(pivot.word),
      b = lane.indexOf(target.word);
    const range = lane
      .slice(Math.min(a, b), Math.max(a, b) + 1)
      .map((word) => word.id);
    selected = new Set(options.toggle ? [...selected, ...range] : range);
    anchorId = id;
  } else {
    if (options.ids)
      selected = new Set(options.ids.filter((id) => wordById.has(id)));
    else if (options.toggle || options.range) {
      if (options.toggle && selected.has(id)) selected.delete(id);
      else selected.add(id);
    } else selected = new Set([id]);
    anchorId = selected.has(id) ? id : ([...selected].at(-1) ?? null);
    rangeStartId = anchorId;
  }
  if (!selected.size) {
    clearSelection();
    return;
  }
  inspectorStatus.textContent = "";
  renderInspector();
  updateSelectionStyles();
  if (anchorId) {
    const line = lineWords.get(anchorId);
    if (line) {
      const top =
        line.getBoundingClientRect().top - lineList.getBoundingClientRect().top;
      if (top < 0 || top + line.offsetHeight > lineList.clientHeight)
        lineList.scrollTop +=
          top - (lineList.clientHeight - line.offsetHeight) / 2;
    }
  }
  if (loopEnabled) {
    const entry = wordById.get(anchorId ?? id);
    if (entry) loopWindow = lineWindow(entry);
  }
  announceSelection();
  if (options.seek) {
    const entry = wordById.get(id);
    if (entry) seek(entry.word.onset_ms);
  }
}

function announceSelection(): void {
  const entry = anchorId ? wordById.get(anchorId) : null;
  if (!entry) {
    selectionAnnouncer.textContent = "Selection cleared";
    return;
  }
  const { word } = entry;
  const review = word.review_status === "proposed" ? ", proposed" : "";
  selectionAnnouncer.textContent =
    selected.size > 1
      ? `${selected.size} cues selected. Anchor cue: ${word.text}, ${formatTime(word.onset_ms)}${review}`
      : `${word.text}, ${formatTime(word.onset_ms)} to ${formatTime(word.release_ms)}${review}`;
}

function clearSelection(): void {
  flushText();
  selected.clear();
  rangeStartId = null;
  anchorId = null;
  if (loopEnabled) {
    loopEnabled = false;
    loopButton.setAttribute("aria-pressed", "false");
  }
  renderInspector();
  updateSelectionStyles();
  announceSelection();
}

function cancelGesture(): void {
  if (cueGesture) {
    for (const id of cueGesture.origin.keys()) {
      const node = cueNodes.get(id);
      if (node) {
        node.style.transform = "";
        node.classList.remove("dragging");
      }
    }
    cueGesture = null;
    positionGeometry();
  }
  if (marqueeGesture) {
    marqueeGesture = null;
    marquee.hidden = true;
  }
}

function renderTime(): void {
  if (Math.abs(time - displayedTime) < 1) return;
  displayedTime = time;
  timeLabel.textContent = formatTime(time);
  durationLabel.textContent = `/ ${formatSeconds(duration)}`;
}

function syncAudio(): void {
  if (!audioReady || !audio.hasAttribute("src")) return;
  try {
    audio.currentTime = time / 1000;
  } catch {
    // Metadata may still be loading. The next frame follows the clock.
  }
}

function seek(value: number, sync = true): void {
  auditionEnd = null;
  time = clamp(value, 0, Math.max(0, duration));
  if (sync) syncAudio();
  displayedTime = -1;
  renderTime();
  if (!playing) announceTime();
}

function updatePlayButton(): void {
  const active = playing || pendingStart !== null;
  playButton.textContent = active ? "⏸" : "▶";
  playButton.setAttribute("aria-label", active ? "Pause" : "Play");
}

function stopPlayback(): void {
  auditionEnd = null;
  pendingStart = null;
  playing = false;
  audio.pause();
  updatePlayButton();
}

async function playPause(): Promise<void> {
  if (playing || pendingStart !== null) {
    stopPlayback();
    return;
  }
  if (!current?.project.media.audio) {
    setStatus("Audio is unavailable", true);
    return;
  }
  // Space can cancel a start while the browser is still seeking or decoding.
  const request = Symbol();
  pendingStart = request;
  updatePlayButton();
  try {
    syncAudio();
    if (audio.hasAttribute("src")) await audio.play();
    if (pendingStart !== request) return;
    pendingStart = null;
    playing = true;
    lastFrame = performance.now();
  } catch (error) {
    if (pendingStart !== request) return;
    stopPlayback();
    setStatus(errorMessage(error), true);
  }
}

function lineWindow(entry: WordEntry): { start: number; end: number } | null {
  const words = entry.phrase.words;
  const first = words[0];
  const last = words[words.length - 1];
  if (!first || !last) return null;
  return {
    start: Math.max(0, first.onset_ms - 500),
    end: last.release_ms + 500,
  };
}

function toggleLoop(): void {
  if (loopEnabled) {
    loopEnabled = false;
    loopButton.setAttribute("aria-pressed", "false");
    return;
  }
  const anchor = anchorEntry();
  const window = anchor ? lineWindow(anchor) : null;
  if (!window) return;
  loopWindow = window;
  loopEnabled = true;
  loopButton.setAttribute("aria-pressed", "true");
  if (time < window.start || time > window.end) seek(window.start);
}

function frame(now: number): void {
  if (playing) {
    if (audioReady && audio.hasAttribute("src"))
      time = audio.currentTime * 1000;
    else time += (now - lastFrame) * speed;
    if (auditionEnd !== null) {
      if (time >= auditionEnd) stopPlayback();
    } else if (loopEnabled && loopWindow && time > loopWindow.end)
      seek(loopWindow.start);
    if (time >= duration) {
      time = duration;
      stopPlayback();
    }
  }
  lastFrame = now;
  if (current) {
    const px = buildWidth / span;
    const shift = buildWidth / 2 - time * px;
    if (rulerTrack) rulerTrack.style.transform = `translateX(${shift}px)`;
    waveform.style.transform = `translateX(${shift}px)`;
    for (const area of laneCues)
      area.style.transform = `translateX(${shift}px)`;
    if (Math.abs(time - rulerCenter) > span / 4) drawRuler(px, time);
    if (Math.abs(time - waveCenter) > span) drawWaveform(px, time);
    updateStage();
    updateActive();
  }
  renderTime();
  requestAnimationFrame(frame);
}

const unsaved = new Map<string, string>();
const pendingText = new Map<string, string>();
type InspectorEdit = {
  entry: WordEntry;
  field: HTMLInputElement;
  revision: number;
};
let editing: InspectorEdit | null = null;
let lastRemoteRevision = 0;

async function fetchState(force = false): Promise<State> {
  const headers: Record<string, string> = {};
  if (!force && etag) headers["If-None-Match"] = etag;
  const response = await fetch("/api/lyrics-state", {
    headers,
    cache: "no-store",
  });
  if (response.status === 304 && current) return current;
  if (!response.ok)
    throw new Error(`Could not load lyrics (HTTP ${response.status})`);
  const next = (await response.json()) as State;
  etag = response.headers.get("ETag");
  return next;
}

async function reload(): Promise<void> {
  try {
    const next = await fetchState(true);
    if (saveTimer !== null) window.clearTimeout(saveTimer);
    saveTimer = null;
    editing = null;
    unsaved.clear();
    conflict = false;
    installState(next, etag);
    setStatus("Reloaded");
  } catch (error) {
    setStatus(errorMessage(error), true);
  }
}

async function requestSnap(
  timeMs: number,
  mode: "nearest" | "forward" | "backward" | "steps",
  count = 1,
): Promise<number> {
  const params = new URLSearchParams({
    time_ms: String(Math.round(timeMs)),
    divisor: String(divisor),
    mode,
    count: String(count),
  });
  const response = await fetch(`/api/snap?${params}`, { cache: "no-store" });
  if (!response.ok) {
    const body = (await response.json().catch(() => ({}))) as {
      message?: string;
    };
    throw new Error(
      body.message ?? `Could not snap to the grid (HTTP ${response.status})`,
    );
  }
  const data = (await response.json()) as { time_ms: number };
  return data.time_ms;
}

function noteOverride(entry: WordEntry | null, ok: boolean): void {
  if (ok && entry?.phrase.repeat_link) {
    inspectorStatus.textContent = "Change saved for this linked repeat only.";
  }
}

function sameWord(
  fresh: State,
  id: string,
  base: Word,
  lead?: "in" | "out",
): boolean {
  const phrase = fresh.lyrics.phrases.find((item) =>
    item.words.some((word) => word.id === id),
  );
  const word = phrase?.words.find((item) => item.id === id);
  return Boolean(
    word &&
    word.text === base.text &&
    word.onset_ms === base.onset_ms &&
    word.release_ms === base.release_ms &&
    (!lead ||
      (word[`lead_${lead}_ms`] === base[`lead_${lead}_ms`] &&
        word[`lead_${lead}_beats`] === base[`lead_${lead}_beats`])),
  );
}

function blockWrites(): false {
  conflict = true;
  renderBanners();
  setStatus("Project changed. Reload to continue editing.", true);
  return false;
}

function queueWrite(
  path: string,
  method: "POST" | "PATCH" | "DELETE",
  body?: Record<string, unknown>,
  options: {
    expectedRevision?: number;
    baseRevision?: number;
    retry?: (fresh: State) => boolean;
    onSuccess?: (detail: Detail) => void;
  } = {},
): Promise<boolean> {
  const baseRevision = options.baseRevision ?? revision;
  let result = false;
  writeChain = writeChain
    .then(async () => {
      // A previous retry can bring another tab's edits into the queue.
      if (
        conflict ||
        (baseRevision < lastRemoteRevision &&
          current &&
          !options.retry?.(current))
      ) {
        blockWrites();
        return;
      }
      if (
        options.expectedRevision !== undefined &&
        options.expectedRevision !== revision
      ) {
        setStatus("The project changed. Reload before trying again.", true);
        return;
      }
      setStatus("Saving…");
      result = await sendWrite(path, method, body, options);
    })
    .catch((error: unknown) => {
      setStatus(errorMessage(error), true);
      result = false;
    });
  return writeChain.then(() => result);
}

async function sendWrite(
  path: string,
  method: "POST" | "PATCH" | "DELETE",
  body: Record<string, unknown> | undefined,
  options: {
    retry?: (fresh: State) => boolean;
    onSuccess?: (detail: Detail) => void;
  },
): Promise<boolean> {
  let expected = revision;
  for (let attempt = 0; attempt < 2; attempt++) {
    const init: RequestInit = { method, cache: "no-store" };
    let url = path;
    if (current?.history.legacy) setStatus("Preparing project history…");
    if (body !== undefined) {
      init.headers = { "Content-Type": "application/json" };
      init.body = JSON.stringify({ ...body, revision: expected });
    } else if (method === "DELETE") {
      url = `${path}?revision=${expected}`;
    }
    let response: Response;
    try {
      response = await fetch(url, init);
    } catch (error) {
      setStatus(errorMessage(error), true);
      return false;
    }
    if (response.ok) {
      const payload = (await response.json()) as WriteResponse;
      const freshEtag = response.headers.get("ETag");
      const noMove = payload.detail.moved_count === 0;
      if (
        expected !== revision ||
        payload.state.project.revision > expected + (noMove ? 0 : 1)
      )
        lastRemoteRevision = payload.state.project.revision;
      installState(payload.state, freshEtag);
      setStatus(noMove ? "No cues moved" : "Saved");
      options.onSuccess?.(payload.detail);
      return true;
    }
    const error = (await response.json().catch(() => ({}))) as {
      code?: string;
      detail?: string;
      message?: string;
    };
    if (response.status === 409 && error.code === "stale_revision") {
      if (attempt || !options.retry) return blockWrites();
      let fresh: State;
      try {
        fresh = await fetchState(true);
      } catch (fetchError) {
        blockWrites();
        setStatus(errorMessage(fetchError), true);
        return false;
      }
      if (!options.retry(fresh)) return blockWrites();
      // Inspect the peer state without replacing the inspector's draft.
      expected = fresh.project.revision;
      continue;
    }
    setStatus(
      error.message ??
        (typeof error.detail === "string"
          ? error.detail
          : `Could not save the change (HTTP ${response.status})`),
      true,
    );
    return false;
  }
  return false;
}

// Capture the cue before any pending save can refresh the inspector. A blur,
// Enter and a selection change can all flush the same input event.
for (const field of [
  textInput,
  onsetInput,
  releaseInput,
  leadInInput,
  leadOutInput,
]) {
  field.addEventListener("input", () => {
    const entry = inspectorWordId ? wordById.get(inspectorWordId) : null;
    if (
      entry &&
      (editing?.field !== field || editing.entry.word.id !== entry.word.id)
    )
      editing = { entry, field, revision };
  });
}

async function saveInspector(
  edit: InspectorEdit,
  changes: Partial<Word>,
  description: string,
  lead?: "in" | "out",
): Promise<void> {
  const base = edit.entry.word;
  inspectorStatus.textContent = "";
  const ok = await queueWrite(
    `/api/words/${base.id}`,
    "PATCH",
    { changes },
    {
      baseRevision: edit.revision,
      retry: (fresh) => sameWord(fresh, base.id, base, lead),
    },
  );
  if (!ok && conflict) {
    unsaved.set(
      `${base.id}/${edit.field.id}`,
      `${formatTime(base.onset_ms)} · ${base.text} → ${description}`,
    );
    renderBanners();
  }
  if (inspectorWordId === base.id) noteOverride(edit.entry, ok);
}

function flushText(): void {
  if (saveTimer !== null) {
    window.clearTimeout(saveTimer);
    saveTimer = null;
  }
  if (editing?.field !== textInput) return;
  const edit = editing;
  editing = null;
  const base = edit.entry.word;
  const value = textInput.value.trim();
  if (!value || value === (pendingText.get(base.id) ?? base.text)) return;
  pendingText.set(base.id, value);
  void saveInspector(edit, { text: value }, value).finally(() => {
    if (pendingText.get(base.id) === value) pendingText.delete(base.id);
  });
}

function commitTiming(): void {
  if (editing?.field !== onsetInput && editing?.field !== releaseInput) return;
  const edit = editing;
  editing = null;
  const base = edit.entry.word;
  if (!onsetInput.value.trim() || !releaseInput.value.trim()) {
    inspectorStatus.textContent = "Onset and release are required";
    return;
  }
  const onset = Number(onsetInput.value);
  const release = Number(releaseInput.value);
  if (!Number.isInteger(onset) || !Number.isInteger(release)) {
    inspectorStatus.textContent =
      "Onset and release must be whole milliseconds";
    return;
  }
  if (release <= onset) {
    inspectorStatus.textContent = "Release must follow onset";
    return;
  }
  const changes: Record<string, number> = {};
  if (onset !== base.onset_ms) changes.onset_ms = onset;
  if (release !== base.release_ms) changes.release_ms = release;
  if (!Object.keys(changes).length) return;
  void saveInspector(edit, changes, `${onset}–${release} ms`);
}

function commitLead(): void {
  if (editing?.field !== leadInInput && editing?.field !== leadOutInput) return;
  const edit = editing;
  editing = null;
  const base = edit.entry.word;
  const direction = edit.field === leadInInput ? "in" : "out";
  const value = edit.field.value.trim() || "0";
  const changes: Partial<Word> = {};
  if (leadUnitValue === "beats") {
    if (value === base[`lead_${direction}_beats`]) return;
    changes[`lead_${direction}_beats`] = value;
    changes[`lead_${direction}_ms`] = 0;
  } else {
    const ms = Number(value);
    if (!Number.isInteger(ms) || ms < 0) {
      inspectorStatus.textContent =
        "Lead values must be non-negative whole milliseconds";
      return;
    }
    if (
      ms === base[`lead_${direction}_ms`] &&
      base[`lead_${direction}_beats`] === undefined
    )
      return;
    changes[`lead_${direction}_ms`] = ms;
  }
  void saveInspector(
    edit,
    changes,
    `Lead ${direction} ${value} ${leadUnitValue}`,
    direction,
  );
}

function selectionTimes() {
  const origin = new Map<string, { onset: number; release: number }>();
  for (const id of selected) {
    const word = wordById.get(id)?.word;
    if (word)
      origin.set(id, { onset: word.onset_ms, release: word.release_ms });
  }
  return origin;
}

async function moveCues(
  origin: Map<string, { onset: number; release: number }>,
  delta: number,
  baseRevision: number,
): Promise<number | null> {
  let moved = origin.size;
  const ok = await queueWrite(
    "/api/words/move",
    "POST",
    { word_ids: [...origin.keys()], delta_ms: delta, divisor },
    {
      baseRevision,
      retry: (fresh) => {
        const words = new Map(
          fresh.lyrics.phrases.flatMap((line) =>
            line.words.map((word) => [word.id, word] as const),
          ),
        );
        return [...origin].every(([id, time]) => {
          const word = words.get(id);
          return (
            word?.onset_ms === time.onset && word.release_ms === time.release
          );
        });
      },
      onSuccess(detail) {
        if (typeof detail.moved_count === "number") moved = detail.moved_count;
      },
    },
  );
  return ok ? moved : null;
}

async function moveOnGrid(target: number | "playhead"): Promise<void> {
  const anchor = anchorEntry();
  if (!anchor) return;
  if (
    target === "playhead" &&
    (selected.size !== 1 || structuralLocked(anchor.phrase))
  )
    return;
  const origin = selectionTimes();
  const baseRevision = revision;
  try {
    const snapped =
      target === "playhead"
        ? await requestSnap(
            playing && audioReady ? audio.currentTime * 1000 : time,
            "nearest",
          )
        : await requestSnap(anchor.word.onset_ms, "steps", target);
    const delta = snapped - anchor.word.onset_ms;
    if (!delta) return;
    await moveCues(origin, delta, baseRevision);
  } catch (error) {
    setStatus(errorMessage(error), true);
  }
}

async function setEdge(edge: "onset" | "release"): Promise<void> {
  const anchor = anchorEntry();
  if (!anchor || selected.size !== 1) {
    inspectorStatus.textContent = "Select one cue";
    return;
  }
  try {
    const snapped = await requestSnap(time, "nearest");
    const changes =
      edge === "onset"
        ? snapped < anchor.word.release_ms
          ? { onset_ms: snapped }
          : null
        : snapped > anchor.word.onset_ms
          ? { release_ms: snapped }
          : null;
    if (!changes) {
      inspectorStatus.textContent =
        edge === "onset"
          ? "Onset must precede release"
          : "Release must follow onset";
      return;
    }
    inspectorStatus.textContent = "";
    const base = anchor.word;
    const ok = await queueWrite(
      `/api/words/${base.id}`,
      "PATCH",
      { changes },
      {
        retry: (fresh) => sameWord(fresh, base.id, base),
      },
    );
    noteOverride(anchor, ok);
  } catch (error) {
    setStatus(errorMessage(error), true);
  }
}

async function splitAtPlayhead(): Promise<void> {
  if (selected.size !== 1) return;
  const anchor = anchorEntry();
  if (!anchor) return;
  if (anchor.phrase.repeat_link) {
    inspectorStatus.textContent = "Unlink the repeat to split this cue";
    return;
  }
  try {
    const snapped = await requestSnap(time, "nearest");
    const split = clamp(
      snapped,
      anchor.word.onset_ms + 1,
      anchor.word.release_ms - 1,
    );
    if (split <= anchor.word.onset_ms || split >= anchor.word.release_ms) {
      inspectorStatus.textContent = "Split requires a cue at least 2 ms long";
      return;
    }
    const characters = Array.from(anchor.word.text);
    if (characters.length < 2) {
      inspectorStatus.textContent = "Split requires at least two characters";
      return;
    }
    const ratio =
      (split - anchor.word.onset_ms) /
      (anchor.word.release_ms - anchor.word.onset_ms);
    const index = clamp(
      Math.round(characters.length * ratio),
      1,
      characters.length - 1,
    );
    inspectorStatus.textContent = "";
    await queueWrite(`/api/words/${anchor.word.id}/split`, "POST", {
      split_ms: split,
      first_text: characters.slice(0, index).join(""),
      second_text: characters.slice(index).join(""),
    });
  } catch (error) {
    setStatus(errorMessage(error), true);
  }
}

mergeText.addEventListener("input", () => {
  mergeButton.disabled =
    !mergeText.value.trim() || mergeText.value.length > 1024;
});
mergeText.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.isComposing) {
    event.preventDefault();
    void mergeSelected();
  }
});
async function mergeSelected(): Promise<void> {
  const anchor = anchorEntry();
  if (!anchor || selected.size < 2 || structuralBusy || mergeButton.disabled)
    return;
  const ids = anchor.phrase.words
    .filter((w) => selected.has(w.id))
    .map((w) => w.id);
  if (ids.length !== selected.size) return;
  structuralBusy = true;
  renderInspector();
  const ok = await queueWrite(
    "/api/words/merge",
    "POST",
    { word_ids: ids, text: mergeText.value.trim() },
    { expectedRevision: revision, onSuccess: () => selectWord(ids[0]) },
  );
  structuralBusy = false;
  renderInspector();
  if (!ok) multiStatus.textContent = saveStatus.textContent;
}

async function removeSelected(): Promise<void> {
  if (structuralBusy) return;
  const entries = [...selected]
    .map((id) => wordById.get(id))
    .filter((entry): entry is WordEntry => Boolean(entry));
  if (!entries.length) return;
  if (entries.some((entry) => structuralLocked(entry.phrase))) {
    inspectorStatus.textContent = "Unlink the repeat before removing its cues";
    return;
  }
  const ids = entries.map((entry) => entry.word.id);
  structuralBusy = true;
  selected.clear();
  rangeStartId = null;
  anchorId = null;
  renderInspector();
  updateSelectionStyles();
  setStatus(`Deleting ${ids.length} cue${ids.length === 1 ? "" : "s"}…`);
  const ok = await queueWrite("/api/words/remove", "POST", { word_ids: ids });
  structuralBusy = false;
  renderInspector();
  if (!ok) setStatus("Delete failed", true);
}

function cycleDivisor(direction: number): void {
  const options = DIVISORS;
  const index = Math.max(0, (options as readonly number[]).indexOf(divisor));
  const next = options[clamp(index + direction, 0, options.length - 1)];
  if (next !== undefined) {
    divisor = next;
    snapSelect.value = String(divisor);
    syncTransportSelects();
    layout();
  }
}

function zoom(delta: number): void {
  span = zoomSpan(span, delta);
  layout();
}

function stepTime(count: number): void {
  const steps = clamp(count, -32, 32);
  if (!steps) return;
  seek(Math.round(step(time, steps, divisor, grid())), true);
}

function selectStep(direction: number, extend: boolean): void {
  if (!ordered.length) return;
  const anchor = extend ? anchorEntry() : null;
  const lane = anchor
    ? phrasesForTrack(anchor.track.id).flatMap((line) => line.words)
    : ordered.map((entry) => entry.word);
  const index = lane.findIndex((word) => word.id === anchorId);
  const word = lane[clamp(index + direction, 0, lane.length - 1)];
  if (word) selectWord(word.id, { range: extend, seek: true });
}

timeline.addEventListener("pointerdown", (event) => {
  if (event.button !== 0 || !current) return;
  const target = event.target;
  if (!(target instanceof Element)) return;
  if (target.closest("input, button, select, textarea")) return;
  timeline.focus();
  const cue = target.closest<HTMLElement>(".cue");
  const resize = target.closest<HTMLElement>("[data-resize]");
  if (cue && cue.dataset.wordId) {
    const id = cue.dataset.wordId;
    if (event.shiftKey || event.ctrlKey || event.metaKey) {
      clickWord(id, event);
      return;
    }
    const box = cue.getBoundingClientRect();
    const margin = Math.min(8, box.width / 4);
    const edge = resize?.dataset.resize;
    const kind =
      edge === "onset" || edge === "release"
        ? edge
        : event.clientX <= box.left + margin
          ? "onset"
          : event.clientX >= box.right - margin
            ? "release"
            : "move";
    if (!selected.has(id) || (kind !== "move" && selected.size > 1))
      selectWord(id);
    const origin = selectionTimes();
    timeline.setPointerCapture(event.pointerId);
    cueGesture = {
      pointer: event.pointerId,
      kind,
      startX: event.clientX,
      wordId: id,
      origin,
      moved: false,
    };
    return;
  }
  timeline.setPointerCapture(event.pointerId);
  marqueeGesture = {
    pointer: event.pointerId,
    x: event.clientX,
    y: event.clientY,
    additive: event.shiftKey || event.ctrlKey || event.metaKey,
    fromRuler: Boolean(target.closest(".ruler, .waveform")),
  };
});

timeline.addEventListener("pointermove", (event) => {
  if (cueGesture?.pointer === event.pointerId) {
    const delta = event.clientX - cueGesture.startX;
    if (Math.abs(delta) > 5) cueGesture.moved = true;
    if (!cueGesture.moved) return;
    if (cueGesture.kind === "move") {
      for (const [id] of cueGesture.origin) {
        const node = cueNodes.get(id);
        if (node) node.style.transform = `translateX(${delta.toFixed(2)}px)`;
      }
      for (const [id] of cueGesture.origin)
        cueNodes.get(id)?.classList.add("dragging");
    } else {
      const entry = wordById.get(cueGesture.wordId);
      const node = cueNodes.get(cueGesture.wordId);
      if (entry && node) {
        const scale = buildWidth / span;
        const width = (entry.word.release_ms - entry.word.onset_ms) * scale;
        const head = cueGesture.kind === "onset";
        const nextWidth = Math.max(12, width + (head ? -delta : delta));
        node.style.width = nextWidth + "px";
        if (head)
          node.style.left = entry.word.release_ms * scale - nextWidth + "px";
      }
    }
    return;
  }
  if (marqueeGesture?.pointer === event.pointerId) {
    const x = Math.min(marqueeGesture.x, event.clientX);
    const y = Math.min(marqueeGesture.y, event.clientY);
    const width = Math.abs(event.clientX - marqueeGesture.x);
    const height = Math.abs(event.clientY - marqueeGesture.y);
    marquee.hidden = false;
    marquee.style.left = `${x}px`;
    marquee.style.top = `${y}px`;
    marquee.style.width = `${width}px`;
    marquee.style.height = `${height}px`;
    return;
  }
});

timeline.addEventListener("pointerup", (event) => {
  if (cueGesture?.pointer === event.pointerId) {
    const gesture = cueGesture;
    cueGesture = null;
    for (const id of gesture.origin.keys())
      cueNodes.get(id)?.classList.remove("dragging");
    if (!gesture.moved) {
      selectWord(gesture.wordId, { seek: true });
      return;
    }
    const delta = event.clientX - gesture.startX;
    if (gesture.kind !== "move") {
      void resizeCue(gesture.wordId, gesture.kind, delta);
    } else {
      void moveSelection(gesture.origin, gesture.wordId, delta);
    }
    return;
  }
  if (marqueeGesture?.pointer === event.pointerId) {
    const gesture = marqueeGesture;
    marqueeGesture = null;
    marquee.hidden = true;
    const left = Math.min(gesture.x, event.clientX);
    const right = Math.max(gesture.x, event.clientX);
    const top = Math.min(gesture.y, event.clientY);
    const bottom = Math.max(gesture.y, event.clientY);
    const moved =
      Math.abs(event.clientX - gesture.x) > 4 ||
      Math.abs(event.clientY - gesture.y) > 4;
    if (!moved) {
      if (!gesture.additive) clearSelection();
      return;
    }
    const horizontal =
      gesture.fromRuler || Math.abs(right - left) >= Math.abs(bottom - top);
    const hits: string[] = [];
    for (const [id, node] of cueNodes) {
      const rect = node.getBoundingClientRect();
      const xHit = rect.right >= left && rect.left <= right;
      const yHit = rect.bottom >= top && rect.top <= bottom;
      if (xHit && (horizontal || yHit)) hits.push(id);
    }
    if (gesture.additive) for (const id of selected) hits.push(id);
    if (hits.length) selectWord(hits[0] ?? "", { ids: [...new Set(hits)] });
    else clearSelection();
    return;
  }
});

timeline.addEventListener("lostpointercapture", (event) => {
  if (marqueeGesture?.pointer === event.pointerId) {
    marqueeGesture = null;
    marquee.hidden = true;
  }
  if (cueGesture?.pointer === event.pointerId) {
    for (const id of cueGesture.origin.keys()) {
      const node = cueNodes.get(id);
      if (node) {
        node.style.transform = "";
        node.classList.remove("dragging");
      }
    }
    cueGesture = null;
    positionGeometry();
  }
});

function wheelTimeline(event: WheelEvent): void {
  event.preventDefault();
  const delta = wheelDelta(event);
  const mode = event.altKey ? "zoom" : event.ctrlKey ? "grid" : "seek";
  if (mode !== wheelMode) {
    wheelMode = mode;
    wheelResidual = 0;
  }
  if (mode === "zoom") {
    zoom(delta);
    return;
  }
  const wheel = wheelSteps(wheelResidual, delta);
  wheelResidual = wheel.residual;
  const steps = wheel.steps;
  if (!steps) return;
  if (mode === "grid") cycleDivisor(Math.sign(steps));
  else stepTime(steps);
}
bindWheelSeek(wheelTimeline, ".lower");

async function moveSelection(
  origin: Map<string, { onset: number; release: number }>,
  primaryId: string,
  deltaPixels: number,
): Promise<void> {
  const primary = origin.get(primaryId);
  if (!primary) return;
  const deltaMs = deltaPixels / (buildWidth / span);
  const baseRevision = revision;
  try {
    const snapped = await requestSnap(primary.onset + deltaMs, "nearest");
    const delta = snapped - primary.onset;
    const pxPerMs = buildWidth / span;
    if (!delta) {
      for (const id of origin.keys()) {
        const node = cueNodes.get(id);
        if (node) node.style.transform = "";
      }
      return;
    }
    for (const id of origin.keys()) {
      const node = cueNodes.get(id);
      if (node) node.style.transform = `translateX(${delta * pxPerMs}px)`;
    }
    const moved = await moveCues(origin, delta, baseRevision);
    if (!moved) {
      for (const id of origin.keys()) {
        const node = cueNodes.get(id);
        if (node) node.style.transform = "";
      }
    }
    noteOverride(wordById.get(primaryId) ?? null, Boolean(moved));
  } catch (error) {
    for (const id of origin.keys()) {
      const node = cueNodes.get(id);
      if (node) node.style.transform = "";
    }
    setStatus(errorMessage(error), true);
  }
}

async function resizeCue(
  wordId: string,
  edge: "onset" | "release",
  deltaPixels: number,
): Promise<void> {
  const entry = wordById.get(wordId);
  if (!entry) return;
  try {
    const field = edge === "onset" ? "onset_ms" : "release_ms";
    const snapped = await requestSnap(
      entry.word[field] + deltaPixels / (buildWidth / span),
      "nearest",
    );
    if (
      edge === "onset"
        ? snapped >= entry.word.release_ms
        : snapped <= entry.word.onset_ms
    ) {
      setStatus("Release must follow onset", true);
      positionGeometry();
      return;
    }
    if (snapped === entry.word[field]) {
      positionGeometry();
      return;
    }
    const base = entry.word;
    const ok = await queueWrite(
      `/api/words/${wordId}`,
      "PATCH",
      {
        changes: { [field]: snapped },
      },
      {
        retry: (fresh) => sameWord(fresh, wordId, base),
      },
    );
    if (!ok) positionGeometry();
    noteOverride(entry, ok);
  } catch (error) {
    positionGeometry();
    setStatus(errorMessage(error), true);
  }
}

document.addEventListener("click", (event) => {
  if (!(event.target instanceof Element)) return;
  const control = event.target.closest("button, input[type='checkbox']");
  if (
    control instanceof HTMLElement &&
    !control.closest(
      "#retime-dialog, #alignment-options, #track-actions, #tracks-dialog",
    ) &&
    event.detail > 0
  )
    control.blur();
});
document.addEventListener("keydown", (event) => {
  if (!shouldCaptureKey(event) || document.querySelector("dialog[open]"))
    return;
  const modifier = event.ctrlKey || event.metaKey;
  if (modifier && event.key.toLowerCase() === "z") {
    event.preventDefault();
    if (event.shiftKey) void queueWrite("/api/history/redo", "POST", {});
    else void queueWrite("/api/history/undo", "POST", {});
    return;
  }
  if (event.code === "ArrowLeft" || event.code === "ArrowRight") {
    event.preventDefault();
    const direction = event.code === "ArrowLeft" ? -1 : 1;
    if (modifier) void moveOnGrid(event.shiftKey ? direction * 10 : direction);
    else stepTime(event.shiftKey ? direction * 10 : direction);
    return;
  }
  if (modifier) return;
  switch (event.code) {
    case "Space":
      event.preventDefault();
      void playPause();
      break;
    case "ArrowUp":
      event.preventDefault();
      selectStep(-1, event.shiftKey);
      break;
    case "ArrowDown":
      event.preventDefault();
      selectStep(1, event.shiftKey);
      break;
    case "BracketLeft":
      event.preventDefault();
      void setEdge("onset");
      break;
    case "BracketRight":
      event.preventDefault();
      void setEdge("release");
      break;
    case "KeyS":
      event.preventDefault();
      void splitAtPlayhead();
      break;
    case "KeyM":
      event.preventDefault();
      void mergeSelected();
      break;
    case "Delete":
      event.preventDefault();
      void removeSelected();
      break;
    case "KeyP":
    case "KeyR":
    case "KeyT":
      if (!event.altKey && !event.repeat && selected.size === 1) {
        event.preventDefault();
        if (event.code === "KeyP") replayWord();
        else if (event.code === "KeyR") void reviewAndContinue();
        else void moveOnGrid("playhead");
      }
      break;
    case "KeyF":
      if (!nextFlag.hidden && !event.altKey && !event.repeat) {
        event.preventDefault();
        nextFlaggedCue();
      }
      break;
    case "KeyL":
      event.preventDefault();
      toggleLoop();
      break;
    case "Home":
      event.preventDefault();
      seek(0);
      break;
    case "End":
      event.preventDefault();
      seek(duration);
      break;
    case "Escape":
      cancelGesture();
      clearSelection();
      break;
    default:
      break;
  }
});

inspector.addEventListener("submit", (event) => {
  event.preventDefault();
});

textInput.addEventListener("compositionstart", () => {
  composing = true;
  if (saveTimer !== null) window.clearTimeout(saveTimer);
});
textInput.addEventListener("compositionend", () => {
  composing = false;
  scheduleText();
});
textInput.addEventListener("input", () => {
  if (!composing) scheduleText();
});
textInput.addEventListener("blur", () => {
  flushText();
});
textInput.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !composing) {
    event.preventDefault();
    flushText();
  }
});

function scheduleText(): void {
  if (saveTimer !== null) window.clearTimeout(saveTimer);
  saveTimer = window.setTimeout(flushText, 600);
}

onsetInput.addEventListener("change", commitTiming);
releaseInput.addEventListener("change", commitTiming);
leadInInput.addEventListener("change", commitLead);
leadOutInput.addEventListener("change", commitLead);
leadUnit.addEventListener("change", () => {
  leadUnitValue = leadUnit.value === "beats" ? "beats" : "ms";
  leadUnit.blur();
  const anchor = anchorEntry();
  if (!anchor) return;
  if (leadUnitValue === "beats") {
    const pulse = pulseAt(anchor.word.onset_ms);
    leadInInput.value =
      anchor.word.lead_in_beats ??
      (pulse ? (anchor.word.lead_in_ms / pulse).toFixed(3) : "0");
    leadOutInput.value =
      anchor.word.lead_out_beats ??
      (pulse ? (anchor.word.lead_out_ms / pulse).toFixed(3) : "0");
  } else {
    leadInInput.value = String(anchor.word.lead_in_ms);
    leadOutInput.value = String(anchor.word.lead_out_ms);
  }
});
reviewedInput.addEventListener("pointerup", () => reviewedInput.blur());
reviewedInput.addEventListener("change", () => {
  const entry = inspectorWordId ? wordById.get(inspectorWordId) : null;
  reviewedInput.blur();
  if (!entry) return;
  void queueWrite(`/api/words/${entry.word.id}`, "PATCH", {
    changes: { review_status: reviewedInput.checked ? "reviewed" : "proposed" },
  });
});

function pulseAt(timeMs: number): number {
  let active: GridSegment | undefined;
  for (const row of grid()) if (row.start <= timeMs) active = row;
  return active?.beat ?? 0;
}

groupApply.addEventListener("click", () => {
  if (!selected.size) return;
  const delta = Number(groupOffset.value);
  if (!Number.isInteger(delta) || delta === 0) {
    multiStatus.textContent = "Enter a nonzero offset in whole milliseconds";
    return;
  }
  multiStatus.textContent = "Moving…";
  void moveCues(selectionTimes(), delta, revision).then((moved) => {
    if (moved === 0) {
      multiStatus.textContent =
        "No cues moved. Try a larger offset or a finer grid.";
      groupOffset.value = String(delta);
    } else if (moved !== null) {
      multiStatus.textContent = `Moved ${moved} ${moved === 1 ? "cue" : "cues"}`;
      groupOffset.value = "0";
    } else if (multiStatus.textContent === "Moving…") {
      multiStatus.textContent = "";
    }
  });
});
groupDelete.addEventListener("click", () => void removeSelected());

const lyricEdits = bindInsert({
  state: () => current!,
  anchor: anchorEntry,
  time: () => Math.round(time),
  grid: () => divisor,
  prepare: async () => {
    stopPlayback();
    flushText();
    await writeChain;
  },
  snap: requestSnap,
  write: queueWrite,
  select: (id) => selectWord(id, { seek: true }),
});
splitButton.addEventListener("click", () => void splitAtPlayhead());
mergeButton.addEventListener("click", () => void mergeSelected());
deleteButton.addEventListener("click", () => void removeSelected());

playButton.addEventListener("click", () => void playPause());
speedSelect.addEventListener("change", () => {
  speed = Number(speedSelect.value);
  audio.playbackRate = speed;
  speedSelect.blur();
});
snapSelect.addEventListener("change", () => {
  divisor = Number(snapSelect.value);
  snapSelect.blur();
  layout();
});
volumeInput.addEventListener("input", () => {
  audio.volume = volumeInput.valueAsNumber / 100;
});
audio.volume = volumeInput.valueAsNumber / 100;
volumeInput.addEventListener("change", () => volumeInput.blur());
volumeInput.addEventListener("pointerup", () => volumeInput.blur());
undoButton.addEventListener(
  "click",
  () => void queueWrite("/api/history/undo", "POST", {}),
);
redoButton.addEventListener(
  "click",
  () => void queueWrite("/api/history/redo", "POST", {}),
);

audio.addEventListener("loadedmetadata", () => {
  audioReady = true;
  duration = computeDuration();
  if (playing) {
    try {
      audio.currentTime = time / 1000;
    } catch {
      // If the element rejects the seek, the next frame follows its current time.
    }
  }
  renderTime();
});
audio.addEventListener("error", () => {
  stopPlayback();
  audioReady = false;
  waveformError = "The browser could not decode the audio.";
  renderBanners();
});
audio.addEventListener("ended", () => {
  if (audio.ended) stopPlayback();
});

const alignmentOption = element("import-alignment", HTMLOptionElement);
const targetHint = element("import-target-hint", HTMLElement);
const trackPanel = bindTracks(
  () => current!,
  queueWrite,
  openImport,
  (id) => {
    const cues = ordered.filter((entry) => entry.track.id === id);
    if (!cues.length) return;
    const distance = (entry: WordEntry) =>
      Math.max(entry.word.onset_ms - time, time - entry.word.release_ms, 0);
    const nearest =
      cues.find(
        ({ word }) => word.onset_ms <= time && time < word.release_ms,
      ) ??
      cues.reduce((best, next) =>
        distance(next) < distance(best) ? next : best,
      );
    selectWord(nearest.word.id);
    lanes
      .querySelector<HTMLElement>(".cue.selected")
      ?.closest(".lane")
      ?.scrollIntoView({ block: "nearest" });
  },
);
const importManualFooter = element("import-manual-footer", HTMLElement);
const showAlignment = bindAlignment(
  () => {
    const rows = grid();
    return {
      revision,
      divisor,
      tempo: rows.findLast((row) => row.start <= time) ?? rows[0],
      tempoSections: rows.length,
      blocked: conflict
        ? "Reload the project before starting."
        : !current?.project.media.audio
          ? "Project audio is required."
          : !rows.length
            ? "Set the project tempo before starting."
            : "",
    };
  },
  async (job, expectedRevision) => {
    const ok = await queueWrite(
      "/api/alignment/apply",
      "POST",
      { job, track_id: importTrack.value === "new" ? null : importTrack.value },
      { expectedRevision, onSuccess: selectImportedLyrics },
    );
    if (!ok)
      throw new Error(saveStatus.textContent || "Could not add the track.");
  },
);

importButton.addEventListener("click", () => openImport());
importCancel.addEventListener("click", () => importDialog.close());
importText.addEventListener("input", updateImportCount);
importAnchorPlayhead.addEventListener("click", () => {
  importAnchor.value = String(Math.round(time));
});
for (const radio of importForm.querySelectorAll<HTMLInputElement>(
  "input[name='split-mode']",
)) {
  radio.addEventListener("change", updateImportCount);
}
importForm.addEventListener("submit", (event) => {
  event.preventDefault();
  void submitImport();
});

function openImport(trackId?: string): void {
  if (!current) return;
  importTrack.replaceChildren();
  importKind.value = "text";
  timingFile.value = "";
  timingText = "";
  timingSummary = "";
  automaticTiming = false;
  importAnchor.value = String(Math.round(time));
  syncImportKind();
  if (trackId && trackFor(trackId)) importTrack.value = trackId;
  updateTargetHint();
  openDialog(importDialog, importButton);
  importText.focus();
}

let timingText = "";
let timingSummary = "";
let automaticTiming = false;

function updateTargetHint() {
  const track = trackFor(importTrack.value);
  const notes: string[] = [];
  if ([...importTrack.options].some((option) => option.disabled))
    notes.push("Automatic timing requires an empty track.");
  if (track && !track.visible)
    notes.push(
      "This track is hidden. Use the eye beside the track name to show the imported lyrics.",
    );
  targetHint.textContent = notes.join(" ");
  targetHint.hidden = !notes.length;
}

importTrack.addEventListener("change", updateTargetHint);

function syncImportKind(): void {
  if (!current) return;
  const canAlign = current.project.auto_timing === true;
  alignmentOption.hidden = alignmentOption.disabled = !canAlign;
  if (!canAlign && importKind.value === "auto") importKind.value = "text";
  const aligning = importKind.value === "auto";
  const timing = importKind.value === "timing";
  importManualFooter.hidden = aligning;
  textOptions.hidden = timing || aligning;
  timingOptions.hidden = !timing;
  importAnchor.disabled = timing || aligning;
  if (aligning) stopPlayback();
  const emptyOnly = aligning || (timing && automaticTiming);
  const previous = importTrack.value;
  importTrack.replaceChildren();
  let preferred: string | undefined;
  let firstVisible: string | undefined;
  for (const track of current.project.tracks) {
    const filled = phrasesForTrack(track.id).length > 0;
    const option = new Option(
      track.name + (!track.visible ? " (hidden)" : ""),
      track.id,
    );
    option.disabled = emptyOnly && filled;
    if (!option.disabled && track.visible) {
      firstVisible ??= track.id;
      if (!filled) preferred ??= track.id;
    }
    importTrack.append(option);
  }
  importTrack.append(new Option("New track", "new"));
  const options = [...importTrack.options].filter((option) => !option.disabled);
  importTrack.value =
    options.find((option) => option.value === previous)?.value ??
    preferred ??
    firstVisible ??
    "new";
  updateTargetHint();
  showAlignment(aligning);
  if (aligning) return;
  importStatus.textContent = "";
  importSubmit.disabled = !importTrack.value || (timing && !timingText);
  if (!timing) updateImportCount();
  else importCount.textContent = timingSummary;
}

importKind.addEventListener("change", syncImportKind);
timingFile.addEventListener("change", async () => {
  const file = timingFile.files?.[0];
  timingText = "";
  timingSummary = "";
  automaticTiming = false;
  syncImportKind();
  if (!file) return;
  if (file.size > 1024 * 1024) {
    importStatus.textContent = "Timing file exceeds 1 MiB";
    return;
  }
  try {
    const bytes = await file.arrayBuffer();
    if (timingFile.files?.[0] !== file) return;
    const text = new TextDecoder("utf-8", {
      fatal: true,
      ignoreBOM: true,
    }).decode(bytes);
    const doc = JSON.parse(text.replace(/^\uFEFF/, "")) as {
      phrases?: unknown[][];
      alignment?: unknown;
    };
    if (
      !Array.isArray(doc?.phrases) ||
      !doc.phrases.length ||
      !doc.phrases.every((p) => Array.isArray(p) && p.length)
    )
      throw new Error();
    const count = doc.phrases.reduce((n, p) => n + p.length, 0);
    timingText = text;
    automaticTiming = Boolean(doc.alignment);
    timingSummary =
      `${doc.phrases.length} lines · ${count} cues` +
      (doc.alignment
        ? ` · Starts and ends snap to 1/${divisor}. Check the tempo and use an empty track.`
        : "");
    syncImportKind();
  } catch {
    if (timingFile.files?.[0] === file)
      importStatus.textContent = "Choose a Beatwright timing JSON file.";
  }
});

function importMode(): "whitespace" | "character" {
  const checked = importForm.querySelector<HTMLInputElement>(
    "input[name='split-mode']:checked",
  );
  return checked?.value === "character" ? "character" : "whitespace";
}

function graphemeCount(text: string): number {
  if (typeof Intl.Segmenter === "function") {
    const segmenter = new Intl.Segmenter(undefined, {
      granularity: "grapheme",
    });
    return [...segmenter.segment(text)].length;
  }
  return Array.from(text).length;
}

function updateImportCount(): void {
  const lines = importText.value.split(/\r?\n/).filter((line) => line.trim());
  const mode = importMode();
  let cues = 0;
  for (const line of lines) {
    cues +=
      mode === "character"
        ? graphemeCount(line.replace(/\s/g, ""))
        : line.trim().split(/\s+/).length;
  }
  importCount.textContent = `${lines.length} line${lines.length === 1 ? "" : "s"} · ${cues} cue${cues === 1 ? "" : "s"}`;
}

async function submitImport(): Promise<void> {
  if (!current || importKind.value === "auto") return;
  const timing = importKind.value === "timing";
  const text = timing ? timingText : importText.value;
  if (!text.trim()) {
    importStatus.textContent = "Paste at least one line";
    return;
  }
  if (new TextEncoder().encode(text).length > 1024 * 1024) {
    importStatus.textContent = "Import exceeds 1 MiB";
    return;
  }
  const anchorMs = Number(importAnchor.value);
  if (!timing && !Number.isInteger(anchorMs)) {
    importStatus.textContent = "Enter the anchor in whole milliseconds";
    return;
  }
  importSubmit.disabled = true;
  importStatus.textContent = "Importing…";
  const ok = await queueWrite(
    timing ? "/api/import-timing" : "/api/import-lyrics",
    "POST",
    timing
      ? {
          track_id: importTrack.value === "new" ? null : importTrack.value,
          divisor,
          text,
        }
      : {
          track_id: importTrack.value === "new" ? null : importTrack.value,
          text,
          anchor_ms: anchorMs,
          split_mode: importMode(),
        },
    { onSuccess: selectImportedLyrics },
  );
  importSubmit.disabled = false;
  if (ok) {
    importStatus.textContent = "";
    importDialog.close();
  } else {
    importStatus.textContent = saveStatus.textContent ?? "Import failed";
  }
}

function selectImportedLyrics(detail: Detail): void {
  const phraseIds = (detail.phrase_ids as string[] | undefined) ?? [];
  const imported = new Set(phraseIds);
  const firstFlag = ordered.find(
    (entry) => imported.has(entry.phrase.id) && flagged(entry.word),
  );
  if (firstFlag) {
    checkCue(firstFlag);
    return;
  }
  for (const phraseId of phraseIds) {
    const phrase = current?.lyrics.phrases.find((item) => item.id === phraseId);
    const word = phrase?.words[0];
    if (word && wordById.has(word.id)) {
      selectWord(word.id, { seek: true });
      return;
    }
  }
}

function openDialog(dialog: HTMLDialogElement, invoker: HTMLElement): void {
  dialog.dataset.invoker = invoker.id;
  dialog.showModal();
}
issuesButton.addEventListener("click", () =>
  openDialog(issuesDialog, issuesButton),
);
issuesClose.addEventListener("click", () => issuesDialog.close());
helpButton.addEventListener("click", () => openDialog(helpDialog, helpButton));
helpClose.addEventListener("click", () => helpDialog.close());
loopButton.addEventListener("click", toggleLoop);
for (const dialog of [importDialog, issuesDialog, helpDialog])
  dialog.addEventListener("close", () => {
    const id = dialog.dataset.invoker;
    const invoker = id ? document.getElementById(id) : null;
    (invoker ?? timeline).focus();
  });

const resizeObserver = new ResizeObserver(() => layout());
resizeObserver.observe(timeline);

window.addEventListener("pagehide", () => {
  resizeObserver.disconnect();
});
window.addEventListener("pageshow", () => {
  resizeObserver.observe(timeline);
});

async function start(): Promise<void> {
  setStatus("Loading…");
  try {
    installState(await fetchState(), etag);
    setStatus("Saved");
  } catch (error) {
    setStatus(errorMessage(error), true);
    return;
  }
  requestAnimationFrame(frame);
}

void start();
