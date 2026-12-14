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
import { bindWheelSeek, shouldCaptureKey } from "./input.js";
import { PlaybackProvider } from "./playback.js";
import { SharedSceneProvider, TimelineSceneProvider } from "./shared-scene.js";
import { renderTransport, syncTransportSelects } from "./transport.js";

import type { PreviewProvider, PreviewState, Project } from "./contracts.js";

function element<T extends HTMLElement>(id: string, type: { new (): T }): T {
  const node = document.getElementById(id);
  if (!(node instanceof type))
    throw new Error(`Missing preview control: ${id}`);
  return node;
}

const transportHost = document.getElementById("transport");
if (!(transportHost instanceof HTMLElement))
  throw new Error("Missing preview transport");
renderTransport(transportHost);

const stage = element("stage", HTMLElement);
const stageArea = element("stage-area", HTMLElement);
const fullscreenButton = element("fullscreen", HTMLButtonElement);
const audio = element("audio", HTMLAudioElement);
audio.volume = 0.5;
const seekInput = element("seek", HTMLInputElement);
const speedInput = element("speed", HTMLSelectElement);
const volumeInput = element("volume", HTMLInputElement);
const playButton = element("play", HTMLButtonElement);
const timeline = element("timeline", HTMLElement);
const tickLayer = element("ticks", HTMLElement);
const snap = element("snap", HTMLSelectElement);
const connection = element("connection", HTMLElement);
const tempoLabel = element("tempo", HTMLElement);
const projectName = element("project-name", HTMLElement);
const playerMode = element("player-mode", HTMLElement);
const durationLabel = element("duration", HTMLElement);
const timeLabel = element("time", HTMLElement);

type ReadyState = PreviewState & { project: Project };
type PlayerMode = "shared" | "timeline" | "playback";
type Gesture = "zoom" | "snap" | "seek";
type Scrub = { pointer: number; anchor: number; value: number };
const directions: Record<string, number> = {
  ArrowLeft: -1,
  ArrowDown: -1,
  ArrowRight: 1,
  ArrowUp: 1,
};

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

function newSharedCanvas() {
  const canvas = document.createElement("canvas");
  canvas.id = "shared-scene-canvas";
  canvas.hidden = true;
  canvas.style.display = "none";
  canvas.width = 0;
  canvas.height = 0;
  return canvas;
}
let sharedCanvas = newSharedCanvas();
stage.append(sharedCanvas);
const pageController = new AbortController();
let shared: PreviewProvider | null = null;
let mode: PlayerMode | null = null;
let connectionStatus = { message: "", allowFrameError: true, routine: false };
let tempo: GridSegment[] = [];
let span = 4000;
let tickCenter: number | null = null;
let scrub: Scrub | null = null;
let wheelResidual = 0;
let wheelMode: Gesture | null = null;
let displayedTime: number | null = null;
let displayedDuration: number | null = null;
let time = 0,
  playing = false,
  speed = 1,
  duration = 120000,
  previous = performance.now(),
  loading = false;
let revision: string | null = null,
  audioKey: string | null = null,
  seekEpoch = 0,
  disposed = false;

function diagnosticText(error: PreviewState["errors"][string]): string {
  const location = [error.scene_file, error.line].filter(Boolean).join(":");
  return location ? `${location}: ${error.message}` : error.message;
}

let stateTag: string | null = null;

