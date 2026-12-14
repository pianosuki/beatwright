/* Test the local lyric editor in a browser. */
const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const { createHash } = require("node:crypto");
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

// Use the same project and the real preview/apply routes, with a deterministic
// aligner so this test also runs on machines without model weights.
async function checkPassage(page, project, work) {
  const host = spawn(
    python,
    [
      "-I",
      "-c",
      `
import hashlib, secrets, sys
from pathlib import Path
from beatwright import alignment
from beatwright.cli import serve
from beatwright.lyrics.app import create_app
root = Path(sys.argv[1])
def align(lines, start, end):
    digest = hashlib.sha256((root / "song.wav").read_bytes()).hexdigest()
    phrases = []
    for line in lines:
        words = []
        for text in line.split():
            words.append(dict(text=text, onset_ms=start, release_ms=start+150, flags=[]))
            start += 200
        phrases.append(words)
    return dict(schema_version=1, alignment=dict(language="pt-BR",audio_sha256=digest), phrases=phrases)
token = secrets.token_urlsafe(32)
ready = False
def prepare(language, **kwargs):
    global ready
    assert language == "pt-BR"
    ready = True
def predict(audio, language, task, request):
    assert ready and language == "pt-BR"
    return align(request["text"].splitlines(), 510, 2500)
alignment.status = lambda lang: dict(ready=ready, runtime_ready=ready, download_bytes=0 if ready else 5000, sources=[])
alignment.prepare = prepare
alignment.predict = predict
alignment.duration = lambda *_: 5000
serve(create_app(root, token=token, align=align, automatic=True), "127.0.0.1", 0, "lyrics", True, token=token)
`,
      project,
    ],
    { cwd: work },
  );
  try {
    const url = await new Promise((resolve, reject) => {
      let line = "";
      const timer = setTimeout(
        () => reject(new Error("Passage editor startup timed out")),
        15000,
      );
      host.once("exit", () => {
        clearTimeout(timer);
        reject(new Error("Passage editor exited"));
      });
      host.stdout.on("data", (part) => {
        line += part;
        if (line.includes("\n")) {
          clearTimeout(timer);
          resolve(JSON.parse(line).data.url);
        }
      });
    });
    await page.setViewportSize({ width: 1366, height: 768 });
    await page.goto(url);
    await page.locator("#next-flag").click();
    await page.locator("#retime-lines").click();
    assert.equal(await page.locator("#retime-text").isEditable(), false);
    assert.equal(await page.locator("#retime-cues .fixed").count(), 1);
    await page.locator("#retime-try").click();
    await page.waitForFunction(
      () => !document.querySelector("#retime-apply").disabled,
    );
    const first = page.locator("#retime-cues button").first();
    const proposed = await first.getAttribute("title");
    assert.match(await first.innerText(), /−500 ms/);
    await page.locator("#retime-original").check();
    assert.equal(await page.locator("#retime-apply").isDisabled(), true);
    assert.notEqual(await first.getAttribute("title"), proposed);
    assert.equal(await first.innerText(), "Uma");
    await page.locator("#retime-original").uncheck();
    assert.equal(await first.getAttribute("title"), proposed);
    await page.locator("#retime-listen").click();
    await page.locator("#retime-cues .sung").first().waitFor();
    await page.addScriptTag({ content: axe });
    const { violations } = await page.evaluate(() =>
      window.axe.run(document.querySelector("#retime-dialog"), {
        runOnly: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"],
      }),
    );
    assert.deepEqual(
      violations.map(({ id, nodes }) => [id, nodes.map((n) => n.target)]),
      [],
    );
    await page.locator("#retime-apply").click();
    await page.locator("#retime-dialog").waitFor({ state: "hidden" });
    assert.equal(await page.locator("#word-onset").inputValue(), "500");
    await page.locator("#undo").click();
    await page.waitForFunction(
      () => document.querySelector("#word-onset").value === "1000",
    );
    await page.locator("#retime-lines").click();
    await page.locator("#retime-try").click();
    await page.waitForFunction(
      () => !document.querySelector("#retime-apply").disabled,
    );
    await page.locator("#retime-start").fill("0:00.500");
    assert.equal(await page.locator("#retime-apply").isDisabled(), true);
    await page.keyboard.press("Escape");
    assert.equal(await page.locator("#word-onset").inputValue(), "1000");
    const read = () =>
      page.evaluate(async () => (await fetch("/api/lyrics-state")).json());
    const before = await read();
    await page.locator("#import-button").click();
    await page.locator("#import-kind").selectOption("auto");
    await page.locator("#alignment-language").selectOption("pt-BR");
    await page.locator("#alignment-file").setInputFiles({
      name: "large.txt",
      mimeType: "text/plain",
      buffer: Buffer.alloc(100001),
    });
    assert.match(
      await page.locator("#alignment-status").innerText(),
      /100,000 bytes/,
    );
    await page.locator("#alignment-text").fill("a".repeat(5001));
    assert.match(
      await page.locator("#alignment-status").innerText(),
      /5,000 characters/,
    );
    await page.locator("#alignment-file").setInputFiles({
      name: "lines.txt",
      mimeType: "text/plain",
      buffer: Buffer.from("Outro verso"),
    });
    const action = page.locator("#alignment-action");
    await page.locator("#alignment-consent").waitFor();
    assert.ok(await action.isDisabled());
    await page.locator("#alignment-consent").check();
    const audit = await page.evaluate(() =>
      window.axe.run(document.querySelector("#import-dialog"), {
        runOnly: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"],
      }),
    );
    assert.deepEqual(
      audit.violations.map(({ id, nodes }) => [id, nodes.map((n) => n.target)]),
      [],
    );
    // Lose the start response after the server has accepted the job.
    let lost;
    await page.route(
      "**/api/alignment/start",
      async (route) => {
        lost = route.request().postDataJSON().job;
        const accepted = await route.fetch();
        assert.equal(accepted.status(), 200);
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: "{",
        });
      },
      { times: 1 },
    );
    await action.click();
    await page.locator("#alignment-status.error").waitFor();
    assert.match(lost, /^[0-9a-f]{32}$/);
    assert.equal(
      await page.evaluate(
        async (id) =>
          (await (await fetch("/api/alignment/jobs/" + id)).json()).state,
        lost,
      ),
      "cancelled",
    );
    assert.equal((await read()).project.revision, before.project.revision);
    await action.click();
    await page.getByRole("button", { name: "Add to new track" }).waitFor();
    assert.match(
      await page.locator("#alignment-status").innerText(),
      /2 words/,
    );
    assert.equal((await read()).project.revision, before.project.revision);
    await action.click();
    await page.locator("#import-dialog").waitFor({ state: "hidden" });
    const after = await read();
    assert.equal(after.project.revision, before.project.revision + 1);
    assert.equal(after.lyrics.phrases.length, before.lyrics.phrases.length + 1);
    // The server can finish undo before the editor receives the new revision.
    const waitForTracks = (project) =>
      page.waitForFunction(
        (ids) => {
          const rows = document.querySelectorAll("#tracks .track-row");
          return (
            rows.length === ids.length &&
            ids.every((id, i) => rows[i].dataset.track === id)
          );
        },
        project.tracks.map((track) => track.id),
      );
    await waitForTracks(after.project);
    await page.locator("#undo").click();
    await waitForTracks(before.project);
    assert.equal((await read()).project.revision, after.project.revision + 1);
    assert.deepEqual((await read()).lyrics.phrases, before.lyrics.phrases);

    // Reuse a track created before the lyrics, even after moving and renaming it.
    const click = (name) =>
      page.getByRole("button", { name, exact: true }).click();
    const tracks = page.locator("#tracks");
    const trackAction = async (name, action) => {
      await click("Actions for " + name);
      await page
        .locator("#track-actions")
        .getByRole("button", { name: action, exact: true })
        .click();
    };
    await page.locator("#track-add").click();
    await page.locator("#track-name").fill("Vocal");
    await page.locator("#track-save").click();
    await trackAction("Vocal", "Edit track…");
    await page.locator("#track-name").fill("Backing");
    await page.locator("#track-role").selectOption("harmony");
    await page.locator("#track-save").click();
    await trackAction("Backing", "Move up");
    await tracks
      .locator(".track-row")
      .nth(before.project.tracks.length - 1)
      .getByText("Backing", { exact: true })
      .waitFor();
    await click("Hide Backing");
    await tracks.getByRole("button", { name: "Show Backing" }).waitFor();
    await tracks
      .getByRole("button", { name: /Backing.*Import lyrics/ })
      .click();
    await page
      .locator("#import-target-hint")
      .getByText(/track is hidden/)
      .waitFor();
    await page.keyboard.press("Escape");
    await click("Show Backing");
    await tracks.getByRole("button", { name: "Hide Backing" }).waitFor();
    await page.setViewportSize({ width: 320, height: 640 });
    assert.ok(await tracks.evaluate((el) => el.scrollWidth <= el.clientWidth));
    const trackAudit = await page.evaluate(() =>
      window.axe.run(document.querySelector("#tracks"), {
        runOnly: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"],
      }),
    );
    assert.deepEqual(
      trackAudit.violations.map(({ id, nodes }) => [
        id,
        nodes.map((n) => n.target),
      ]),
      [],
    );
    await page.setViewportSize({ width: 1366, height: 768 });
    const backing = (await read()).project.tracks.find(
      (track) => track.name === "Backing",
    );
    assert.equal(backing.role, "harmony");
    await tracks
      .getByRole("button", { name: /Backing.*Import lyrics/ })
      .click();
    await page.locator("#import-kind").selectOption("auto");
    assert.equal(await page.locator("#import-track").inputValue(), backing.id);
    await page.locator("#alignment-language").selectOption("pt-BR");
    await page.locator("#alignment-text").fill("Outro verso");
    await action.click();
    await page
      .getByRole("button", { name: "Add to track", exact: true })
      .waitFor();
    await page.locator("#import-track").selectOption("new");
    assert.equal(await action.innerText(), "Add to new track");
    await page.locator("#import-track").selectOption(backing.id);
    await action.click();
    await page.locator("#import-dialog").waitFor({ state: "hidden" });
    const filled = await read();
    assert.equal(
      filled.project.tracks.length,
      before.project.tracks.length + 1,
    );
    assert.ok(filled.lyrics.phrases.some((p) => p.track_id === backing.id));
    await trackAction("Backing", "Delete track…");
    assert.match(await page.locator("#track-warning").innerText(), /2 words/);
    await page.locator("#track-keep").click();
    await trackAction("Backing", "Delete track…");
    await page.locator("#track-delete").click();
    await tracks
      .getByText("Backing", { exact: true })
      .waitFor({ state: "detached" });
    assert.deepEqual((await read()).lyrics.phrases, before.lyrics.phrases);
    await page.locator("#undo").click();
    await waitForTracks(filled.project);
    assert.deepEqual((await read()).lyrics.phrases, filled.lyrics.phrases);

    await page.locator("#line-add").click();
    assert.equal(await page.locator("#cue-position").isVisible(), false);
    await page.locator("#line-track").selectOption("new");
    await page.locator("#line-start").fill("1000");
    await page.locator("#lyric-text").fill("Test lyric");
    const applyEdit = async () => {
      await page.locator("#lyric-apply").click();
      await page.locator("#edit-lyrics").waitFor({ state: "hidden" });
    };
    await applyEdit();
    assert.equal(await page.locator("#word-text").inputValue(), "Test");
    await page.locator("#cue-add").click();
    await page.locator("#lyric-text").fill("another");
    await page.locator("#lyric-apply").click();
    await page
      .locator("#lyric-error")
      .getByText(/No free/)
      .waitFor();
    await page.locator("#cue-position").selectOption("before");
    await applyEdit();
    assert.equal(await page.locator("#word-text").inputValue(), "another");
    await page.locator("#delete").click();
    await page.locator("#inspector-empty").waitFor();
    const testLine = page
      .locator(".line")
      .filter({ has: page.getByText("Test", { exact: true }) });
    await testLine
      .getByText("another", { exact: true })
      .waitFor({ state: "detached" });
    await testLine.locator(".when").click();
    await page.locator("#line-delete").click();
    assert.equal(await page.locator("#lyric-text").isVisible(), false);
    assert.equal(await page.locator("#cue-position").isVisible(), false);
    assert.match(await page.locator("#lyric-note").innerText(), /Test lyric/);
    await applyEdit();
    assert.deepEqual((await read()).lyrics.phrases, filled.lyrics.phrases);
    await page.locator("#undo").click();
    await testLine.waitFor();

    const original = await read();
    const grip = await page.locator(".track-grip").last().boundingBox();
    const top = await page.locator(".track-row").first().boundingBox();
    assert.ok(grip && top);
    await page.mouse.move(grip.x + 7, grip.y + 9);
    await page.mouse.down();
    await page.mouse.move(grip.x + 7, top.y + 3, { steps: 8 });
    await page.locator(".drop-before").waitFor();
    await page.mouse.up();
    await page.waitForFunction(
      async (rev) =>
        (await (await fetch("/api/lyrics-state")).json()).project.revision ===
        rev + 1,
      original.project.revision,
    );
    await waitForTracks((await read()).project);
    assert.equal(
      (await read()).project.tracks[0].id,
      original.project.tracks.at(-1).id,
    );
    await page.locator("#undo").click();
    await waitForTracks(original.project);
    await page.waitForFunction(
      async (rev) =>
        (await (await fetch("/api/lyrics-state")).json()).project.revision ===
        rev + 2,
      original.project.revision,
    );
    assert.deepEqual((await read()).project.tracks, original.project.tracks);
    const nextPaint = () =>
      page.evaluate(
        () =>
          new Promise((resolve) =>
            requestAnimationFrame(() => requestAnimationFrame(resolve)),
          ),
      );
    // Resizing closes open menus. Finish the resize before testing scroll.
    await page.setViewportSize({ width: 390, height: 844 });
    await nextPaint();
    // A scroll event queued before the click must not dismiss the new menu.
    const scrolled = await page.locator("#tracks-list").evaluate((list) => {
      list.scrollTop = 0;
      const button = [...list.querySelectorAll(".more")].at(-1);
      button.scrollIntoView({ block: "end" });
      button.click();
      return list.scrollTop;
    });
    assert.ok(scrolled > 0);
    await nextPaint();
    assert.ok(await page.locator("#track-actions").isVisible());
    await page.locator("#tracks-list").evaluate((list) => {
      list.scrollTop = 0;
    });
    await page.locator("#track-actions").waitFor({ state: "hidden" });
  } finally {
    host.kill("SIGTERM");
  }
}

