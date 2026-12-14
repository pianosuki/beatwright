import { spawn } from "node:child_process";
import { once } from "node:events";
import { existsSync } from "node:fs";
import net from "node:net";
import { resolve } from "node:path";
import { setTimeout as delay } from "node:timers/promises";
import { chromium } from "playwright";

const [project, startArg = "250", screenshot, ...options] =
  process.argv.slice(2);
const seekTime = Number(startArg);
if (!project || !Number.isFinite(seekTime) || seekTime < 0) {
  throw new Error(
    "Usage: node tools/bench-preview.mjs PROJECT [SEEK_MS] [SCREENSHOT] [PREVIEW OPTIONS...]",
  );
}

const port = await new Promise((resolvePort, reject) => {
  const socket = net.createServer();
  socket.once("error", reject);
  socket.listen(0, "127.0.0.1", () => {
    const port = socket.address().port;
    socket.close((error) => (error ? reject(error) : resolvePort(port)));
  });
});
const url = `http://127.0.0.1:${port}`;
const python = process.env.BEATWRIGHT_PYTHON || resolve(".venv/bin/python");
const server = spawn(python, [
  "-I",
  "-m",
  "beatwright.cli",
  "preview",
  resolve(project),
  "--port",
  String(port),
  ...options,
]);
let diagnostics = "";
server.stderr.on("data", (data) => (diagnostics += String(data)));
let browser;
try {
  const started = performance.now();
  for (;;) {
    const ready = await fetch(url).then(
      (result) => result.ok,
      () => false,
    );
    if (ready) break;
    if (server.exitCode !== null || performance.now() - started > 15000)
      throw new Error(diagnostics || "Preview server did not start");
    await delay(100);
  }
  browser = await chromium.launch({
    headless: process.env.BEATWRIGHT_BENCH_HEADED !== "1",
    executablePath:
      process.env.BEATWRIGHT_CHROMIUM ||
      (existsSync("/usr/bin/chromium") ? "/usr/bin/chromium" : undefined),
    chromiumSandbox: !process.env.CI,
    args: ["--mute-audio"],
  });
  const page = await browser.newPage({
    viewport: { width: 994, height: 850 },
    deviceScaleFactor: 1,
  });
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await page.addInitScript(() => {
    window.workerSamples = [];
    const send = Worker.prototype.postMessage;
    const observations = new WeakMap();
    Worker.prototype.postMessage = function (message, ...args) {
      if (!observations.has(this)) {
        const pending = new Map();
        observations.set(this, pending);
        this.addEventListener("message", ({ data }) => {
          const start = pending.get(data?.id);
          if (start && data.type === "response") {
            pending.delete(data.id);
            window.workerSamples.push({
              callMs: data.diagnostics?.workerCallMs,
              roundTripMs: performance.now() - start,
            });
          }
        });
      }
      if (message?.op === "sample")
        observations.get(this).set(message.id, performance.now());
      return send.call(this, message, ...args);
    };
  });
  await page.goto(url);
  await page.waitForFunction(
    () => {
      const canvas = document.querySelector("#shared-scene-canvas");
      const proxy = document.querySelector("#stage video");
      return Boolean(canvas?.dataset.frameTimeMs || proxy?.readyState >= 2);
    },
    null,
    { timeout: 180000 },
  );
  const loadMs = performance.now() - started;
  const kind = (await page.locator("#stage video").count()) ? "proxy" : "live";
  const stage = page.locator(
    kind === "proxy" ? "#stage video" : "#shared-scene-canvas",
  );
  const offsetMs = Number(await page.locator("#seek").getAttribute("min"));
  await page.evaluate(() => performance.clearResourceTimings());
  const coldSeek = performance.now();
  await page.locator("#seek").evaluate((range, target) => {
    range.value = String(target);
    range.dispatchEvent(new Event("input", { bubbles: true }));
  }, seekTime);
  await page.waitForFunction(
    ({ target, kind, offsetMs }) => {
      if (kind === "proxy") {
        const video = document.querySelector("#stage video");
        return (
          !video.seeking &&
          Math.abs(offsetMs + video.currentTime * 1000 - target) < 50
        );
      }
      const canvas = document.querySelector("#shared-scene-canvas");
      return Math.abs(Number(canvas.dataset.frameTimeMs) - target) < 0.01;
    },
    { target: seekTime, kind, offsetMs },
    { timeout: 10000 },
  );
  const coldSeekMs = performance.now() - coldSeek;
  const seekResources = await page.evaluate(() => {
    const requests = performance
      .getEntriesByType("resource")
      .filter(
        (entry) =>
          entry.name.includes("/api/assets/") ||
          entry.name.includes("/api/playback/"),
      );
    return {
      requests: requests.length,
      bytes: requests.reduce(
        (total, entry) => total + entry.encodedBodySize,
        0,
      ),
      spanMs: requests.length
        ? Math.max(...requests.map((entry) => entry.responseEnd)) -
          Math.min(...requests.map((entry) => entry.startTime))
        : 0,
    };
  });
  if (screenshot) await page.screenshot({ path: resolve(screenshot) });

  await page.getByRole("button", { name: "Play", exact: true }).click();
  const sample = await page.evaluate(
    async ({ duration, kind }) => {
      const canvas = document.querySelector("#shared-scene-canvas");
      const media = document.querySelector(
        kind === "proxy" ? "#stage video" : "#audio",
      );
      const frames = [];
      const lags = [];
      let lastTime;
      let proxyTime;
      const start = performance.now();
      const hasMedia = Boolean(media.getAttribute("src"));
      const firstAudio = media.currentTime;
      let rafCount = 0;
      const distinctAudio = new Set();
      const pathSamples = new Set();
      window.workerSamples.length = 0;
      let proxyCallback;
      if (kind === "proxy") {
        const onVideoFrame = (_now, metadata) => {
          proxyTime = metadata.mediaTime * 1000;
          proxyCallback = media.requestVideoFrameCallback(onVideoFrame);
        };
        proxyCallback = media.requestVideoFrameCallback(onVideoFrame);
      }
      await new Promise((finish) => {
        const tick = (now) => {
          rafCount++;
          distinctAudio.add(media.currentTime);
          if (canvas?.dataset.pathSampleMs)
            pathSamples.add(canvas.dataset.pathSampleMs);
          const time =
            kind === "proxy"
              ? proxyTime
              : Number(
                  canvas.dataset.playbackSampleMs ??
                    canvas.dataset.pathSampleMs ??
                    canvas.dataset.frameTimeMs,
                );
          if (Number.isFinite(time)) {
            if (time !== lastTime) {
              lastTime = time;
              frames.push(now);
            }
            if (hasMedia) lags.push(Math.abs(media.currentTime * 1000 - time));
          }
          if (now - start >= duration) finish();
          else requestAnimationFrame(tick);
        };
        requestAnimationFrame(tick);
      });
      if (proxyCallback !== undefined)
        media.cancelVideoFrameCallback(proxyCallback);
      const end = performance.now();
      const elapsed = end - start;
      const times = [start, ...frames, end];
      const gaps = times.slice(1).map((value, index) => value - times[index]);
      lags.sort((a, b) => a - b);
      const p95 = (values) => {
        const ordered = values.filter(Number.isFinite).sort((a, b) => a - b);
        return ordered[Math.ceil(ordered.length * 0.95) - 1] ?? null;
      };
      return {
        elapsedMs: elapsed,
        rafCount,
        distinctAudioClocks: distinctAudio.size,
        ...(pathSamples.size
          ? {
              distinctPathSamples: pathSamples.size,
              sourceFps: (pathSamples.size * 1000) / elapsed,
            }
          : {}),
        workerCalls: window.workerSamples.length,
        workerCallP95Ms: p95(window.workerSamples.map((item) => item.callMs)),
        workerRoundTripP95Ms: p95(
          window.workerSamples.map((item) => item.roundTripMs),
        ),
        audioAdvanceMs: hasMedia
          ? (media.currentTime - firstAudio) * 1000
          : null,
        paintedFrames: frames.length,
        paintedFps: (frames.length * 1000) / elapsed,
        p95AudioVisualDriftMs: lags[Math.ceil(lags.length * 0.95) - 1] ?? null,
        longestFrameGapMs: gaps.length ? Math.max(...gaps) : null,
        canvas: canvas ? [canvas.width, canvas.height] : null,
        devicePixelRatio,
      };
    },
    { duration: 5000, kind },
  );
  const state = await (await fetch(url + "/api/preview-state")).json();
  const renderer = await page.evaluate(() => {
    const gl = document
      .querySelector("#shared-scene-canvas")
      ?.getContext("webgl2");
    const info = gl?.getExtension("WEBGL_debug_renderer_info");
    return info ? gl.getParameter(info.UNMASKED_RENDERER_WEBGL) : null;
  });
  console.log(
    JSON.stringify(
      {
        mode: kind,
        provider: state.build.kind,
        player: await page.locator("#player-mode").textContent(),
        renderer,
        headed: process.env.BEATWRIGHT_BENCH_HEADED === "1",
        browser: await browser.version(),
        viewport: page.viewportSize(),
        stage: await stage.boundingBox(),
        generation: state.build.id,
        seekTime,
        loadMs,
        coldSeekMs,
        seekResources,
        ...sample,
        errors,
      },
      null,
      2,
    ),
  );
} finally {
  await browser?.close();
  if (server.exitCode === null && server.signalCode === null) {
    server.kill("SIGTERM");
    await once(server, "exit");
  }
}