async function fetchState(): Promise<PreviewState | null> {
  const fields = [
    "revision",
    "scenes",
    "shared_engine",
    "errors",
    "build",
    "playback",
    "timeline",
    "project.name",
    "project.canvas",
    "project.tempo_map",
    "project.media.audio_path",
  ].join(",");
  const url = `/api/preview-state?fields=${fields}`;
  const headers: Record<string, string> = stateTag
    ? { "If-None-Match": stateTag }
    : {};
  const response = await fetch(url, { cache: "no-store", headers });
  if (response.status === 304) return null;
  if (!response.ok) throw new Error(`${url}: ${response.status}`);
  stateTag = response.headers?.get?.("ETag") ?? null;
  return response.json();
}
function pause() {
  playing = false;
  audio.pause();
  playButton.textContent = "▶";
  playButton.setAttribute("aria-label", "Play");
}
function updateConnection() {
  const error = connectionStatus.allowFrameError ? shared?.frameError : null;
  const text = error
    ? `Frame failed: ${error.message} · showing last good frame`
    : connectionStatus.message;
  if (connection.textContent !== text) connection.textContent = text;
  connection.hidden = connectionStatus.routine && !error;
}
function setConnectionStatus(
  message: string,
  allowFrameError = false,
  routine = false,
) {
  connectionStatus = { message, allowFrameError, routine };
  updateConnection();
}
async function play() {
  if (playing) return pause();
  try {
    const media = audio;
    if (media.src) await media.play();
    playing = true;
    previous = performance.now();
    playButton.textContent = "⏸";
    playButton.setAttribute("aria-label", "Pause");
  } catch (error) {
    setConnectionStatus(errorMessage(error));
    pause();
  }
}
function render(seek = false) {
  if (mode)
    shared?.render(time, {
      seek,
      onError: updateConnection,
      onRecovery: updateConnection,
    });
}
function seek(value: number) {
  seekEpoch++;
  time = Math.max(0, Math.min(duration, value));
  const media = audio;
  if (media.src) media.currentTime = time / 1000;
  render(true);
}
function updateBeatGrid(clock: number) {
  if (tickCenter === null || Math.abs(clock - tickCenter) >= span / 4) {
    tickCenter = clock;
    const divisor = Number(snap.value);
    const nodes = [];
    for (const [index, row] of tempo.entries()) {
      for (const { position, kind } of ticks(row, tempo[index + 1]?.start, {
        from: clock - span,
        to: clock + span,
        divisor,
        stride: row.beat / divisor < span / 180 ? divisor : 1,
        limit: 420 - nodes.length,
        allowNegative: index === 0,
      })) {
        const node = document.createElement("div");
        node.className = `tick ${kind}`;
        node.style.left = `${50 + ((position - clock) / span) * 100}%`;
        if (
          kind === "bar" &&
          row.beat * row.beatsPerBar >= span / 14 &&
          position >= Math.min(0, row.start)
        ) {
          const label = document.createElement("span");
          label.className = "tick-label";
          label.textContent = formatTenths(position);
          node.append(label);
        }
        nodes.push(node);
      }
    }
    tickLayer.replaceChildren(...nodes);
  }
  tickLayer.style.transform = `translateX(${((tickCenter - clock) / span) * 100}%)`;
}
function scrubPosition(event: PointerEvent) {
  const bounds = timeline.getBoundingClientRect();
  return Math.max(
    0,
    Math.min(
      duration,
      (scrub?.anchor ?? time) +
        ((event.clientX - bounds.left) / bounds.width - 0.5) * span,
    ),
  );
}
timeline.addEventListener("pointerdown", (event) => {
  if (scrub || event.button !== 0) return;
  timeline.focus();
  timeline.setPointerCapture(event.pointerId);
  scrub = { pointer: event.pointerId, anchor: time, value: time };
  scrub.value = scrubPosition(event);
});
timeline.addEventListener("pointermove", (event) => {
  if (scrub?.pointer === event.pointerId) scrub.value = scrubPosition(event);
});
timeline.addEventListener("pointerup", (event) => {
  if (scrub?.pointer !== event.pointerId) return;
  const target = scrubPosition(event);
  scrub = null;
  seek(target);
});
timeline.addEventListener("lostpointercapture", (event) => {
  if (scrub?.pointer === event.pointerId) scrub = null;
});
function wheelTimeline(event: WheelEvent): void {
  event.preventDefault();
  const delta = wheelDelta(event);
  const mode = event.altKey ? "zoom" : event.ctrlKey ? "snap" : "seek";
  if (mode !== wheelMode) {
    wheelMode = mode;
    wheelResidual = 0;
  }
  if (event.altKey) {
    span = zoomSpan(span, delta);
    tickCenter = null;
    return;
  }
  const wheel = wheelSteps(wheelResidual, delta);
  wheelResidual = wheel.residual;
  const steps = wheel.steps;
  if (!steps) return;
  if (mode === "snap") {
    snap.selectedIndex = Math.max(
      0,
      Math.min(snap.options.length - 1, snap.selectedIndex + Math.sign(steps)),
    );
    syncTransportSelects();
    tickCenter = null;
  } else
    seek(
      step(time, Math.max(-32, Math.min(32, steps)), Number(snap.value), tempo),
    );
}
bindWheelSeek(wheelTimeline);

snap.addEventListener("change", () => {
  tickCenter = null;
  wheelResidual = 0;
  snap.blur();
});
playButton.addEventListener("click", play);
seekInput.addEventListener("input", () => seek(seekInput.valueAsNumber));
seekInput.addEventListener("pointerup", () => seekInput.blur());
seekInput.addEventListener("change", () => seekInput.blur());
speedInput.addEventListener("change", () => {
  speed = Number(speedInput.value);
  audio.playbackRate = speed;
  speedInput.blur();
});
volumeInput.addEventListener("input", () => {
  audio.volume = volumeInput.valueAsNumber / 100;
});
audio.volume = volumeInput.valueAsNumber / 100;

