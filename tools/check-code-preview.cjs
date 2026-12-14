/* Test the captured-code preview in a browser without loading user projects. */
const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const { existsSync } = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const net = require("node:net");
const { spawn } = require("node:child_process");
const { chromium } = require("playwright");
const { source: axe } = require("axe-core");
const root = path.resolve(__dirname, "..");
const python =
  process.env.BEATWRIGHT_PYTHON || path.join(root, ".venv/bin/python");
function command(args) {
  return new Promise((resolve, reject) => {
    const child = spawn(python, ["-I", ...args], { cwd: os.tmpdir() });
    let output = "";
    child.stdout.on("data", (data) => (output += data));
    child.stderr.on("data", (data) => (output += data));
    child.on("error", reject);
    child.on("exit", (code) =>
      code ? reject(new Error(output)) : resolve(output),
    );
  });
}
async function port() {
  const socket = net.createServer();
  await new Promise((resolve) => socket.listen(0, "127.0.0.1", resolve));
  const value = socket.address().port;
  await new Promise((resolve) => socket.close(resolve));
  return value;
}
async function checkPlayback(page) {
  const result = await page.evaluate(async () => {
    const { PlaybackProvider } = await import("/preview/playback.js");
    const rows = [
      { asset: 0, opacity: 0.5, color: [255, 0, 0, 255] },
      { asset: 0, opacity: 1, color: [0, 255, 0, 128] },
      { asset: 1, opacity: 0.5, color: [255, 255, 255, 255] },
      { asset: 0, opacity: 0.5, color: [0, 0, 0, 255] },
    ];
    const payload = new ArrayBuffer(28 + rows.length * 42);
    const view = new DataView(payload);
    view.setUint32(0, 0x42575042); // BWPB
    view.setUint16(4, 1, true);
    view.setUint16(10, 30, true);
    view.setUint16(12, 2, true);
    view.setUint32(14, rows.length, true);
    view.setUint16(18, 2, true);
    view.setUint16(22, 1, true);
    view.setUint16(24, rows.length, true);
    rows.forEach(({ asset, opacity, color }, index) => {
      const offset = 26 + index * 42;
      view.setUint16(offset, asset, true);
      const values = [1, 0, 0, 1, 4, 4, 4, 4, opacity];
      values.forEach((value, slot) =>
        view.setFloat32(offset + 2 + slot * 4, value, true),
      );
      new Uint8Array(payload, offset + 38, 4).set(color);
    });

    const assets = await Promise.all(
      ["white", "blue"].map(async (color) => {
        const texture = new OffscreenCanvas(1, 1);
        const context = texture.getContext("2d");
        context.fillStyle = color;
        context.fillRect(0, 0, 1, 1);
        return texture.convertToBlob();
      }),
    );
    const manifest = "/api/playback/batch-test-manifest";
    const files = Array.from({ length: 4 }, (_, index) => `batch-${index}.bin`);
    const pageUrls = files.map((file) => `/api/playback/${file}`);
    const pageRequests = [];
    const fetch = window.fetch;
    const create = window.createImageBitmap;
    const bitmaps = [];
    window.createImageBitmap = async (...args) => {
      const bitmap = await create(...args);
      bitmaps.push(bitmap);
      return bitmap;
    };
    window.fetch = async (url, options) => {
      if (url === manifest)
        return Response.json({
          schema: "beatwright.playback.v1",
          canvas: [8, 8],
          duration_ms: 8000,
          page_seconds: 2,
          assets: [{ digest: "batch-white" }, { digest: "batch-blue" }],
          pages: files.map((file) => ({ file })),
        });
      const index = pageUrls.indexOf(url);
      if (index !== -1) {
        pageRequests.push(index);
        const data = payload.slice(0);
        new DataView(data).setUint32(6, index * 2000, true);
        return { ok: true, arrayBuffer: async () => data };
      }
      if (url === "/api/playback/images/batch-white,batch-blue")
        return new Response(new Blob(assets), {
          headers: {
            "X-Image-Sizes": assets.map((blob) => blob.size).join(","),
          },
        });
      if (url === "/api/assets/batch-white") return new Response(assets[0]);
      if (url === "/api/assets/batch-blue") return new Response(assets[1]);
      return fetch(url, options);
    };
    const controller = new AbortController();
    try {
      const canvas = document.createElement("canvas");
      const provider = await PlaybackProvider.prepare({
        kind: "playback",
        playback: { manifest },
        canvas,
        signal: controller.signal,
        time: 0,
      });
      const gl = canvas.getContext("webgl2");
      const draws = [];
      const draw = gl.drawArraysInstanced.bind(gl);
      gl.drawArraysInstanced = (mode, first, vertices, count) => {
        draws.push(count);
        draw(mode, first, vertices, count);
      };
      const pixel = (x, y) => {
        const rgba = new Uint8Array(4);
        gl.readPixels(x, y, 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, rgba);
        return Array.from(rgba);
      };
      provider.paint();
      const center = pixel(4, 4);
      const corner = pixel(0, 0);
      const runs = draws.splice(0);
      const render = (time) =>
        provider.render(time, {
          seek: false,
          onError() {},
          onRecovery() {},
        });
      render(1000 / 30);
      const empty = pixel(4, 4);
      const emptyDraws = draws.splice(0);
      const initialRequests = pageRequests.slice();
      const requestsAtBoundary = [];
      const paintedTimes = [];
      const samples = [];
      for (const time of [2000, 4000, 6000]) {
        // Yield so the mocked page can finish loading its cached textures.
        await new Promise((resolve) => setTimeout(resolve, 0));
        render(time);
        paintedTimes.push(provider.lastFrame.timeMs);
        render(time + 10);
        samples.push([
          Number(canvas.dataset.frameTimeMs),
          Number(canvas.dataset.playbackSampleMs),
        ]);
        requestsAtBoundary.push(pageRequests.slice());
      }
      await provider.sample(0);
      return {
        center,
        corner,
        runs,
        empty,
        emptyDraws,
        initialRequests,
        requestsAtBoundary,
        paintedTimes,
        samples,
        bitmapWidths: bitmaps.map((bitmap) => bitmap.width),
        requestsAfterSeek: pageRequests,
        pixelAfterSeek: pixel(4, 4),
        error: gl.getError(),
      };
    } finally {
      controller.abort();
      window.fetch = fetch;
      window.createImageBitmap = create;
    }
  });
  assert.deepEqual(result.runs, [2, 1, 1]);
  assert.deepEqual(result.samples, [
    [2010, 2000],
    [4010, 4000],
    [6010, 6000],
  ]);
  assert.deepEqual(result.bitmapWidths, [0, 0]);
  assert.deepEqual(result.corner, [0, 0, 0, 255]);
  assert.deepEqual(result.empty, [0, 0, 0, 255]);
  assert.deepEqual(result.emptyDraws, []);
  assert.deepEqual(result.initialRequests, [0, 1]);
  assert.deepEqual(result.requestsAtBoundary, [
    [0, 1, 2],
    [0, 1, 2, 3],
    [0, 1, 2, 3],
  ]);
  assert.deepEqual(result.paintedTimes, [2000, 4000, 6000]);
  assert.deepEqual(result.requestsAfterSeek, [0, 1, 2, 3, 0, 1]);
  assert.deepEqual(result.pixelAfterSeek, result.center);
  assert.equal(result.error, 0);
  const blended = [16, 32, 64, 255];
  assert.ok(
    result.center.every(
      (value, index) => Math.abs(value - blended[index]) <= 1,
    ),
    `Unexpected blended pixel ${result.center}`,
  );
}
async function main() {
  const work = await fs.mkdtemp(
    path.join(os.tmpdir(), "beatwright-code-browser-"),
  );
  const project = path.join(work, "作品");
  const font = path.join(
    root,
    "examples/timed-lyrics/font/NotoSansCJKjp-Regular.otf",
  );
  await command([
    "-c",
    `
import sys, wave
from pathlib import Path
from beatwright.project import init_project, relink_audio
from beatwright.project.assets import import_font
from beatwright.compiler.config import configure_scenes
p=Path(sys.argv[1]); init_project(p, '言葉の海')
audio=p.parent/'song.wav'
with wave.open(str(audio),'wb') as w:
    w.setnchannels(1); w.setsampwidth(2); w.setframerate(8000); w.writeframes(b'\\0' * 8000 * 2 * 3)
relink_audio(p,0,audio)
import_font(p,1,'jp',Path(sys.argv[2]))
(p/'scenes'/'colors.py').write_text("COLOR = '#ff8844'\\n",encoding='utf-8')
(p/'scenes'/'main.py').write_text('''from beatwright.author import SRGB_COMPOSITION, Rect, Scene, Text, Transform, at_ms
from .colors import COLOR
def build(ctx):
    window = (at_ms(0), at_ms(3000))
    return Scene("song", ctx.canvas, (
        Rect("back", window, 400, 180, COLOR, Transform(position=(480, 270))),
        Text("words", window, text="言葉の海", font=ctx.font("jp"), font_size=48,
             transform=Transform(position=(375, 290)), language="ja", order=1),
    ), name="言葉の海", compositing_profile=SRGB_COMPOSITION)
''',encoding='utf-8')
configure_scenes(p,2,['scenes.main'])
`,
    project,
    font,
  ]);
  const listen = await port();
  const processServer = spawn(
    python,
    [
      "-I",
      "-m",
      "beatwright.cli",
      "preview",
      project,
      "--trust",
      "--port",
      String(listen),
    ],
    { cwd: work },
  );
  let logs = "";
  processServer.stderr.on("data", (data) => (logs += data));
  let browser, page;
  const errors = [];
  try {
    const url = `http://127.0.0.1:${listen}`;
    const deadline = Date.now() + 15000;
    while (true) {
      try {
        if ((await fetch(url)).ok) break;
      } catch {}
      if (Date.now() > deadline) throw new Error(`Server startup: ${logs}`);
      await new Promise((resolve) => setTimeout(resolve, 100));
    }
    browser = await chromium.launch({
      headless: true,
      executablePath:
        process.env.BEATWRIGHT_CHROMIUM ||
        (existsSync("/usr/bin/chromium") ? "/usr/bin/chromium" : undefined),
      chromiumSandbox: !process.env.CI,
    });
    page = await browser.newPage({ bypassCSP: true });
    const requests = [];
    page.on("pageerror", (error) => errors.push(error.message));
    page.on("response", (response) => {
      if (response.url().includes("/api/assets/"))
        requests.push({ url: response.url(), status: response.status() });
    });
    await page.goto(url);
    await page.waitForFunction(
      () =>
        document.querySelector("#connection").textContent ===
        "Watching Python scenes for changes",
      null,
      { timeout: 20000 },
    );
    assert.equal(await page.locator("#project-name").textContent(), "言葉の海");
    await page.addScriptTag({ content: axe });
    const { violations } = await page.evaluate(() =>
      window.axe.run({ runOnly: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"] }),
    );
    assert.deepEqual(
      violations.map(({ id, nodes }) => ({
        id,
        targets: nodes.map(({ target }) => target),
      })),
      [],
    );

    assert.ok(
      requests.length &&
        requests.every(
          (item) => item.status === 200 && item.url.includes("build="),
        ),
      JSON.stringify(requests),
    );
    const canvas = page.locator("#shared-scene-canvas");
    const pixels = await canvas.evaluate((element) => element.toDataURL());
    for (const time of [250, 500, 0]) {
      await page.locator("#seek").evaluate((input, value) => {
        input.value = String(value);
        input.dispatchEvent(new Event("input", { bubbles: true }));
      }, time);
      await page.waitForFunction(
        (value) =>
          Number(
            document.querySelector("#shared-scene-canvas").dataset.frameTimeMs,
          ) === value,
        time,
      );
      assert.equal(
        await canvas.evaluate((element) => element.toDataURL()),
        pixels,
      );
    }
    const first = await (await fetch(url + "/api/preview-state")).json();
    assert.equal(first.scenes.length, 1);
    assert.equal((await fetch(url + "/api/state")).status, 404);
    assert.equal((await fetch(url + "/studio/app.js")).status, 404);
    const timeline = page.getByRole("slider", { name: "Beat timeline" });
    await timeline.locator(".tick.bar").first().waitFor({ state: "attached" });
    assert.equal(await page.locator("#connection").isVisible(), false);
    const volume = page.getByRole("slider", { name: "Volume" });
    assert.equal(await volume.inputValue(), "50");
    assert.equal(
      await page.locator("#audio").evaluate((audio) => audio.volume),
      0.5,
    );
    assert.equal(await page.locator("#fullscreen").count(), 1);
    const volumeBeforeKeys = await page
      .locator("#audio")
      .evaluate((audio) => audio.volume);
    await volume.press("ArrowRight");
    await page.waitForFunction(
      () => Number(document.querySelector("#seek").value) > 0,
    );
    assert.equal(
      await page.locator("#audio").evaluate((audio) => audio.volume),
      volumeBeforeKeys,
    );
    await page.locator("#seek").click({ position: { x: 120, y: 8 } });
    await page.keyboard.press("Space");
    await page.waitForFunction(
      () =>
        document.querySelector("#play").getAttribute("aria-label") === "Pause",
      null,
      { timeout: 5000 },
    );
    await page.keyboard.press("Space");
    await page.waitForFunction(
      () =>
        document.querySelector("#play").getAttribute("aria-label") === "Play",
      null,
      { timeout: 5000 },
    );
    await page.locator("#seek").press("Home");
    await page.waitForFunction(
      () => document.querySelector("#seek").value === "0",
    );
    const volumeBeforeEnd = await page
      .locator("#audio")
      .evaluate((audio) => audio.volume);
    await volume.press("End");
    assert.equal(
      await page.locator("#audio").evaluate((audio) => audio.volume),
      volumeBeforeEnd,
    );
    await page.waitForFunction(() => {
      const seek = document.querySelector("#seek");
      return seek.value === seek.max;
    });
    await page.locator("#volume").fill("100");
    assert.equal(
      await page.locator("#audio").evaluate((audio) => audio.volume),
      1,
    );
    await timeline.press("Home");
    for (const [width, height] of [
      [390, 700],
      [740, 360],
      [1280, 720],
    ]) {
      await page.setViewportSize({ width, height });
      assert.ok(
        await page.evaluate(() => {
          const stage = document
            .querySelector("#stage")
            .getBoundingClientRect();
          const transport = document
            .querySelector(".player-timeline")
            .getBoundingClientRect();
          window.scrollTo(100, 100);
          return (
            window.scrollX === 0 &&
            window.scrollY === 0 &&
            stage.height > 0 &&
            stage.right <= innerWidth &&
            Math.abs(stage.width / stage.height - 16 / 9) < 0.01 &&
            transport.bottom <= innerHeight &&
            transport.right <= innerWidth
          );
        }),
        `Preview fits ${width}×${height}`,
      );
    }
    assert.ok(
      await page
        .locator("#seek")
        .evaluate(
          (overview) =>
            overview.getBoundingClientRect().bottom <= window.innerHeight,
        ),
      "The song overview fits below the stage",
    );
    await timeline.press("ArrowRight");
    await page.waitForFunction(
      () =>
        Number(
          document.querySelector("#timeline").getAttribute("aria-valuenow"),
        ) === 250,
    );
    await timeline.dispatchEvent("wheel", { ctrlKey: true, deltaY: 80 });
    await timeline.dispatchEvent("wheel", { ctrlKey: true, deltaY: 80 });
    assert.equal(await page.locator("#snap").inputValue(), "4");
    await timeline.press("ArrowRight");
    await page.waitForFunction(
      () =>
        Number(
          document.querySelector("#timeline").getAttribute("aria-valuenow"),
        ) === 375,
    );
    const ruler = await timeline.boundingBox();
    await page.mouse.move(ruler.x + ruler.width / 2, ruler.y + 35);
    await page.mouse.down();
    await page.mouse.move(ruler.x + ruler.width * 0.75, ruler.y + 35);
    await page.mouse.up();
    await page.waitForFunction(
      () =>
        Math.abs(
          Number(
            document.querySelector("#timeline").getAttribute("aria-valuenow"),
          ) - 1375,
        ) <= 5,
    );
    await timeline.press("Home");
    await page.waitForFunction(
      () =>
        document.querySelector("#timeline").getAttribute("aria-valuenow") ===
        "0",
    );
    await page.locator("#play").click();
    await page.waitForFunction(
      () => Number(document.querySelector("#seek").value) > 100,
    );
    await page.locator("#play").click();
    await page.locator(".select-button").nth(1).click();
    await page.locator(".select-option", { hasText: "0.5x" }).click();
    assert.equal(
      await page.locator("#audio").evaluate((audio) => audio.playbackRate),
      0.5,
    );
    await fs.writeFile(
      path.join(project, "scenes/colors.py"),
      "raise ValueError('日本語の修正中')\n",
    );
    await page.waitForFunction(
      () =>
        document
          .querySelector("#connection")
          .textContent.includes("日本語の修正中"),
      { timeout: 15000 },
    );
    const failed = await (await fetch(url + "/api/preview-state")).json();
    assert.equal(failed.build.id, first.build.id);
    assert.ok(
      (await page.locator("#audio").getAttribute("src")).includes(
        first.build.id,
      ),
    );
    const restoredAt = performance.now();
    await fs.writeFile(
      path.join(project, "scenes/colors.py"),
      "COLOR = '#4488ff'\n",
    );
    await page.waitForFunction(
      (old) =>
        !document.querySelector("#audio").getAttribute("src").includes(old),
      first.build.id,
      { timeout: 15000 },
    );
    await page.waitForFunction(
      () =>
        document.querySelector("#connection").textContent ===
        "Watching Python scenes for changes",
      null,
      { timeout: 20000 },
    );
    const reloadMs = performance.now() - restoredAt;
    assert.notEqual(
      await canvas.evaluate((element) => element.toDataURL()),
      pixels,
    );
    assert.equal(
      (await fetch(url + "/api/media/audio?build=" + first.build.id)).status,
      409,
    );
    const current = await (await fetch(url + "/api/preview-state")).json();
    assert.notEqual(current.build.id, first.build.id);
    await page.screenshot({ path: path.join(work, "preview.png") });
    await page.setViewportSize({ width: 320, height: 640 });
    await page.waitForTimeout(250);
    const narrow = await page.evaluate(() => ({
      scrollWidth: document.documentElement.scrollWidth,
      innerWidth,
      stageRight: document.querySelector("#stage").getBoundingClientRect()
        .right,
    }));
    assert.ok(
      narrow.scrollWidth <= narrow.innerWidth,
      `320px reflow: ${narrow.scrollWidth} > ${narrow.innerWidth}`,
    );
    assert.ok(narrow.stageRight <= narrow.innerWidth + 0.5);
    await checkPlayback(page);
    assert.deepEqual(errors, []);
    console.log(
      JSON.stringify({
        passed: true,
        browser: await browser.version(),
        japanese: true,
        scopedAssetRequests: requests.length,
        audioPlayback: true,
        helperFailureRetainsGeneration: true,
        helperRestoreReloads: true,
        reloadMs,
        retiredGenerationRefused: true,
        playbackBatches: true,
        playbackPrefetch: true,
        screenshot: path.join(work, "preview.png"),
        project,
      }),
    );
  } catch (error) {
    const status = await page
      ?.locator("#connection")
      .textContent({ timeout: 1000 })
      .catch(() => null);
    console.error({ errors, status, server: logs.slice(-6000) });
    if (page)
      await page
        .screenshot({ path: path.join(work, "failure.png") })
        .catch(() => {});
    throw error;
  } finally {
    if (browser) await browser.close();
    processServer.kill("SIGTERM");
    if (processServer.exitCode === null && processServer.signalCode === null)
      await new Promise((resolve) => processServer.once("exit", resolve));
  }
}
main().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
