import { renderTransport } from "./transport.js";

const transportHost = document.getElementById("transport");
if (!(transportHost instanceof HTMLElement))
  throw new Error("Missing lyric editor transport");
renderTransport(transportHost, {
  loop: true,
  hint: "Alt+wheel zoom · Ctrl+wheel grid",
});

export function element<T extends HTMLElement>(
  id: string,
  type: { new (): T },
): T {
  const node = document.getElementById(id);
  if (!(node instanceof type))
    throw new Error(`Missing lyric editor control: ${id}`);
  return node;
}

export const projectName = element("project-name", HTMLElement);
export const saveStatus = element("save-status", HTMLElement);
export const saveAnnouncer = element("save-announcer", HTMLElement);
export const timelineBadge = element("timeline-badge", HTMLElement);
export const issuesButton = element("issues-button", HTMLButtonElement);
export const issueCount = element("issue-count", HTMLElement);
export const undoButton = element("undo", HTMLButtonElement);
export const redoButton = element("redo", HTMLButtonElement);
export const undoCount = element("undo-count", HTMLElement);
export const redoCount = element("redo-count", HTMLElement);
export const helpButton = element("help-button", HTMLButtonElement);
export const wordHere = element("word-here", HTMLButtonElement);
export const hearWord = element("hear-word", HTMLButtonElement);
export const retimeLines = element("retime-lines", HTMLButtonElement);
export const nextFlag = element("next-flag", HTMLButtonElement);
export const reviewReason = element("review-reason", HTMLElement);
export const importKind = element("import-kind", HTMLSelectElement);
export const textOptions = element("text-options", HTMLElement);
export const timingOptions = element("timing-options", HTMLElement);
export const timingFile = element("timing-file", HTMLInputElement);
export const importButton = element("import-button", HTMLButtonElement);
export const banners = element("banners", HTMLElement);

export const stagePanel = element("stage", HTMLElement);
export const stage = element("stage-rows", HTMLElement);
export const stageHint = element("stage-hint", HTMLElement);
export const timeline = element("timeline", HTMLElement);
export const selectionAnnouncer = element("selection-announcer", HTMLElement);
export const timelineContent = element("timeline-content", HTMLElement);
export const ruler = element("ruler", HTMLElement);
export const waveform = element("waveform", HTMLCanvasElement);
export const waveformStatus = element("waveform-status", HTMLElement);
export const lanes = element("lanes", HTMLElement);
export const marquee = element("marquee", HTMLElement);
export const playButton = element("play", HTMLButtonElement);
export const timeLabel = element("time", HTMLElement);
export const timeAnnouncer = element("time-announcer", HTMLElement);
export const durationLabel = element("duration", HTMLElement);
export const speedSelect = element("speed", HTMLSelectElement);
export const snapSelect = element("snap", HTMLSelectElement);
export const loopButton = element("loop", HTMLButtonElement);
export const volumeInput = element("volume", HTMLInputElement);
export const audio = element("audio", HTMLAudioElement);

export const inspector = element("inspector", HTMLFormElement);
export const inspectorEmpty = element("inspector-empty", HTMLElement);
export const reviewToggle = element("review-toggle", HTMLElement);
export const lineCount = element("line-count", HTMLElement);
export const inspectorBody = element("inspector-body", HTMLElement);
export const inspectorTrack = element("inspector-track", HTMLElement);
export const textInput = element("word-text", HTMLInputElement);
export const onsetInput = element("word-onset", HTMLInputElement);
export const releaseInput = element("word-release", HTMLInputElement);
export const leadInInput = element("lead-in", HTMLInputElement);
export const leadOutInput = element("lead-out", HTMLInputElement);
export const leadUnit = element("lead-unit", HTMLSelectElement);
export const reviewedInput = element("word-reviewed", HTMLInputElement);
export const mergeText = element("merge-text", HTMLInputElement);
export const multiRange = element("multi-range", HTMLElement);
export const addButton = element("cue-add", HTMLButtonElement);
export const splitButton = element("split", HTMLButtonElement);
export const mergeButton = element("merge", HTMLButtonElement);
export const deleteButton = element("delete", HTMLButtonElement);
export const inspectorStatus = element("inspector-status", HTMLElement);
export const multiPanel = element("multi-panel", HTMLElement);
export const multiCount = element("multi-count", HTMLElement);
export const groupOffset = element("group-offset", HTMLInputElement);
export const groupApply = element("group-apply", HTMLButtonElement);
export const groupDelete = element("group-delete", HTMLButtonElement);
export const multiStatus = element("multi-status", HTMLElement);
export const lineList = element("line-list", HTMLElement);

export const importDialog = element("import-dialog", HTMLDialogElement);
export const importForm = element("import-form", HTMLFormElement);
export const importTrack = element("import-track", HTMLSelectElement);
export const importAnchor = element("import-anchor", HTMLInputElement);
export const importAnchorPlayhead = element(
  "import-anchor-playhead",
  HTMLButtonElement,
);
export const importText = element("import-text", HTMLTextAreaElement);
export const importCount = element("import-count", HTMLElement);
export const importStatus = element("import-status", HTMLElement);
export const importCancel = element("import-cancel", HTMLButtonElement);
export const importSubmit = element("import-submit", HTMLButtonElement);

export const issuesDialog = element("issues-dialog", HTMLDialogElement);
export const issuesList = element("issues-list", HTMLElement);
export const issuesClose = element("issues-close", HTMLButtonElement);
export const helpDialog = element("help-dialog", HTMLDialogElement);
export const helpClose = element("help-close", HTMLButtonElement);