async function checkInspectorSaves(page, first, second, externalPatch) {
  const read = () =>
    page.evaluate(async () => (await fetch("/api/lyrics-state")).json());
  const cue = (id) => page.locator(`.line [data-cue="${id}"]`);
  const input = page.locator("#word-text");
  const reload = async (draft) => {
    await page.locator("#banners").getByText(draft, { exact: false }).waitFor();
    await page.getByRole("button", { name: "Discard and reload" }).click();
    await page.waitForFunction(
      () => document.querySelector("#save-status").textContent === "Reloaded",
    );
  };

  async function switchWhileSaving(value, nextValue) {
    const url = `**/api/words/${first}`;
    const gate = Promise.withResolvers();
    await page.route(
      url,
      async (route) => {
        await gate.promise;
        await route.continue();
      },
      { times: 1 },
    );
    try {
      const started = page.waitForRequest(url);
      await input.fill(value);
      await started;
      await cue(second).click();
      if (nextValue) {
        await input.fill(nextValue);
        await input.press("Enter");
      }
    } finally {
      gate.resolve();
    }
  }

  // Hold the debounced request until blur and both selection handlers run.
  await cue(first).click();
  const before = await read();
  await switchWhileSaving("Debounced");
  await cue(first).filter({ hasText: "Debounced" }).waitFor();
  await page.locator("#undo").click();
  await cue(first).filter({ hasText: "FIVE!" }).waitFor();
  assert.equal((await read()).project.revision, before.project.revision + 2);

  // Switching cues immediately must not resubmit a rejected draft at the peer revision.
  await cue(first).click();
  await externalPatch(first, { text: "Peer edit" });
  const peer = await read();
  await input.fill("Local edit");
  await cue(second).click();
  await reload("Local edit");
  assert.equal((await read()).project.revision, peer.project.revision);
  assert.equal(await cue(first).textContent(), "Peer edit");

  // A focused draft also survives a conflict until explicitly discarded.
  await cue(first).click();
  await externalPatch(first, { text: "Peer again" });
  await input.fill("Still typing");
  await page.getByRole("button", { name: "Discard and reload" }).waitFor();
  assert.equal(await input.inputValue(), "Still typing");
  await input.press("Tab");
  await reload("Still typing");
  assert.equal(await input.inputValue(), "Peer again");

  // The first draft can retry, but its new revision cannot authorize the second.
  await externalPatch(second, { text: "Peer second" });
  await switchWhileSaving("Safe retry", "Queued draft");
  await reload("Queued draft");
  assert.equal(await cue(first).textContent(), "Safe retry");
  assert.equal(await cue(second).textContent(), "Peer second");
  await cue(first).click();

  const lead = page.locator("#lead-in");
  await externalPatch(first, { lead_in_ms: 150 });
  await lead.fill("300");
  await lead.press("Tab");
  await reload("Lead in 300 ms");
  assert.equal(await lead.inputValue(), "150");

  // Changing only the opposite edge can safely retry.
  await externalPatch(first, { lead_out_ms: 75 });
  await lead.fill("250");
  await lead.press("Tab");
  await page.waitForFunction(
    () => document.querySelector("#lead-out").value === "75",
  );
  const saved = (await read()).lyrics.phrases.at(-1).words[0];
  assert.equal(saved.lead_in_ms, 250);
  assert.equal(saved.lead_out_ms, 75);

  // Beat leads have a zero millisecond field even when the beat value changes.
  await externalPatch(first, { lead_in_beats: "1/2" });
  await page.reload();
  await cue(first).click();
  await externalPatch(first, { lead_in_beats: "1/3" });
  await lead.fill("2/3");
  await lead.press("Tab");
  await reload("Lead in 2/3 beats");
  assert.equal(await lead.inputValue(), "1/3");
}