async function toggleFullscreen() {
  try {
    if (document.fullscreenElement) await document.exitFullscreen();
    else await stageArea.requestFullscreen();
  } catch (error) {
    setConnectionStatus(errorMessage(error));
  }
}
fullscreenButton.addEventListener("click", toggleFullscreen);
document.addEventListener("fullscreenchange", () => {
  const active = document.fullscreenElement === stageArea;
  fullscreenButton.textContent = active ? "Exit fullscreen" : "Fullscreen";
  fullscreenButton.setAttribute(
    "aria-label",
    active ? "Exit fullscreen" : "Enter fullscreen",
  );
});
document.addEventListener("click", (event) => {
  if (!(event.target instanceof Element)) return;
  const button = event.target.closest("button");
  if (button instanceof HTMLElement) button.blur();
});

volumeInput.addEventListener("change", () => volumeInput.blur());
audio.addEventListener("ended", pause);
audio.addEventListener("loadedmetadata", () => {
  if (Number.isFinite(audio.duration))
    duration = Math.max(duration, audio.duration * 1000);
  if (audio.src) audio.currentTime = Math.min(time / 1000, audio.duration || 0);
});
document.addEventListener("keydown", (event) => {
  if (event.metaKey || event.ctrlKey || event.altKey) return;
  if (!shouldCaptureKey(event)) return;
  if (event.key.toLowerCase() === "f") {
    event.preventDefault();
    void toggleFullscreen();
    return;
  }
  const direction = directions[event.key];
  if (direction) {
    event.preventDefault();
    seek(step(time, direction, Number(snap.value), tempo));
    return;
  }
  if (event.key === "Home" || event.key === "End") {
    event.preventDefault();
    seek(event.key === "Home" ? 0 : duration);
    return;
  }
  if (event.code === "Space") {
    event.preventDefault();
    play();
  }
});
function installAudio(data: ReadyState, identity: string) {
  tempo = segments(data.project.tempo_map);
  tickCenter = null;
  const first = tempo[0];
  if (first) {
    tempoLabel.textContent = `${Math.round(60000 / first.quarter)} BPM · ${first.numerator}/${first.denominator}`;
    tempoLabel.hidden = false;
  } else {
    tempoLabel.hidden = true;
  }
  const path = data.project.media.audio_path;
  const key = path ? `${path}|${identity}` : null;
  if (audioKey !== key) {
    audioKey = key;
    if (path)
      audio.src = `/api/media/audio${data.build?.id ? `?build=${encodeURIComponent(data.build.id)}` : ""}`;
    else audio.removeAttribute("src");
    audio.load();
  }
  const canvas = data.project.canvas || { width: 960, height: 540 };
  if (!shared?.raster)
    stage.style.setProperty(
      "--stage-ratio",
      String(canvas.width / canvas.height),
    );
  projectName.textContent = data.project.name;
}
function setMode(value: PlayerMode) {
  mode = value;
  playerMode.textContent =
    value === "playback"
      ? "playback track"
      : value === "timeline"
        ? "timeline inspection"
        : "scene";
  sharedCanvas.hidden = false;
  sharedCanvas.style.display = "block";
}

function readGrid() {
  const { width, height } = stage.getBoundingClientRect();
  return { cssWidth: width, cssHeight: height, dpr: window.devicePixelRatio };
}

function replaceSharedCanvas(
  canvas: HTMLCanvasElement,
  previous: HTMLCanvasElement,
) {
  if (previous !== sharedCanvas)
    throw new Error("Shared preview surface changed before publication");
  previous.replaceWith(canvas);
  sharedCanvas = canvas;
}

let retryAt = 0;
let failures = 0;