async function main() {
  const work = await fs.mkdtemp(path.join(os.tmpdir(), "beatwright-lyrics-"));
  const project = path.join(work, "project");
  await command([
    "-c",
    `
import hashlib, sys, wave
from pathlib import Path
from beatwright.project import add_track, import_lyrics_text, init_project, load_project, relink_audio, _write_json
p = Path(sys.argv[1])
init_project(p, 'Lyric smoke')
audio = p / 'song.wav'
with wave.open(str(audio), 'wb') as w:
    w.setnchannels(2)
    w.setsampwidth(2)
    w.setframerate(44100)
    # The only peak is in the right channel, exactly 7.5 seconds into the clip.
    samples=bytearray(8*44100*4)
    samples[330750*4+2:330750*4+4]=(30000).to_bytes(2,'little')
    w.writeframes(samples)
relink_audio(p, 0, audio)
track = add_track(p, 1, 'Lead')['track']['id']
import_lyrics_text(p, 2, track, 'one two\\nthree four\\n', source_name='browser import')
project, _ = load_project(p)
project['tempo_map'] = [{'start_ms': '0/1', 'quarter_ms': '500/1', 'numerator': 4, 'denominator': 4}]
manifest = p / 'timeline' / 'manifest.json'
manifest.parent.mkdir()
manifest.write_bytes(b'{}')
project['compiled_timeline'] = {'directory': 'timeline', 'sha256': hashlib.sha256(manifest.read_bytes()).hexdigest(), 'revision': project['revision']}
_write_json(p / 'project.json', project)
`,
    project,
  ]);
  const listen = await port();
  const server = spawn(
    python,
    ["-I", "-m", "beatwright.cli", "lyrics", project, "--port", String(listen)],
    { cwd: work },
  );
  let logs = "";
  let url = null;
  server.stderr.on("data", (data) => {
    logs += data;
    const match = logs.match(/listening on (http:\/\/\S+)\r?\n/);
    if (match) url = match[1];
  });
  let browser, page;
  const errors = [];
  try {
    const deadline = Date.now() + 15000;
    while (true) {
      if (url) {
        try {
          if ((await fetch(url)).ok) break;
        } catch {}
      }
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
    page = await browser.newPage({
      viewport: { width: 1440, height: 960 },
      bypassCSP: true,
    });
    await page.addInitScript(() => {
      const Audio = window.AudioContext;
      window.AudioContext = class extends Audio {
        constructor() {
          super({ sampleRate: 44100 });
        }
      };
    });
    page.on("pageerror", (error) => errors.push(error.message));
    page.on("console", (message) => {
      if (message.type() === "error") errors.push(message.text());
    });
    page.on("response", async (response) => {
      if (response.status() >= 400) {
        let body = "";
        try {
          body = await response.text();
        } catch {}
        errors.push(`${response.status()} ${response.url()} ${body}`);
      }
    });
    async function externalPatch(id, changes) {
      for (let attempt = 0; attempt < 4; attempt++) {
        const status = await page.evaluate(
          async ({ id, changes }) => {
            const state = await (await fetch("/api/lyrics-state")).json();
            const response = await fetch(`/api/words/${id}`, {
              method: "PATCH",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({
                revision: state.project.revision,
                changes,
              }),
            });
            return response.status;
          },
          { id, changes },
        );
        if (status === 200) return;
        if (status !== 409) throw new Error(`external write ${status}`);
      }
      throw new Error("external write did not settle");
    }

    await page.goto(url);
    await page.waitForFunction(
      () => document.querySelector("#save-status").textContent === "Saved",
      null,
      { timeout: 15000 },
    );
    assert.equal(
      await page.locator("#project-name").textContent(),
      "Lyric smoke",
    );
    assert.equal(await page.locator(".cue").count(), 4);
    assert.equal(await page.locator(".line").count(), 2);
    assert.equal(await page.locator("#volume").inputValue(), "50");
    assert.equal(
      await page.locator("#audio").evaluate((audio) => audio.volume),
      0.5,
    );
    assert.equal(await page.locator(".stage-word").count(), 4);
    await page.waitForFunction(
      () => !document.querySelector("#waveform").hidden,
      null,
      { timeout: 15000 },
    );
    await page.locator("#waveform-status").waitFor({ state: "hidden" });
    const peak = await page.evaluate(async () => {
      const db = await new Promise((resolve, reject) => {
        const req = indexedDB.open("beatwright-lyrics", 1);
        req.onsuccess = () => resolve(req.result);
        req.onerror = () => reject(req.error);
      });
      try {
        const record = await new Promise((resolve, reject) => {
          const req = db
            .transaction("waveforms")
            .objectStore("waveforms")
            .getAll();
          req.onsuccess = () => resolve(req.result[0]);
          req.onerror = () => reject(req.error);
        });
        return {
          buckets: record.max.length,
          peakMs: record.max.findIndex((x) => x > 0.8) * record.stepMs,
        };
      } finally {
        db.close();
      }
    });
    assert.deepEqual(peak, { buckets: 4000, peakMs: 7500 });
    assert.equal(
      await page.locator("#timeline-badge").textContent(),
      "Timeline current",
    );
    assert.equal(await page.locator("#inspector-empty").isVisible(), true);
    assert.equal(await page.locator("#inspector-body").isVisible(), false);
    assert.equal(await page.locator("#line-delete").isVisible(), false);
    const beforeSelection = await page.locator(".lines").boundingBox();
    await page.locator(".more").click();
    await page.keyboard.press("ArrowDown");
    assert.equal(
      await page.evaluate(() => document.activeElement.textContent.trim()),
      "Delete track…",
    );
    await page.keyboard.press("Escape");
    assert.equal(await page.locator("#track-actions").isVisible(), false);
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

    await page.locator(".line").first().click();
    assert.equal(await page.locator("#inspector-body").isVisible(), true);
    assert.equal(await page.locator("#word-text").inputValue(), "one");
    const layout = await page.evaluate(() => {
      const box = (selector) =>
        document.querySelector(selector).getBoundingClientRect();
      return {
        tracks: box("#tracks"),
        lines: box(".lines"),
        inspector: box("#inspector"),
      };
    });
    assert.ok(
      layout.tracks.right <= layout.lines.left &&
        layout.lines.right <= layout.inspector.left,
    );
    assert.ok(layout.lines.width > layout.inspector.width);
    assert.deepEqual(
      await page.locator(".lines").boundingBox(),
      beforeSelection,
    );
    await page.locator("#tracks-toggle").click();
    assert.equal(await page.locator("#tracks-list").isVisible(), false);
    assert.ok(
      (await page.locator(".lines").boundingBox()).width >
        layout.lines.width + 100,
    );
    assert.equal(await page.locator("#word-text").inputValue(), "one");
    await page.reload();
    await page.locator(".line").first().waitFor();
    assert.equal(await page.locator("#tracks-list").isVisible(), false);
    await page.locator("#tracks-toggle").click();
    await page.locator(".line").first().click();
    await page.locator(".line").first().locator("[data-cue]").nth(1).click();
    assert.equal(await page.locator("#word-text").inputValue(), "two");
    assert.equal(await page.locator(".words .selected").innerText(), "two");
    await page.locator(".track-identity").click();
    assert.equal(await page.locator("#word-text").inputValue(), "two");
    await page.locator(".line").first().locator(".when").click();
    assert.equal(await page.locator("#merge").isVisible(), false);
    const tokens = page.locator(".words [data-cue]");
    await tokens.nth(3).click({ modifiers: ["Shift"] });
    assert.equal(await page.locator(".cue.selected").count(), 4);
    assert.equal(await page.locator("#merge").isDisabled(), true);
    await tokens.nth(1).click({ modifiers: ["Shift"] });
    assert.equal(await page.locator("#merge-text").inputValue(), "one two");
    await tokens.nth(0).click({ modifiers: ["Control"] });
    assert.equal(await page.locator("#word-text").inputValue(), "two");
    await page
      .locator(".cue")
      .first()
      .click({ modifiers: ["Control"] });
    assert.equal(await page.locator("#merge-text").inputValue(), "one two");
    await page.locator("#merge-text").fill("both");
    await page.locator("#merge").click();
    await page.waitForFunction(
      () => document.querySelector("#word-text").value === "both",
    );
    assert.equal(await page.locator("#word-onset").inputValue(), "0");
    assert.equal(await page.locator("#word-release").inputValue(), "750");
    await page.locator("#undo").click();
    await page.waitForFunction(
      () => document.querySelectorAll(".cue").length === 4,
    );
    await tokens.first().click();
    const firstCue = page.locator(".cue").first();
    const cueWidth = await firstCue.evaluate(
      (element) => element.getBoundingClientRect().width,
    );
    await firstCue.click();
    await page.waitForTimeout(100);
    assert.ok(
      Math.abs(
        (await firstCue.evaluate(
          (element) => element.getBoundingClientRect().width,
        )) - cueWidth,
      ) < 0.5,
      "clicking a cue keeps its time-span width",
    );
    const edgeHandle = firstCue.locator("[data-resize=release]");
    const edgeBox = await edgeHandle.boundingBox();
    assert.ok(edgeBox);
    await page.mouse.click(
      edgeBox.x + edgeBox.width / 2,
      edgeBox.y + edgeBox.height / 2,
    );
    await page.waitForTimeout(100);
    assert.ok(
      Math.abs(
        (await firstCue.evaluate(
          (element) => element.getBoundingClientRect().width,
        )) - cueWidth,
      ) < 0.5,
      "clicking the release handle selects without resizing",
    );

    await page.locator("#word-text").fill("ONE");
    await page.locator("#word-text").press("Enter");
    await page.waitForFunction(() =>
      document.querySelector(".cue")?.textContent?.startsWith("ONE"),
    );
    assert.equal(
      await page.locator("#timeline-badge").textContent(),
      "Timeline stale",
    );

    await page.locator(".line").first().click();
    await page.keyboard.press("Control+z");
    await page.waitForFunction(() =>
      document.querySelector(".cue")?.textContent?.startsWith("one"),
    );

    const cue = page.locator(".cue").first();
    const cueBox = await cue.boundingBox();
    assert.ok(cueBox);
    await page.mouse.move(
      cueBox.x + cueBox.width / 2,
      cueBox.y + cueBox.height / 2,
    );
    await page.mouse.down();
    await page.mouse.move(
      cueBox.x + cueBox.width / 2 + 60,
      cueBox.y + cueBox.height / 2,
      { steps: 6 },
    );
    await page.mouse.up();
    await page.waitForFunction(
      () => document.querySelector("#word-onset").value !== "0",
    );

    const handle = cue.locator("[data-resize=release]");
    const handleBox = await handle.boundingBox();
    assert.ok(handleBox);
    await page.mouse.move(
      handleBox.x + handleBox.width / 2,
      handleBox.y + handleBox.height / 2,
    );
    await page.mouse.down();
    await page.mouse.move(
      handleBox.x + handleBox.width / 2 + 120,
      handleBox.y + handleBox.height / 2,
      { steps: 6 },
    );
    await page.mouse.up();
    await page.waitForFunction(
      () => document.querySelector("#word-release").value === "750",
    );

    const head = await cue.locator("[data-resize=onset]").boundingBox();
    assert.ok(head);
    await page.mouse.move(head.x + head.width / 2, head.y + head.height / 2);
    await page.mouse.down();
    await page.mouse.move(
      head.x + head.width / 2 + 90,
      head.y + head.height / 2,
      { steps: 6 },
    );
    await page.mouse.up();
    await page.waitForFunction(
      () => document.querySelector("#word-onset").value === "500",
    );
    assert.equal(await page.locator("#word-release").inputValue(), "750");
    await page.locator("#undo").click();
    await page.waitForFunction(
      () => document.querySelector("#word-onset").value === "250",
    );
    await page.locator("#word-release").fill("1000");
    await page.locator("#word-release").press("Tab");
    await page.waitForFunction(
      () => document.querySelector("#word-release").value === "1000",
    );

    // Start between triplet ticks. Exercise both directions from rounded
    // positions with the cue selected, then return to the regular grid.
    await page.locator("#snap").selectOption("3", { force: true });
    await cue.click();
    const playhead = page.locator("#time");
    assert.equal(await playhead.textContent(), "0:00.250");
    for (const ms of ["333", "500", "667", "833"]) {
      await page.keyboard.press("ArrowRight");
      assert.equal(await playhead.textContent(), "0:00." + ms);
    }
    for (const ms of ["667", "500", "333", "167", "000"]) {
      await page.keyboard.press("ArrowLeft");
      assert.equal(await playhead.textContent(), "0:00." + ms);
    }
    await page.keyboard.press("Shift+ArrowRight");
    assert.equal(await playhead.textContent(), "0:01.667");
    await page.keyboard.press("Shift+ArrowLeft");
    assert.equal(await playhead.textContent(), "0:00.000");
    await page.locator("#snap").selectOption("2", { force: true });
    await page.locator("#timeline").focus();
    await page.keyboard.press("ArrowRight");
    await page.keyboard.press("ArrowRight");
    await page.waitForFunction(
      () => document.querySelector("#time").textContent === "0:00.500",
    );
    await page.keyboard.press("s");
    await page.waitForFunction(
      () => document.querySelectorAll(".cue").length === 5,
    );
    await page.keyboard.press("m");
    assert.equal(await page.locator(".cue").count(), 5);
    await page
      .locator(".words [data-cue]")
      .nth(1)
      .click({ modifiers: ["Shift"] });
    assert.equal(await page.locator("#merge").isEnabled(), true);
    await page.keyboard.press("m");
    await page.waitForFunction(
      () => document.querySelectorAll(".cue").length === 4,
    );

    await page.locator("#import-button").click();
    await page.locator("input[name='split-mode'][value='character']").check();
    await page.locator("#import-text").fill("か\u3099");
    assert.match(
      (await page.locator("#import-count").textContent()) ?? "",
      /1 cue/,
      "character count uses grapheme clusters",
    );
    await page.locator("input[name='split-mode'][value='whitespace']").check();
    await page.locator("#import-text").fill("five six");
    await page.locator("#import-submit").click();
    await page.waitForFunction(
      () => document.querySelectorAll(".line").length === 3,
    );

    await page.locator(".line").last().click();
    await page.keyboard.press("l");
    assert.equal(
      await page.locator("#loop").getAttribute("aria-pressed"),
      "true",
    );
    await page.locator("#timeline").click();
    await page.keyboard.press("Space");
    await page.waitForFunction(
      () =>
        document.querySelector("#play").getAttribute("aria-label") === "Pause",
    );
    await page.keyboard.press("Space");
    await page.waitForFunction(
      () =>
        document.querySelector("#play").getAttribute("aria-label") === "Play",
    );

    await page.reload();
    await page.waitForFunction(
      () => document.querySelector("#save-status").textContent === "Saved",
      null,
      { timeout: 15000 },
    );
    assert.equal(await page.locator(".line").count(), 3);
    assert.equal(
      await page.locator(".line").last().locator(".words").textContent(),
      "five six",
    );
    await page.waitForFunction(
      () => !document.querySelector("#waveform").hidden,
      null,
      { timeout: 15000 },
    );
    assert.equal(await page.locator("#waveform-status").isVisible(), false);

    await page.locator(".visibility").click();
    await page.waitForFunction(
      () => document.querySelectorAll(".cue").length === 0,
    );
    assert.equal(await page.locator(".visibility").count(), 1);
    await page.locator(".visibility").click();
    await page.waitForFunction(
      () => document.querySelectorAll(".cue").length === 6,
    );

    const laneToggle = page.locator(".visibility");
    await laneToggle.focus();
    // Both keystrokes must reach the editor before play() can settle.
    const rapidToggle = await page.evaluate(async () => {
      const audio = document.querySelector("#audio");
      const status = document.querySelector("#save-status");
      const before = status.textContent;
      const pressSpace = () =>
        document.activeElement.dispatchEvent(
          new KeyboardEvent("keydown", {
            code: "Space",
            key: " ",
            bubbles: true,
            cancelable: true,
          }),
        );
      pressSpace();
      const started = !audio.paused;
      pressSpace();
      await new Promise((resolve) => requestAnimationFrame(resolve));
      return {
        started,
        paused: audio.paused,
        label: document.querySelector("#play").getAttribute("aria-label"),
        unchanged: before === status.textContent,
      };
    });
    assert.deepEqual(rapidToggle, {
      started: true,
      paused: true,
      label: "Play",
      unchanged: true,
    });
    const pausedBeforeSpace = await page.evaluate(
      () => document.querySelector("#audio").paused,
    );
    await page.keyboard.press("Space");
    await page.waitForFunction(
      (paused) => document.querySelector("#audio").paused !== paused,
      pausedBeforeSpace,
    );
    assert.equal(await page.locator(".cue").count(), 6);
    await page.keyboard.press("Space");
    await laneToggle.click();
    await page.waitForFunction(
      () => document.querySelectorAll(".cue").length === 0,
    );
    await laneToggle.click();
    await page.waitForFunction(
      () => document.querySelectorAll(".cue").length === 6,
    );
    await page.waitForTimeout(200);

    await page.locator(".line").last().click();
    assert.equal(await page.locator("#word-text").inputValue(), "five");
    const retryState = await page.evaluate(
      async () => await (await fetch("/api/lyrics-state")).json(),
    );
    const lastPhrase = retryState.lyrics.phrases.at(-1);
    const [firstImported, secondImported] = lastPhrase.words;
    await externalPatch(secondImported.id, { text: "SIX" });
    await page.locator("#word-text").fill("FIVE");
    await page.locator("#word-text").press("Enter");
    await page.waitForFunction(
      async ({ first, second }) => {
        const state = await (await fetch("/api/lyrics-state")).json();
        const words = state.lyrics.phrases.at(-1).words;
        return words[0].text === first && words[1].text === second;
      },
      { first: "FIVE", second: "SIX" },
    );
    assert.equal(
      (await page.locator("#banners").textContent()).includes(
        "Another writer changed the project",
      ),
      false,
      "a retryable text edit lands without a conflict banner",
    );
    await page.waitForFunction(
      () => document.querySelector("#save-status").textContent === "Saved",
    );
    await page.waitForTimeout(200);

    await externalPatch(firstImported.id, { text: "FIVE!" });
    await page.locator("#timeline").focus();
    await page.keyboard.press("Delete");
    await page.waitForFunction(() =>
      document
        .querySelector("#banners")
        .textContent.includes("Another writer changed the project"),
    );
    assert.equal(await page.locator(".cue").count(), 6);
    await page.locator("#banners .ghost").click();
    await page.waitForFunction(
      () => document.querySelector("#save-status").textContent === "Reloaded",
    );
    assert.equal(
      await page.evaluate(
        async () =>
          (await (await fetch("/api/lyrics-state")).json()).lyrics.phrases.at(
            -1,
          ).words[0].text,
      ),
      "FIVE!",
    );

    await checkInspectorSaves(
      page,
      firstImported.id,
      secondImported.id,
      externalPatch,
    );
    const scrubBox = await page.locator("#ruler").boundingBox();
    assert.ok(scrubBox);
    const onsetBefore = await page.evaluate(
      async () =>
        (await (await fetch("/api/lyrics-state")).json()).lyrics.phrases[0]
          .words[0].onset_ms,
    );
    await page.mouse.move(
      scrubBox.x + scrubBox.width / 2 - 100,
      scrubBox.y + scrubBox.height / 2,
    );
    await page.mouse.down();
    await page.mouse.move(
      scrubBox.x + scrubBox.width / 2 + 300,
      scrubBox.y + scrubBox.height / 2,
      { steps: 8 },
    );
    await page.mouse.up();
    await page.waitForTimeout(200);
    assert.equal(await page.locator("#multi-panel").isVisible(), true);
    assert.match(
      (await page.locator("#multi-count").textContent()) ?? "",
      /cues selected/,
    );
    assert.ok(
      await page.evaluate(() => {
        const canvas = document
          .querySelector("#waveform")
          .getBoundingClientRect();
        const timeline = document
          .querySelector("#timeline")
          .getBoundingClientRect();
        return (
          canvas.left <= timeline.left + 2 && canvas.right >= timeline.right - 2
        );
      }),
      "the waveform covers the selected viewport",
    );
    await page.locator("#group-offset").fill("100");
    await page.locator("#group-apply").click();
    await page.waitForFunction(async (expected) => {
      const state = await (await fetch("/api/lyrics-state")).json();
      return state.lyrics.phrases[0].words[0].onset_ms === expected;
    }, onsetBefore + 100);

    const revisionBefore = await page.evaluate(
      async () =>
        (await (await fetch("/api/lyrics-state")).json()).project.revision,
    );
    const timeBefore = await page.locator("#time").textContent();
    await page.keyboard.press("ArrowRight");
    await page.waitForFunction(
      (previous) => document.querySelector("#time").textContent !== previous,
      timeBefore,
    );
    assert.equal(
      await page.evaluate(
        async () =>
          (await (await fetch("/api/lyrics-state")).json()).project.revision,
      ),
      revisionBefore,
      "arrow scrubbing does not write a revision",
    );

    await page.locator("#volume").click();
    await page.keyboard.press("Space");
    await page.waitForFunction(
      () =>
        document.querySelector("#play").getAttribute("aria-label") === "Pause",
    );
    await page.keyboard.press("Space");
    await page.waitForFunction(
      () =>
        document.querySelector("#play").getAttribute("aria-label") === "Play",
    );

    await page.reload();
    await page.waitForFunction(
      () => document.querySelector("#save-status").textContent === "Saved",
      null,
      { timeout: 15000 },
    );
    const laneBox = await page.locator(".lane").first().boundingBox();
    assert.ok(laneBox);
    await page.mouse.move(laneBox.x + 4, laneBox.y + laneBox.height / 2);
    await page.mouse.down();
    await page.mouse.move(laneBox.x + 1000, laneBox.y + laneBox.height / 2, {
      steps: 8,
    });
    await page.mouse.up();
    await page.waitForTimeout(150);
    assert.equal(await page.locator(".hidden-track").count(), 0);
    assert.equal(await page.locator("#multi-panel").isVisible(), true);

    const batchRevision = await page.evaluate(
      async () =>
        (await (await fetch("/api/lyrics-state")).json()).project.revision,
    );
    const batchCues = await page.locator(".cue").count();
    const batchRuler = await page.locator("#ruler").boundingBox();
    assert.ok(batchRuler);
    await page.mouse.move(
      batchRuler.x + batchRuler.width / 2 - 100,
      batchRuler.y + batchRuler.height / 2,
    );
    await page.mouse.down();
    await page.mouse.move(
      batchRuler.x + batchRuler.width / 2 + 300,
      batchRuler.y + batchRuler.height / 2,
      { steps: 8 },
    );
    await page.mouse.up();
    await page.waitForTimeout(200);
    await page.locator("#group-delete").click();
    await page.waitForFunction(
      async ({ revision, cues }) => {
        const state = await (await fetch("/api/lyrics-state")).json();
        return (
          state.project.revision === revision + 1 &&
          document.querySelectorAll(".cue").length < cues
        );
      },
      { revision: batchRevision, cues: batchCues },
    );

    await page.setViewportSize({ width: 1280, height: 720 });
    // Click the cue's left edge because a later, shorter cue can overlap its centre.
    await page
      .locator(".cue")
      .first()
      .click({ position: { x: 4, y: 14 } });
    const reflow = await page.evaluate(() => {
      const box = (selector) => {
        const node = document.querySelector(selector);
        return node ? node.getBoundingClientRect() : null;
      };
      return {
        innerWidth,
        scrollWidth: document.documentElement.scrollWidth,
        laneCount: document.querySelectorAll(".lane").length,
        lanesScroll: document.querySelector(".lanes").scrollHeight,
        lanesClient: document.querySelector(".lanes").clientHeight,
        timeline: box("#timeline")?.height ?? 0,
        inspector: box("#inspector"),
        actions: box(".inspector .actions"),
      };
    });
    assert.ok(reflow.scrollWidth <= reflow.innerWidth, "1280px reflow");
    assert.ok(
      reflow.lanesScroll <= reflow.lanesClient + 1,
      "lanes are clipped",
    );
    const expectedTimeline = Math.min(80 + 36 * reflow.laneCount, 0.4 * 720);
    assert.ok(
      Math.abs(reflow.timeline - expectedTimeline) <= 1,
      `timeline height ${reflow.timeline} for ${reflow.laneCount} lanes`,
    );
    assert.ok(reflow.inspector && reflow.actions);
    assert.ok(
      reflow.actions.top >= reflow.inspector.top - 1 &&
        reflow.actions.bottom <= reflow.inspector.bottom + 1,
      "inspector actions are below the fold",
    );
    await page.setViewportSize({ width: 320, height: 640 });
    await page.waitForTimeout(250);
    const narrow = await page.evaluate(
      () => document.documentElement.scrollWidth,
    );
    assert.ok(narrow <= 320, `320px reflow: ${narrow}`);

    await page.setViewportSize({ width: 1280, height: 720 });
    await page.locator("#import-button").click();
    await page.locator("#import-kind").selectOption("timing");
    const picker = page.locator("#timing-file");
    const audioHash = createHash("sha256")
      .update(await fs.readFile(path.join(project, "song.wav")))
      .digest("hex");
    const proposal = {
      schema_version: 1,
      alignment: { language: "pt-BR", audio_sha256: audioHash },
      phrases: [
        [
          {
            text: "Uma",
            onset_ms: 1011,
            release_ms: 1300,
            flags: ["timing_disagreement"],
          },
          { text: "nova", onset_ms: 1532, release_ms: 1884, flags: [] },
          {
            text: "voz",
            onset_ms: 2107,
            release_ms: 2730,
            flags: ["repeat_variation", "check_lyrics"],
          },
        ],
      ],
    };
    const file = (buffer) => ({
      name: "timing.json",
      mimeType: "application/json",
      buffer: Buffer.from(buffer),
    });
    await picker.setInputFiles(file("bad json"));
    await page.waitForFunction(() =>
      document
        .querySelector("#import-status")
        .textContent.includes("Beatwright"),
    );
    assert.ok(await page.locator("#import-submit").isDisabled());
    await picker.setInputFiles(file(JSON.stringify(proposal)));
    await page.waitForFunction(
      () => !document.querySelector("#import-submit").disabled,
    );
    assert.equal(await page.locator("#import-track").inputValue(), "new");
    await page.locator("#import-submit").click();
    await page.locator("#next-flag").waitFor();
    assert.equal(await page.locator(".cue.flagged").count(), 2);
    assert.equal(await page.locator("#word-text").inputValue(), "Uma");
    assert.match(await page.locator("#review-reason").innerText(), /disagree/);
    const state = () =>
      page.evaluate(async () => (await fetch("/api/lyrics-state")).json());
    const beforeOffset = await state();
    const offset = page.locator("#group-offset");
    const applyOffset = page.locator("#group-apply");
    const groupStatus = page.locator("#multi-status");
    const automaticWords = beforeOffset.lyrics.phrases.at(-1).words;
    const selectCue = (word, modifiers = []) =>
      page.locator(`.line [data-cue="${word.id}"]`).click({ modifiers });
    await selectCue(automaticWords[2], ["Control"]);
    await offset.fill("50");
    await applyOffset.click();
    await groupStatus.filter({ hasText: "No cues moved" }).waitFor();
    assert.equal(
      await page.locator("#save-status").textContent(),
      "No cues moved",
    );
    assert.equal(
      await page.locator("#save-announcer").textContent(),
      "No cues moved",
    );
    assert.equal(await offset.inputValue(), "50");
    assert.equal(await page.locator(".cue.flagged").count(), 2);
    const noMove = await state();
    assert.equal(noMove.project.revision, beforeOffset.project.revision);
    assert.deepEqual(noMove.history, beforeOffset.history);
    const manual = beforeOffset.lyrics.phrases[0].words[0];
    await selectCue(manual, ["Control"]);
    await offset.fill("50");
    await applyOffset.click();
    await groupStatus.filter({ hasText: "Moved 1 cue" }).waitFor();
    assert.equal(await page.locator(".cue.flagged").count(), 2);
    assert.equal(
      (await state()).project.revision,
      beforeOffset.project.revision + 1,
    );
    await page.locator("#undo").click();
    await groupStatus
      .filter({ hasText: "Moved 1 cue" })
      .waitFor({ state: "hidden" });
    await selectCue(automaticWords[0]);
    await page.getByRole("button", { name: "Go to line" }).click();
    assert.equal(await page.locator("#word-text").inputValue(), "voz");
    await page.keyboard.press("f");
    assert.equal(await page.locator("#word-text").inputValue(), "Uma");
    await page.keyboard.press("f");
    assert.equal(await page.locator("#word-text").inputValue(), "voz");
    assert.equal(await page.locator("#word-onset").inputValue(), "2000");
    await page.locator("#word-reviewed").check();
    await page.waitForFunction(
      () => document.querySelectorAll(".cue.flagged").length === 1,
    );
    await page.locator("#next-flag").click();
    assert.equal(await page.locator("#word-text").inputValue(), "Uma");
    await page.locator("#word-reviewed").check();
    await page.locator("#next-flag").waitFor({ state: "hidden" });
    await page.locator("#undo").click();
    await page.locator("#next-flag").waitFor();
    await page.reload();
    await page.locator("#next-flag").waitFor();
    assert.equal(await page.locator(".cue.flagged").count(), 1);
    await page.locator("#next-flag").click();
    assert.equal(await page.locator("#word-text").inputValue(), "Uma");
    const automatic = await page.evaluate(
      async () =>
        (await (await fetch("/api/lyrics-state")).json()).project
          .auto_timing === true,
    );
    assert.equal(await page.locator("#retime-lines").isVisible(), automatic);
    // The aligner returned 1011–1300 ms. The project uses a 250 ms grid.
    assert.equal(await page.inputValue("#word-onset"), "1000");
    assert.equal(await page.inputValue("#word-release"), "1250");
    await page.keyboard.press("t");
    await page.waitForFunction(
      () => document.querySelector("#word-onset").value === "500",
    );
    assert.equal(await page.locator("#word-release").inputValue(), "750");
    await page.locator("#undo").click();
    await page.locator("#next-flag").waitFor();

    await page.locator("#snap").selectOption("3", { force: true });
    await page.keyboard.press("Control+ArrowRight");
    await page.waitForFunction(
      () => document.querySelector("#word-onset").value === "1167",
    );
    assert.equal(await page.locator("#word-release").inputValue(), "1500");
    await page.keyboard.press("Control+ArrowLeft");
    await page.waitForFunction(
      () => document.querySelector("#word-onset").value === "1000",
    );
    await page.locator("#undo").click();
    await page.waitForFunction(
      () => document.querySelector("#word-onset").value === "1167",
    );
    await page.locator("#undo").click();
    await page.locator("#next-flag").waitFor();
    await page.locator("#snap").selectOption("2", { force: true });
    for (let i = 0; i < 4; i++) await page.keyboard.press("ArrowRight");
    await page.locator("#word-here").click();
    await page.waitForFunction(
      () => document.querySelector("#word-onset").value === "1500",
    );
    await page.locator("#undo").click();
    await page.locator("#next-flag").waitFor();
    await page.keyboard.press("p");
    await page.waitForFunction(() => !document.querySelector("#audio").paused);
    await page.waitForFunction(() => document.querySelector("#audio").paused);
    await page.keyboard.press("r");
    await page.locator("#next-flag").waitFor({ state: "hidden" });
    await page.locator("#undo").click();
    await page.locator("#next-flag").waitFor();
    await page.setViewportSize({ width: 320, height: 640 });
    assert.ok(
      await page.evaluate(() => document.documentElement.scrollWidth <= 320),
      "flag review at 320px",
    );

    await checkPassage(page, project, work);
    // The first insertion deliberately targets an occupied interval.
    const collisions = errors.filter(
      (error) =>
        error.startsWith("400 ") &&
        error.includes("/api/words/insert") &&
        error.includes("No free grid interval"),
    );
    assert.equal(collisions.length, 1);
    errors.splice(errors.indexOf(collisions[0]), 1);
    const consoleError = errors.findIndex((error) =>
      error.startsWith(
        "Failed to load resource: the server responded with a status of 400",
      ),
    );
    if (consoleError !== -1) errors.splice(consoleError, 1);
    assert.deepEqual(
      errors.filter(
        (error) =>
          !(
            (error.includes("409") &&
              (error.includes(firstImported.id) ||
                error.includes(secondImported.id) ||
                error.includes("/api/words/remove"))) ||
            error.includes(
              "Failed to load resource: the server responded with a status of 409",
            )
          ),
      ),
      [],
    );
    assert.equal(logs.match(/http:\/\/127\.0\.0\.1:/g)?.length, 1);
    assert.equal(logs.match(/\?token=/g)?.length, 1);
    console.log(
      JSON.stringify({
        passed: true,
        browser: await browser.version(),
        cues: await page.locator(".cue").count(),
        lines: await page.locator(".line").count(),
        waveform: true,
        axe: true,
        textEdit: true,
        rapidToggle: true,
        undo: true,
        drag: true,
        resize: true,
        splitMerge: true,
        import: true,
        timingReview: true,
        retimePassage: true,
        automaticTiming: true,
        trackManagement: true,
        trackDrag: true,
        selectionMerge: true,
        headResize: true,
        lineAndCueEditing: true,
        loop: true,
        reload: true,
        trackVisibility: true,
        cueWidth: true,
        scrubCoverage: true,
        marqueeSelection: true,
        groupOffset: true,
        quantizedOffset: true,
        inspectorConflicts: true,
        singleTextUndo: true,
        arrowScrub: true,
        keyboardAfterVolume: true,
        keyboardCheckbox: true,
        conflictRetry: true,
        conflictBanner: true,
        graphemeCount: true,
        batchDelete: true,
        laneLabelDrag: true,
      }),
    );
  } finally {
    await page?.close();
    await browser?.close();
    server.kill("SIGTERM");
    await fs.rm(work, { recursive: true, force: true });
  }
}

main().catch((error) => {
  console.error(error);
  process.exit(1);
});