async function refresh() {
  if (loading || disposed || Date.now() < retryAt) return;
  loading = true;
  let attemptedBuild: string | null = null;
  let candidate: PreviewProvider | null = null;
  try {
    const data = await fetchState();
    if (data === null) return;
    failures = 0;
    retryAt = 0;
    const build = data.build;
    attemptedBuild = build?.id || null;
    if (!data.project) {
      const preparing =
        build?.kind === "timeline"
          ? "Verifying timeline…"
          : "Compiling scenes…";
      const errors = Object.values(data.errors || {})
        .map(diagnosticText)
        .join(" · ");
      setConnectionStatus(
        errors ||
          (build?.building ? preparing : "Waiting for a successful build"),
      );
      return;
    }
    const identity = build?.id;
    const changed = revision !== identity;
    if (!identity) throw new Error("The preview has no compiled scene set");
    const ready = { ...data, project: data.project };
    if (changed) {
      const initialSeek = seekEpoch;
      const base = {
        buildId: identity,
        time,
        canvas: newSharedCanvas(),
        signal: pageController.signal,
      };
      if (data.playback)
        candidate = await PlaybackProvider.prepare({
          ...base,
          kind: "playback",
          playback: data.playback,
        });
      else if (data.timeline)
        candidate = await TimelineSceneProvider.prepare({
          ...base,
          kind: "timeline",
          timeline: data.timeline,
        });
      else
        candidate = await SharedSceneProvider.prepare({
          ...base,
          kind: "shared",
          descriptors: data.scenes,
          sharedEngine: data.shared_engine,
          readGrid,
          replaceCanvas: replaceSharedCanvas,
        });
      if (disposed) throw new Error("Preview page closed");
      if (seekEpoch !== initialSeek) {
        let sampledSeek;
        do {
          sampledSeek = seekEpoch;
          candidate.lastFrame = await candidate.sample(time);
          if (disposed) throw new Error("Preview page closed");
        } while (seekEpoch !== sampledSeek);
      }
      const previousShared = shared;
      const installed = candidate;
      installed.paint();
      replaceSharedCanvas(installed.canvas, sharedCanvas);
      const resume = playing;
      pause();
      shared = installed;
      candidate = null;
      setMode(
        data.playback ? "playback" : data.timeline ? "timeline" : "shared",
      );
      previousShared?.close();
      revision = identity;
      installAudio(ready, identity);
      duration = Math.max(
        1000,
        ...installed.intervals().map((item) => item.end_ms),
        Number.isFinite(audio.duration) ? audio.duration * 1000 : 0,
      );
      if (resume) await play();
    }
    if (build?.building)
      setConnectionStatus("Showing the previous build while scenes compile");
    else if (Object.keys(data.errors || {}).length) {
      const error = Object.values(data.errors)[0];
      const detail = diagnosticText(error);
      setConnectionStatus(`Showing previous build. ${detail}`);
    } else
      setConnectionStatus(
        data.playback
          ? "Playing the playback track"
          : data.timeline
            ? data.timeline.kind === "connected_paths"
              ? "Connected paths render on demand. Export a video for full-speed playback."
              : "Showing exact timeline frames. Build a playback track for smooth playback."
            : "Watching Python scenes for changes",
        true,
        true,
      );
  } catch (error) {
    failures += 1;
    retryAt = Date.now() + Math.min(1000 * 2 ** failures, 30000);
    const shown = revision == null ? "none" : String(revision).slice(0, 12);
    const attempted =
      attemptedBuild == null ? "unknown" : String(attemptedBuild).slice(0, 12);
    setConnectionStatus(
      `Preview build ${attempted} failed. ${errorMessage(error)}. Active build: ${shown}. Retrying…`,
    );
  } finally {
    candidate?.close();
    loading = false;
  }
}
function frame(now: number) {
  if (playing) {
    const media = audio;
    time = media.src
      ? media.currentTime * 1000
      : time + (now - previous) * speed;
    if (time >= duration) {
      time = duration;
      pause();
    }
  }
  previous = now;
  render();
  const displayTime = Math.round(scrub?.value ?? time);
  const clockChanged = displayedTime !== displayTime;
  if (displayedDuration !== duration) {
    displayedDuration = duration;
    seekInput.max = String(duration);
    durationLabel.textContent = `/ ${formatSeconds(duration)}`;
    timeline.setAttribute("aria-valuemax", String(Math.round(duration)));
  }
  if (clockChanged) {
    displayedTime = displayTime;
    const label = formatTime(displayTime);
    seekInput.value = String(displayTime);
    seekInput.setAttribute("aria-valuetext", label);
    timeLabel.textContent = label;
    timeline.setAttribute("aria-valuenow", String(displayTime));
    timeline.setAttribute("aria-valuetext", label);
  }
  if (clockChanged || tickCenter === null) updateBeatGrid(displayTime);
  requestAnimationFrame(frame);
}
window.addEventListener("pagehide", () => {
  disposed = true;
  pageController.abort();
  shared?.close();
});
refresh();
setInterval(refresh, 1000);
requestAnimationFrame(frame);
