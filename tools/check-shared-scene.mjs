import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { webcrypto } from "node:crypto";
import { test } from "node:test";
import * as vm from "node:vm";

import {
  SharedSceneProvider,
  TimelineSceneProvider,
  activeDrawables,
  canonicalRational,
  drawableOutputs,
  exactNumber,
  expandPathFrame,
  inspectPlanRoots,
  inspectResult,
  inspectSnapshot,
  loadCapturedImage,
  maxRasterEnvelope,
  planPaint,
  projectPasses,
  rasterGrid,
  rationalFloat,
  reservePreviewRaster,
  sourceDrawId,
  sourcePassId,
  visible,
} from "../src/beatwright/preview/web/shared-scene.js";

const window = {
  exact_window: {
    start: { numerator: "1", denominator: "10" },
    end: { numerator: "2", denominator: "10" },
  },
};
const scene = {
  author_sha256: "a".repeat(64),
  plan_sha256: "b".repeat(64),
  drawables: [
    {
      id: "rect",
      center_ref: "center",
      opacity_ref: "alpha",
      width: 40,
      height: 20,
      fill: "#123456",
    },
  ],
};
const good = {
  format: "beatwright.exact_result",
  version: 1,
  author_sha256: scene.author_sha256,
  plan_sha256: scene.plan_sha256,
  results: [
    {
      query_index: 0,
      status: "success",
      values: [
        {
          output: "center",
          value: {
            type: "point",
            space: "canvas",
            x: "3ff0000000000000",
            y: "4000000000000000",
          },
        },
        {
          output: "alpha",
          value: { type: "scalar", bits: "3fe0000000000000" },
        },
      ],
    },
  ],
};
const result = (mutate) => {
  const copy = structuredClone(good);
  mutate(copy);
  return copy;
};

test("RAF float is encoded as its exact binary64 rational", () => {
  assert.deepEqual(
    { ...exactNumber(0.1) },
    { numerator: "3602879701896397", denominator: "36028797018963968" },
  );
});
test("exact times retain signed values and canonical thirds", () => {
  assert.deepEqual(
    { ...exactNumber(-0.1) },
    { numerator: "-3602879701896397", denominator: "36028797018963968" },
  );
  assert.equal(
    canonicalRational({ numerator: "1", denominator: "3" }).denominator,
    "3",
  );
  assert.throws(() => canonicalRational({ numerator: "2", denominator: "6" }));
});
test("exact rational float hints round huge and subnormal values", () => {
  const power = (bits) => 1n << BigInt(bits);
  const value = (n, d) => ({ numerator: String(n), denominator: String(d) });
  assert.equal(rationalFloat(value(power(1100) + 1n, power(1100) - 1n)), 1);
  assert.equal(rationalFloat(value(power(53) + 1n, power(53))), 1);
  assert.equal(rationalFloat(value(power(53) + 3n, power(53))), 1 + 2 ** -51);
  assert.equal(rationalFloat(value(1n, power(1075))), 0);
  assert.equal(rationalFloat(value(3n, power(1075))), 2 * Number.MIN_VALUE);
  assert.ok(Object.is(rationalFloat(value(-1n, power(1075))), -0));
  assert.equal(rationalFloat(value(power(4095), 1n)), null);
});
test("exact windows respect half-open and directional sides", () => {
  const start = window.exact_window.start;
  const end = window.exact_window.end;
  assert.equal(visible(window, start, null), true);
  assert.equal(visible(window, start, "left"), false);
  assert.equal(visible(window, end, null), false);
  assert.equal(visible(window, end, "left"), true);
  assert.equal(visible(window, exactNumber(0.1), null), true);
  assert.equal(visible(window, exactNumber(0.2), null), false);
});
test("sample requires ordered typed finite values from the same plan", () => {
  const frame = inspectResult(
    good,
    scene,
    scene.drawables,
    ["center", "alpha"],
    "canvas",
  );
  assert.equal(frame.length, 1);
  assert.equal(frame[0].x, 1);
  assert.equal(frame[0].opacity, 0.5);
  for (const bad of [
    result((r) => (r.plan_sha256 = "c".repeat(64))),
    result((r) => r.results[0].values.reverse()),
    result((r) => (r.results[0].values[0].value.space = "other")),
    result((r) => (r.results[0].values[1].value.bits = "7ff0000000000000")),
    result((r) => (r.results[0].values[1].value.bits = "3ff0000000000001")),
    result((r) => r.results.push(structuredClone(r.results[0]))),
  ])
    assert.throws(() =>
      inspectResult(bad, scene, scene.drawables, ["center", "alpha"], "canvas"),
    );
});

const exactWindow = (start, end) => ({
  start: { numerator: String(start), denominator: "1" },
  end: { numerator: String(end), denominator: "1" },
});
const sceneV2 = {
  format: "beatwright.draw_scene",
  version: 2,
  id: "scene",
  digest: "d".repeat(64),
  plan_sha256: scene.plan_sha256,
  author_sha256: scene.author_sha256,
  canvas: { width: 100, height: 100, space: "canvas" },
  start_ms: 0,
  end_ms: 20,
  exact_window: exactWindow(0, 20),
  plan: "{}",
  drawables: [
    { ...scene.drawables[0], kind: "rect", exact_window: exactWindow(0, 10) },
    {
      ...scene.drawables[0],
      id: "late",
      center_ref: "late_center",
      opacity_ref: "late_alpha",
      kind: "rect",
      exact_window: exactWindow(10, 20),
    },
  ],
  outputs: ["center", "alpha", "late_center", "late_alpha"],
};

test("v2 validates exact per-draw windows and envelope", () => {
  assert.deepEqual(
    Array.from(inspectSnapshot(sceneV2, { id: "scene" })),
    sceneV2.outputs,
  );
  for (const bad of [
    { ...sceneV2, version: 3 },
    { ...sceneV2, end_ms: 21 },
    { ...sceneV2, exact_window: exactWindow(0, 21) },
    {
      ...sceneV2,
      drawables: sceneV2.drawables.map((item, index) =>
        index ? item : { ...item, exact_window: exactWindow(10, 0) },
      ),
    },
    {
      ...sceneV2,
      drawables: sceneV2.drawables.map((item, index) =>
        index
          ? item
          : { ...item, exact_window: { ...item.exact_window, extra: true } },
      ),
    },
    {
      ...sceneV2,
      drawables: sceneV2.drawables.map((item, index) =>
        index
          ? item
          : { ...item, exact_window: exactWindow(0, 10), extra: true },
      ),
    },
    {
      ...sceneV2,
      drawables: sceneV2.drawables.map((item, index) =>
        index ? item : { ...item, exact_window: undefined },
      ),
    },
  ])
    assert.throws(() => inspectSnapshot(bad, { id: "scene" }));
  const v1 = { ...sceneV2, version: 1, drawables: [], outputs: [] };
  assert.deepEqual(Array.from(inspectSnapshot(v1, { id: "scene" })), []);
  assert.throws(() =>
    inspectSnapshot({ ...v1, drawables: sceneV2.drawables }, { id: "scene" }),
  );
  const empty = {
    ...sceneV2,
    drawables: [],
    outputs: [],
    start_ms: 0,
    end_ms: 0,
    exact_window: exactWindow(0, 0),
  };
  assert.deepEqual(Array.from(inspectSnapshot(empty, { id: "scene" })), []);
});

test("active roots follow exact boundary sides and first use", () => {
  const at = (t, side = null) =>
    activeDrawables(sceneV2, { numerator: String(t), denominator: "1" }, side);
  assert.deepEqual(Array.from(drawableOutputs(at(10))), [
    "late_center",
    "late_alpha",
  ]);
  assert.deepEqual(Array.from(drawableOutputs(at(10, "left"))), [
    "center",
    "alpha",
  ]);
  assert.equal(at(0, "left").length, 0);
  assert.equal(at(20).length, 0);
  assert.equal(at(20, "left").length, 1);
});

test("selection cache has one handle and concurrent samples serialize", async () => {
  const events = [];
  let live = 0;
  let maximum = 0;
  const evaluator = {
    async select(_plan, outputs) {
      events.push(`select:${outputs.join(",")}`);
      live++;
      maximum = Math.max(maximum, live);
      return { outputs };
    },
    async sample(selection) {
      events.push(`sample:${selection.outputs.join(",")}`);
      await new Promise((resolve) => setTimeout(resolve, 1));
      const values = selection.outputs.map((output) => ({
        output,
        value: output.includes("alpha")
          ? { type: "scalar", bits: "3ff0000000000000" }
          : {
              type: "point",
              space: "canvas",
              x: "3ff0000000000000",
              y: "4000000000000000",
            },
      }));
      return new TextEncoder().encode(
        JSON.stringify({
          ...good,
          results: [{ query_index: 0, status: "success", values }],
        }),
      );
    },
    async drop(handle) {
      events.push(`drop:${handle.outputs.join(",")}`);
      live--;
    },
    close() {
      events.push("close");
    },
  };
  const provider = new SharedSceneProvider(
    evaluator,
    [{ scene: sceneV2, plan: {}, selection: null, selectedOutputs: null }],
    {},
    "build",
  );
  const mutableTime = { numerator: "15", denominator: "1" };
  const pending = Promise.all([
    provider.sampleExact({ numerator: "5", denominator: "1" }),
    provider.sampleExact(mutableTime),
  ]);
  mutableTime.numerator = "5";
  const [first, second] = await pending;
  assert.deepEqual(
    Array.from(first.drawables, (item) => item.id),
    ["rect"],
  );
  assert.deepEqual(
    Array.from(second.drawables, (item) => item.id),
    ["late"],
  );
  assert.equal(maximum, 1);
  assert.deepEqual(events.slice(0, 3), [
    "select:center,alpha",
    "sample:center,alpha",
    "drop:center,alpha",
  ]);
  const count = events.length;
  await provider.sampleExact({ numerator: "16", denominator: "1" });
  assert.equal(events[count], "sample:late_center,late_alpha");
  provider.close();
  assert.equal(events.at(-1), "close");
});

test("close terminates an in-flight evaluator and rejects queued samples", async () => {
  let rejectEvaluation;
  let evaluating;
  const started = new Promise((resolve) => {
    evaluating = resolve;
  });
  const events = [];
  const evaluator = {
    async select(_plan, outputs) {
      return { outputs };
    },
    sample() {
      evaluating();
      return new Promise((_resolve, reject) => {
        rejectEvaluation = reject;
      });
    },
    close() {
      events.push("close");
      rejectEvaluation(Error("closed"));
    },
  };
  const provider = new SharedSceneProvider(
    evaluator,
    [{ scene: sceneV2, plan: {}, selection: null, selectedOutputs: null }],
    {},
    "build",
  );
  const first = provider.sampleExact({ numerator: "5", denominator: "1" });
  const queued = provider.sampleExact({ numerator: "15", denominator: "1" });
  await started;
  provider.close();
  assert.deepEqual(events, ["close"]);
  await assert.rejects(first);
  await assert.rejects(queued);
});

test("empty and gap frames never invoke evaluator", async () => {
  const evaluator = {
    select() {
      throw Error("unexpected selection");
    },
    close() {},
  };
  const gapScene = {
    ...sceneV2,
    end_ms: 30,
    exact_window: exactWindow(0, 30),
    drawables: [
      sceneV2.drawables[0],
      { ...sceneV2.drawables[1], exact_window: exactWindow(20, 30) },
    ],
  };
  const provider = new SharedSceneProvider(
    evaluator,
    [{ scene: gapScene, plan: {}, selection: null, selectedOutputs: null }],
    {},
    "build",
  );
  assert.deepEqual(
    Array.from(
      (await provider.sampleExact({ numerator: "15", denominator: "1" }))
        .drawables,
    ),
    [],
  );
  provider.close();
  await provider.operations;
  const empty = { ...sceneV2, drawables: [], exact_window: exactWindow(0, 0) };
  const emptyProvider = new SharedSceneProvider(
    evaluator,
    [{ scene: empty, plan: {}, selection: null, selectedOutputs: null }],
    {},
    "build",
  );
  assert.deepEqual(
    Array.from(
      (await emptyProvider.sampleExact({ numerator: "0", denominator: "1" }))
        .drawables,
    ),
    [],
  );
});

const v3Asset = {
  source_ref: `sha256:${"a".repeat(64)}`,
  capture_sha256: "c".repeat(64),
  pixel_width: 4,
  pixel_height: 2,
};
const v3 = {
  ...sceneV2,
  version: 3,
  drawables: [
    {
      id: "sheared",
      kind: "rect",
      map_ref: "rect_map",
      opacity_ref: "alpha",
      local_space: "rect_local",
      width: 40,
      height: 20,
      exact_window: exactWindow(0, 10),
      source_path: ["sheared"],
      fill: "#123456",
    },
    {
      id: sourceDrawId(["clip", "art"]),
      kind: "image",
      map_ref: "image_map",
      opacity_ref: "image_alpha",
      local_space: "image_local",
      width: 8,
      height: 4,
      exact_window: exactWindow(10, 20),
      source_path: ["clip", "art"],
      asset: v3Asset,
    },
  ],
  outputs: ["rect_map", "alpha", "image_map", "image_alpha"],
};
const bits = (number) => {
  const view = new DataView(new ArrayBuffer(8));
  view.setFloat64(0, number, false);
  return view.getBigUint64(0, false).toString(16).padStart(16, "0");
};

test("v3 validates affine rows, image capture and complete root types", () => {
  assert.deepEqual(
    Array.from(inspectSnapshot(v3, { id: "scene" })),
    v3.outputs,
  );
  for (const change of [
    { id: "art" },
    { source_path: ["other", "art"] },
    { source_path: [] },
    { asset: { ...v3Asset, pixel_width: 4 * 1024 * 1024 + 1 } },
    { asset: { ...v3Asset, capture_sha256: "bad" } },
    { fill: "#ffffff" },
  ]) {
    const bad = {
      ...v3,
      drawables: [v3.drawables[0], { ...v3.drawables[1], ...change }],
    };
    assert.throws(() => inspectSnapshot(bad, { id: "scene" }));
  }
  const plan = {
    instructions: [
      {
        id: "rect_map",
        type: { kind: "map", source: "rect_local", destination: "canvas" },
      },
      { id: "alpha", type: { kind: "scalar" } },
      {
        id: "image_map",
        type: { kind: "map", source: "image_local", destination: "canvas" },
      },
      { id: "image_alpha", type: { kind: "scalar" } },
    ],
  };
  assert.doesNotThrow(() => inspectPlanRoots(plan, v3));
  const badPlan = structuredClone(plan);
  badPlan.instructions[2].type.source = "wrong";
  assert.throws(() => inspectPlanRoots(badPlan, v3));
  assert.equal(sourceDrawId(["@bw/raw"]), "@bw/global/a_7_4062772f726177");
  assert.equal(sourceDrawId(["あ", "art"]), "@bw/instance/a_3_e38182_3_617274");
});

test("v3 typed map values paint with shear and centered image geometry", () => {
  const result = {
    ...good,
    results: [
      {
        query_index: 0,
        status: "success",
        values: [
          {
            output: "rect_map",
            value: {
              type: "map",
              source: "rect_local",
              destination: "canvas",
              a: bits(1),
              b: bits(0),
              c: bits(0.25),
              d: bits(1),
              tx: bits(50),
              ty: bits(60),
            },
          },
          { output: "alpha", value: { type: "scalar", bits: bits(0.5) } },
          {
            output: "image_map",
            value: {
              type: "map",
              source: "image_local",
              destination: "canvas",
              a: bits(1),
              b: bits(0.5),
              c: bits(0),
              d: bits(1),
              tx: bits(70),
              ty: bits(80),
            },
          },
          { output: "image_alpha", value: { type: "scalar", bits: bits(1) } },
        ],
      },
    ],
  };
  const frame = inspectResult(result, v3, v3.drawables, v3.outputs, "canvas");
  assert.equal(frame[0].map.c, 0.25);
  const calls = [];
  const ctx = {
    save() {
      calls.push(["save"]);
    },
    restore() {
      calls.push(["restore"]);
    },
    transform(...args) {
      calls.push(["transform", ...args]);
    },
    fillRect(...args) {
      calls.push(["fillRect", ...args]);
    },
    drawImage(...args) {
      calls.push(["drawImage", ...args]);
    },
  };
  const canvas = {
    width: 100,
    height: 100,
    getContext() {
      return ctx;
    },
  };
  const image = { width: 4, height: 2 };
  const provider = new SharedSceneProvider(
    { close() {} },
    [{ scene: v3 }],
    canvas,
    "build",
    new Map([[v3Asset.capture_sha256, image]]),
  );
  provider.paint({ drawables: frame });
  assert.ok(calls.some((call) => call[0] === "transform" && call[3] === 0.25));
  assert.ok(
    calls.some(
      (call) =>
        call[0] === "drawImage" &&
        call[1] === image &&
        call[2] === -4 &&
        call[3] === -2,
    ),
  );
  const before = calls.length;
  provider.images.clear();
  assert.throws(() => provider.paint({ drawables: frame }));
  assert.equal(calls.length, before);
  const broken = structuredClone(result);
  broken.results[0].values[2].value.destination = "wrong";
  assert.throws(() =>
    inspectResult(broken, v3, v3.drawables, v3.outputs, "canvas"),
  );
});

test("captured image load verifies bytes and dimensions before use", async () => {
  const bytes = new Uint8Array(33);
  bytes.set([137, 80, 78, 71, 13, 10, 26, 10]);
  bytes.set([0, 0, 0, 13, 73, 72, 68, 82], 8);
  bytes.set([0, 0, 0, 4, 0, 0, 0, 2, 8, 6, 0, 0, 0], 16);
  const digest = Buffer.from(
    await webcrypto.subtle.digest("SHA-256", bytes),
  ).toString("hex");
  const asset = { ...v3Asset, capture_sha256: digest };
  const requests = [];
  let decoded = 0;
  let closed = 0;
  globalThis.Blob = Blob;
  globalThis.fetch = async (url, options) => {
    requests.push({ url, options });
    let sent = false;
    return {
      ok: true,
      body: {
        getReader() {
          return {
            async read() {
              if (sent) return { done: true };
              sent = true;
              return { done: false, value: bytes };
            },
            async cancel() {},
          };
        },
      },
    };
  };
  globalThis.createImageBitmap = async (_blob, options) => {
    assert.deepEqual(
      { ...options },
      { colorSpaceConversion: "none", premultiplyAlpha: "none" },
    );
    decoded++;
    return {
      width: 4,
      height: 2,
      close() {
        closed++;
      },
    };
  };
  const controller = new AbortController();
  const loaded = await loadCapturedImage(
    asset,
    "build-id",
    controller.signal,
    1024,
  );
  assert.equal(loaded.bytes, bytes.length);
  assert.equal(decoded, 1);
  assert.equal(requests[0].url, `/api/assets/${digest}?build=build-id`);
  assert.equal(requests[0].options.cache, "no-store");
  await assert.rejects(
    loadCapturedImage(
      { ...asset, capture_sha256: "f".repeat(64) },
      "build-id",
      controller.signal,
      1024,
    ),
  );
  assert.equal(decoded, 1);
  await assert.rejects(
    loadCapturedImage(asset, "build-id", controller.signal, 2),
  );
  assert.equal(decoded, 1);
  await assert.rejects(
    loadCapturedImage(
      { ...asset, pixel_width: 5 },
      "build-id",
      controller.signal,
      1024,
    ),
  );
  assert.equal(decoded, 1);
  assert.equal(closed, 0);
  const large = bytes.slice();
  large.set([0, 0, 16, 0], 16);
  large.set([0, 0, 16, 0], 20);
  const largeDigest = Buffer.from(
    await webcrypto.subtle.digest("SHA-256", large),
  ).toString("hex");
  globalThis.fetch = async () => ({
    ok: true,
    body: {
      getReader() {
        let sent = false;
        return {
          async read() {
            if (sent) return { done: true };
            sent = true;
            return { done: false, value: large };
          },
          async cancel() {},
        };
      },
    },
  });
  await assert.rejects(
    loadCapturedImage(
      { ...asset, capture_sha256: largeDigest },
      "build-id",
      controller.signal,
      1024,
    ),
  );
  assert.equal(decoded, 1);
});

function v4Scene() {
  const drawable = (element, path, color) => {
    const { fill, ...geometry } = element;
    return {
      ...geometry,
      id: sourceDrawId(path),
      source_path: path,
      color_ref: color,
    };
  };
  const pass = (path, first, end, parent) => ({
    id: sourcePassId(path),
    source_path: path,
    parent_id: parent,
    first,
    end,
    bounds: { x: -1, y: 1, width: 20, height: 30 },
    opacity_ref: path.at(-1) + "_opacity",
  });
  return {
    ...v3,
    version: 4,
    drawables: [
      drawable(v3.drawables[0], ["ensemble", "back"], "ink"),
      drawable(v3.drawables[1], ["ensemble", "solo", "art"], "tint"),
    ],
    composition: {
      profile: "encoded_srgb_source_over_v1",
      passes: [
        pass(["ensemble"], 0, 2, null),
        pass(["ensemble", "solo"], 1, 2, sourcePassId(["ensemble"])),
      ],
    },
    outputs: [
      "ensemble_opacity",
      "rect_map",
      "alpha",
      "ink",
      "solo_opacity",
      "image_map",
      "image_alpha",
      "tint",
    ],
  };
}
test("v4 validates pass ancestry, contiguous leaves, bounds, profile, and root order", () => {
  const scene = v4Scene();
  assert.deepEqual(Array.from(inspectSnapshot(scene, scene)), scene.outputs);
  const active = activeDrawables(scene, exactNumber(10), "right");
  const passes = projectPasses(scene, active);
  assert.deepEqual(
    Array.from(passes, (p) => [p.first, p.end]),
    [
      [0, 1],
      [0, 1],
    ],
  );
  assert.deepEqual(Array.from(drawableOutputs(active, passes)), [
    "ensemble_opacity",
    "solo_opacity",
    "image_map",
    "image_alpha",
    "tint",
  ]);
  for (const mutate of [
    (s) => (s.composition.profile = "linear_srgb"),
    (s) => {
      s.canvas = { ...s.canvas, width: 4096, height: 4096 };
    },
    (s) => (s.composition.extra = true),
    (s) => s.composition.passes.reverse(),
    (s) => (s.composition.passes[0].end = 1),
    (s) => (s.composition.passes[1].parent_id = null),
    (s) => (s.composition.passes[1].id = s.drawables[1].id),
    (s) => (s.composition.passes[1].bounds.width = 0),
    (s) => (s.composition.passes[1].bounds.y = 0.5),
    (s) => (s.composition.passes[1].bounds.x = -16385),
    (s) => (s.drawables[0].fill = "#ffffff"),
    (s) => delete s.drawables[1].color_ref,
    (s) => s.outputs.reverse(),
  ]) {
    const bad = v4Scene();
    mutate(bad);
    assert.throws(() => inspectSnapshot(bad, bad));
  }
  const nested = v4Scene();
  const path = Array.from({ length: 10 }, (_, i) => String(i));
  nested.drawables = [
    { ...nested.drawables[0], id: sourceDrawId(path), source_path: path },
  ];
  nested.composition.passes = path.slice(0, -1).map((_, i) => {
    const p = path.slice(0, i + 1);
    return {
      ...scene.composition.passes[0],
      first: 0,
      end: 1,
      source_path: p,
      id: sourcePassId(p),
      parent_id: i ? sourcePassId(path.slice(0, i)) : null,
    };
  });
  nested.start_ms = 0;
  nested.end_ms = 10;
  nested.exact_window = exactWindow(0, 10);
  nested.outputs = Array.from(
    drawableOutputs(nested.drawables, nested.composition.passes),
  );
  assert.throws(() => inspectSnapshot(nested, nested), /depth/);
  nested.composition.passes.pop();
  assert.doesNotThrow(() => inspectSnapshot(nested, nested));
});

test("v4 requires encoded color roots and decodes ordered pass opacity and straight RGBA", () => {
  const scene = v4Scene();
  const active = [scene.drawables[1]];
  const passes = projectPasses(scene, active);
  const outputs = Array.from(drawableOutputs(active, passes));
  const color = {
    type: "color",
    space: "encoded_srgb",
    r: bits(0.25),
    g: bits(0.5),
    b: bits(1),
    a: bits(0.8),
  };
  const matrix = {
    type: "map",
    source: "image_local",
    destination: "canvas",
    ...Object.fromEntries(
      ["a", "b", "c", "d", "tx", "ty"].map((key, i) => [key, bits(i)]),
    ),
  };
  const values = outputs.map((output) => ({
    output,
    value:
      output === "tint"
        ? color
        : output === "image_map"
          ? matrix
          : { type: "scalar", bits: bits(0.5) },
  }));
  const result = {
    ...good,
    results: [{ query_index: 0, status: "success", values }],
  };
  const framePasses = [];
  const rows = inspectResult(
    result,
    scene,
    active,
    outputs,
    "canvas",
    passes,
    framePasses,
    2,
  );
  assert.deepEqual(
    { ...rows[0].color },
    { space: "encoded_srgb", r: 0.25, g: 0.5, b: 1, a: 0.8 },
  );
  assert.deepEqual(
    framePasses.map((p) => [p.id, p.first, p.end, p.opacity]),
    Array.from(passes, (p) => [p.id, 2, 3, 0.5]),
  );
  const plan = {
    instructions: scene.outputs.map((id) => ({
      id,
      type: id.endsWith("_map")
        ? {
            kind: "map",
            source: id.startsWith("rect") ? "rect_local" : "image_local",
            destination: "canvas",
          }
        : ["ink", "tint"].includes(id)
          ? { kind: "color", color_space: "encoded_srgb" }
          : { kind: "scalar" },
    })),
  };
  inspectPlanRoots(plan, scene);
  plan.instructions.find((i) => i.id === "tint").type.color_space =
    "linear_srgb";
  assert.throws(() => inspectPlanRoots(plan, scene));
  for (const modify of [
    (v) => (v.at(-1).value.a = bits(1.01)),
    (v) => (v.at(-1).value.space = "linear_srgb"),
    (v) => (v.at(-1).value.x = bits(1)),
    (v) => (v[0].value.bits = bits(-1)),
  ]) {
    const copy = structuredClone(result);
    modify(copy.results[0].values);
    assert.throws(() =>
      inspectResult(copy, scene, active, outputs, "canvas", passes, []),
    );
  }
});

test("composition charges nested clipped bounds, source-size tint scratch, and sibling work before allocation", () => {
  const stats = () => ({
    peak_charged_pixels: 0,
    pass_work_pixels: 0,
    tint_work_pixels: 0,
  });
  const pass = (first, end, x, y, width, height) => ({
    first,
    end,
    opacity: 0.5,
    bounds: { x, y, width, height },
  });
  const img = { kind: "image", asset: v3Asset, color: { r: 0.5, g: 1, b: 1 } };
  const frame = {
    drawables: [img],
    passes: [pass(0, 1, -2, -2, 8, 8), pass(0, 1, 4, 4, 6, 6)],
  };
  const measurements = stats();
  const plan = planPaint(frame, 10, 10, measurements);
  assert.equal(plan.children[0].children[0].bounds.width, 2);
  assert.deepEqual(measurements, {
    peak_charged_pixels: 156,
    pass_work_pixels: 40,
    tint_work_pixels: 8,
  });
  frame.passes[1].bounds.x = 17;
  const hidden = stats();
  planPaint(frame, 10, 10, hidden);
  assert.equal(hidden.peak_charged_pixels, 136);
  assert.throws(() => planPaint(frame, 4096, 4096, stats()), /live surface/);
  const work = {
    drawables: Array.from({ length: 9 }, () => img),
    passes: Array.from({ length: 9 }, (_, i) =>
      pass(i, i + 1, 0, 0, 2048, 2048),
    ),
  };
  assert.throws(() => planPaint(work, 2048, 2048, stats()), /work budget/);
  const large = {
    ...img,
    asset: { ...v3Asset, pixel_width: 2048, pixel_height: 2048 },
  };
  const alternating = {
    passes: [],
    drawables: Array.from({ length: 9 }, (_, i) => ({
      ...large,
      color: { ...large.color, r: i % 2 ? 0.2 : 0.8 },
    })),
  };
  assert.throws(
    () => planPaint(alternating, 10, 10, stats()),
    /image preparation work budget/,
  );
  const repeat = stats();
  planPaint(
    { ...alternating, drawables: alternating.drawables.map(() => large) },
    10,
    10,
    repeat,
  );
  assert.equal(repeat.tint_work_pixels, 2048 * 2048);
  const neutral = { ...large, color: { r: 1, g: 1, b: 1 } };
  const legacy = { ...large };
  delete legacy.color;
  const admission = stats();
  planPaint(
    { drawables: [neutral, legacy, neutral], passes: [] },
    4096,
    3072,
    admission,
  );
  assert.equal(admission.peak_charged_pixels, 16 * 1024 * 1024);
  assert.equal(admission.tint_work_pixels, 4 * 1024 * 1024);
  assert.throws(
    () =>
      planPaint(
        { drawables: [neutral, large], passes: [] },
        4096,
        3072,
        stats(),
      ),
    /live surface/,
  );
  const swapped = Array.from({ length: 9 }, (_, i) => ({
    ...neutral,
    asset: { ...neutral.asset, capture_sha256: i % 2 ? "one" : "two" },
  }));
  assert.throws(
    () => planPaint({ drawables: swapped, passes: [] }, 64, 64, stats()),
    /image preparation work budget/,
  );
  // A larger pass can still reuse the cached surface without readback.
  // A still larger pass evicts it, forcing another copy.
  const cached = stats();
  planPaint(
    { drawables: [large, large], passes: [pass(1, 2, 0, 0, 2048, 2048)] },
    4096,
    2048,
    cached,
  );
  assert.equal(cached.tint_work_pixels, 2048 * 2048);
  const evicted = stats();
  planPaint(
    {
      drawables: [neutral, legacy, neutral],
      passes: [pass(1, 2, 0, 0, 3072, 2048)],
    },
    3072,
    3072,
    evicted,
  );
  assert.equal(evicted.tint_work_pixels, 2 * 2048 * 2048);
});

test("v4 paint commits once and disposes nested and tint surfaces through failure and close", () => {
  const allocated = [];
  const tinted = [];
  let sourceCopies = 0;
  let fail = false;
  let commits = 0;
  const previous = globalThis.OffscreenCanvas;
  globalThis.OffscreenCanvas = class {
    constructor(width, height) {
      this.width = width;
      this.height = height;
      allocated.push(this);
    }
    getContext() {
      return {
        translate() {},
        save() {},
        restore() {},
        transform() {},
        fillRect() {},
        drawImage() {
          if (this.globalCompositeOperation === "copy") sourceCopies++;
        },
        getImageData() {
          if (fail) throw Error("injected tint readback failure");
          return { data: Uint8ClampedArray.from([121, 200, 70, 40]) };
        },
        putImageData(pixels) {
          tinted.push(Array.from(pixels.data));
        },
      };
    }
  };
  const scene = v4Scene();
  const canvas = {
    width: 100,
    height: 100,
    getContext() {
      return {
        drawImage() {
          commits++;
        },
      };
    },
  };
  const provider = new SharedSceneProvider(
    { close() {} },
    [{ scene }],
    canvas,
    "build",
    new Map([[v3Asset.capture_sha256, {}]]),
  );
  const drawable = {
    ...scene.drawables[1],
    map: { a: 1, b: 0, c: 0, d: 1, tx: 0, ty: 0 },
    opacity: 0.7,
    color: { r: 0.5, g: 0.25, b: 0, a: 0.4, space: "encoded_srgb" },
  };
  const frame = {
    composition_profile: scene.composition.profile,
    drawables: [drawable],
    passes: scene.composition.passes.map((p) => ({
      ...p,
      first: 0,
      end: 1,
      opacity: 0.5,
    })),
  };
  try {
    provider.paint(frame);
    assert.equal(commits, 1);
    assert.deepEqual(tinted, [[61, 50, 0, 40]]);
    assert.equal(provider.paintResources().live_tint_pixels, 8);
    assert.equal(provider.paintResources().live_staging_pixels, 10000);
    assert.equal(provider.paintResources().live_pass_pixels, 0);
    assert.equal(provider.paintResources().tint_readback_pixels, 8);
    provider.paint(frame);
    assert.equal(provider.paintResources().tint_readback_pixels, 0);
    const next = {
      ...frame,
      drawables: [{ ...drawable, color: { ...drawable.color, r: 0.25 } }],
    };
    fail = true;
    assert.throws(() => provider.paint(next), /injected/);
    assert.equal(commits, 2);
    assert.equal(provider.lastFrame, frame);
    assert(allocated.every((s) => s.width === 0 && s.height === 0));
    fail = false;
    provider.paint(next);
    assert.deepEqual(tinted.at(-1), [30, 50, 0, 40]);
    assert.equal(commits, 3);
    const white = {
      ...drawable,
      color: { ...drawable.color, r: 1, g: 1, b: 1 },
    };
    const neutral = { ...frame, drawables: [white] };
    const beforeNeutral = sourceCopies;
    provider.paint(neutral);
    const alphaOnly = {
      ...neutral,
      drawables: [{ ...white, color: { ...white.color, a: 0.1 } }],
    };
    provider.paint(alphaOnly);
    assert.equal(sourceCopies, beforeNeutral + 1);
    assert.equal(provider.paintResources().tint_readback_pixels, 0);
    assert.equal(provider.paintResources().tint_work_pixels, 8);
    assert.equal(provider.paintResources().live_tint_pixels, 8);
    const names = ["d".repeat(64), "e".repeat(64)];
    for (const name of names) provider.images.set(name, {});
    const oversized = {
      ...frame,
      passes: [],
      drawables: Array.from({ length: 9 }, (_, i) => ({
        ...white,
        asset: {
          ...v3Asset,
          capture_sha256: names[i % 2],
          pixel_width: 2048,
          pixel_height: 2048,
        },
      })),
    };
    const beforeFailure = allocated.length;
    assert.throws(
      () => provider.paint(oversized),
      /image preparation work budget/,
    );
    assert.equal(allocated.length, beforeFailure);
    assert.equal(provider.lastFrame, alphaOnly);
    assert.equal(commits, 5);
    assert(allocated.every((s) => s.width === 0 && s.height === 0));
  } finally {
    provider.close();
    if (previous) globalThis.OffscreenCanvas = previous;
    else delete globalThis.OffscreenCanvas;
  }
  for (const key of [
    "live_pass_pixels",
    "live_tint_pixels",
    "live_staging_pixels",
  ])
    assert.equal(provider.paintResources()[key], 0);
  assert(allocated.every((s) => s.width === 0 && s.height === 0));
});

test("prepared raster selects exact step states and publishes a validated detached backing", async () => {
  const originalFetch = globalThis.fetch;
  globalThis.AbortSignal = AbortSignal;
  globalThis.URLSearchParams = URLSearchParams;
  globalThis.Uint8Array = Uint8Array;
  globalThis.Uint8ClampedArray = Uint8ClampedArray;
  globalThis.ImageData = class {
    constructor(data, width, height) {
      Object.assign(this, { data, width, height });
    }
  };
  let exact = { numerator: "1", denominator: "1" };
  const exactWindow = {
    start: { numerator: "0", denominator: "1" },
    end: { numerator: "2", denominator: "1" },
  };
  const rect = {
    id: "rect",
    kind: "rect",
    exact_window: {
      start: { numerator: "1", denominator: "2" },
      end: { numerator: "7", denominator: "4" },
    },
    source_path: ["outer", "inner", "rect"],
  };
  const passes = [
    { id: "outer", parent_id: null, first: 0, end: 1 },
    { id: "inner", parent_id: "outer", first: 0, end: 1 },
  ];
  const scene = {
    id: "scene",
    version: 4,
    digest: "a".repeat(64),
    plan_sha256: "b".repeat(64),
    exact_window: exactWindow,
    canvas: { space: "canvas", width: 4, height: 4 },
    drawables: [rect],
    composition: { passes },
  };
  const events = [];
  const engine = { bundle: "test" };
  const bits = (value) => {
    const bytes = Buffer.alloc(8);
    bytes.writeDoubleBE(value);
    return bytes.toString("hex");
  };
  let loseAfterWrite = false;
  let color = [0, 0, 255, 255];
  const allocatedAreas = [];
  const paint = (width, height) => {
    const surface = {
      get width() {
        return width;
      },
      set width(value) {
        width = value;
        allocatedAreas.push(width * height);
      },
      get height() {
        return height;
      },
      set height(value) {
        height = value;
        allocatedAreas.push(width * height);
      },
      style: {},
      dataset: {},
      cloneNode: () => paint(width, height),
    };
    surface.getContext = () => {
      let written = false;
      return {
        isContextLost: () => loseAfterWrite && written,
        putImageData(image, x, y) {
          written = true;
          surface.pixel = [...image.data.slice(0, 4)];
          events.push(["paint", image.width, image.height, x, y]);
        },
      };
    };
    return surface;
  };
  const geometry = (width, height) => ({
    x: 0,
    y: 0,
    width,
    height,
    stride: 4 * width,
  });
  const operator = {
    kind: "rectangle",
    provenance: {
      build: "build",
      scene: "scene",
      frame_index: 0,
      item_id: "rect",
      source_path: rect.source_path,
    },
    source_identity: "test-rectangle",
    logical_edges_f64_bits: [0, 0, 1, 1].map(bits),
    destination: [0, 0, 1, 1],
    rgba: [255, 0, 0, 255],
    opacity: 255,
  };
  const map = { a: 1, b: 0, c: 0, d: 1, tx: 0.5, ty: 0.5 };
  const firstCut = { numerator: "1", denominator: "1" };
  const secondCut = {
    numerator: "9007199254740993",
    denominator: "9007199254740992",
  };
  const states = [firstCut, secondCut].map((cut, index) => {
    const x = index + 1;
    return {
      cut,
      map: { ...map, tx: x + 0.5 },
      operator: {
        ...operator,
        logical_edges_f64_bits: [x, 0, x + 1, 1].map(bits),
        destination: [x, 0, 1, 1],
      },
    };
  });
  const groups = (layers, buildGroup) =>
    passes.reduceRight(
      (children, pass) => [buildGroup(pass, children)],
      layers,
    );
  let motion = false;
  let changeAlternatives;
  let selected = operator;
  let side = null;
  let width = 4,
    height = 4;
  const readGrid = () => ({ cssWidth: width, cssHeight: height, dpr: 1 });
  let identity, grid;
  let mutate = false;
  globalThis.fetch = async (url) => {
    const { pathname, searchParams } = new URL(url, "http://localhost");
    const profile = "beatwright.prepared_raster_preview_v1";
    if (pathname.endsWith("/raster-preparation")) {
      grid = {
        logical: [4, 4],
        backing: [width, height],
        css: [width, height].map(bits),
        dpr: bits(1),
      };
      const preparation_json = JSON.stringify({
        build_id: "build",
        profile: "experimental_encoded_straight_byte_source_over_v1",
        engine,
        grid,
        scenes: [
          {
            scene_id: scene.id,
            version: 4,
            manifest_sha256: scene.digest,
            plan_sha256: scene.plan_sha256,
            snapshot_sha256: "c".repeat(64),
            canvas: ["canvas", 4, 4],
          },
        ],
        membership: [
          {
            rows: [
              {
                id: rect.id,
                window: [rect.exact_window.start, rect.exact_window.end],
                map,
              },
            ],
            passes,
            operators: groups([operator], (pass, children) => ({
              kind: "group",
              provenance: { ...operator.provenance, item_id: pass.id },
              clip: [0, 0, width, height],
              opacity: 128,
              children,
            })),
            ...(motion
              ? {
                  alternatives: (changeAlternatives ?? ((value) => value))(
                    structuredClone([{ id: rect.id, states }]),
                  ),
                }
              : {}),
          },
        ],
      });
      identity = Buffer.from(
        await webcrypto.subtle.digest("SHA-256", Buffer.from(preparation_json)),
      ).toString("hex");
      events.push(["prepare", width]);
      return Response.json({
        profile,
        preparation: { identity },
        preparation_json,
      });
    }
    assert.equal(searchParams.get("preparation"), identity);
    assert.equal(searchParams.get("numerator"), exact.numerator);
    assert.equal(searchParams.get("denominator"), exact.denominator);
    assert.equal(searchParams.get("side"), side);
    events.push(["sample", width]);
    return Response.json({
      profile,
      preparation: identity,
      build_id: "build",
      snapshot_identity: "d".repeat(64),
      engine,
      time: exact,
      side,
      request: {
        op: "request",
        version: 1,
        profile: "straight-encoded-v1",
        geometry: geometry(width, height),
        layers: selected
          ? groups(
              [
                {
                  type: "rectangle",
                  opacity: mutate ? 254 : 255,
                  clip: null,
                  identity: selected.source_identity,
                  grid,
                  edges: selected.logical_edges_f64_bits,
                  rgba: selected.rgba,
                  destination: {
                    ...geometry(1, 1),
                    x: selected.destination[0],
                  },
                },
              ],
              (_, children) => ({
                type: "group",
                opacity: 128,
                clip: geometry(width, height),
                children,
              }),
            )
          : [],
      },
    });
  };
  const controller = new AbortController();
  const canvas = paint(width, 4);
  canvas.isConnected = true;
  canvas.pixel = [255, 0, 0, 255];
  const provider = new SharedSceneProvider(
    {
      async rasterFrame(payload, size) {
        events.push(["wasm", width]);
        assert.equal(
          JSON.parse(new TextDecoder().decode(payload)).geometry.width,
          width,
        );
        const bytes = new Uint8Array(size);
        bytes.set(color);
        return { bytes, geometry: geometry(width, height) };
      },
      close() {},
    },
    [{ scene }],
    canvas,
    "build",
    new Map(),
    controller,
  );
  const replaceCanvas = (next, old) => {
    assert.equal(old, provider.canvas);
    assert.equal(next.width, width);
    events.push(["swap"]);
  };
  try {
    const grid = rasterGrid(readGrid);
    const prepared = await provider.prepareRaster(
      grid,
      engine,
      controller.signal,
    );
    provider.raster = {
      readGrid,
      replaceCanvas,
      identity: engine,
      prepared,
      grid,
    };
    loseAfterWrite = true;
    const awaitedFirst = await provider.sampleExact(exact);
    assert.throws(
      () => provider.paint(awaitedFirst),
      /raster Canvas surface lost/,
    );
    assert.equal(provider.canvas, canvas);
    assert.deepEqual(canvas.pixel, [255, 0, 0, 255]);
    assert.equal(canvas.width, 4);
    assert.equal(provider.lastFrame, null);
    loseAfterWrite = false;
    events.splice(1);
    const first = await provider.sampleExact(exact);
    provider.paint(first);
    const firstDisplay = provider.canvas;
    assert.notEqual(firstDisplay, canvas);
    assert.equal(provider.paintResources().live_raster_surface_bytes, 64);
    assert.equal(first.pixels, null);
    width = 6;
    mutate = true;
    await assert.rejects(provider.sampleExact(exact), /disagrees/);
    assert.equal(provider.canvas, firstDisplay);
    assert.equal(firstDisplay.width, 4);
    assert.equal(provider.lastFrame, first);
    mutate = false;
    provider.paint(await provider.sampleExact(exact));
    assert.deepEqual(events, [
      ["prepare", 4],
      ["sample", 4],
      ["wasm", 4],
      ["paint", 4, 4, 0, 0],
      ["prepare", 6],
      ["sample", 6],
      ["sample", 6],
      ["wasm", 6],
      ["paint", 6, 4, 0, 0],
      ["swap"],
    ]);
    assert.equal(firstDisplay.width, 0);
    assert.equal(provider.paintResources().live_raster_surface_bytes, 96);
    assert.equal(provider.paintResources().live_raster_frame_bytes, 0);
    const displayed = provider.canvas;
    assert.deepEqual(displayed.pixel, [0, 0, 255, 255]);
    color = [0, 255, 0, 255];
    exact = { numerator: "3", denominator: "2" };
    loseAfterWrite = true;
    const failed = await provider.sampleExact(exact);
    assert.throws(() => provider.paint(failed), /raster Canvas surface lost/);
    assert.equal(provider.canvas, displayed);
    assert.deepEqual(displayed.pixel, [0, 0, 255, 255]);
    assert.equal(provider.lastFrame.timeMs, 1);
    assert.equal(failed.pixels, null);
    loseAfterWrite = false;
    provider.paint(await provider.sampleExact(exact));
    assert.equal(provider.lastFrame.timeMs, 1.5);
    assert.deepEqual(provider.canvas.pixel, [0, 255, 0, 255]);
    assert.equal(displayed.width, 0);
    width = 1;
    height = 4096;
    provider.paint(await provider.sampleExact(exact));
    const tall = provider.canvas;
    allocatedAreas.length = 0;
    width = 4096;
    height = 1;
    provider.paint(await provider.sampleExact(exact));
    assert.deepEqual(
      [provider.canvas.width, provider.canvas.height],
      [4096, 1],
    );
    assert.deepEqual(allocatedAreas, [0, 0, 4096, 0, 0]);
    assert.equal(tall.height, 0);
    width = 960;
    height = 582;
    provider.paint(await provider.sampleExact(exact));
    provider.paint(await provider.sampleExact(exact));
    const withinBudget = provider.canvas;
    const eventCount = events.length;
    height = 584;
    await assert.rejects(provider.sampleExact(exact), /backing grid exceeds/);
    assert.equal(events.length, eventCount);
    assert.equal(provider.canvas, withinBudget);
    assert.equal(provider.canvas.height, 582);
    width = 4;
    height = 4;
    motion = true;
    const sample = async (time, endpoint, leaf) => {
      exact = time;
      side = endpoint;
      selected = leaf;
      provider.paint(await provider.sampleExact(exact, side));
    };
    assert.equal(rationalFloat(firstCut), rationalFloat(secondCut));
    await sample(rect.exact_window.start, "left", null);
    await sample(rect.exact_window.start, "right", operator);
    await sample(firstCut, "left", operator);
    await sample(firstCut, "right", states[0].operator);
    await sample(firstCut, null, states[0].operator);
    await sample(secondCut, "left", states[0].operator);
    await sample(secondCut, null, states[1].operator);
    await sample(rect.exact_window.end, "left", states[1].operator);
    await sample(rect.exact_window.end, null, null);
    // Use a different operator with the same frame endpoint and rational time.
    exact = secondCut;
    side = "left";
    selected = states[1].operator;
    await assert.rejects(provider.sampleExact(exact, side), /disagrees/);

    const rejectAlternatives = async (change, message) => {
      changeAlternatives = (alternatives) => {
        change(alternatives);
        return alternatives;
      };
      await assert.rejects(
        provider.prepareRaster(rasterGrid(readGrid), engine, controller.signal),
        message,
      );
    };
    await rejectAlternatives(
      (alternatives) => alternatives.push(alternatives[0]),
      /alternative/,
    );
    await rejectAlternatives(
      ([row]) => row.states.reverse(),
      /cuts are unordered/,
    );
    await rejectAlternatives(
      ([row]) => (row.states[0].cut = rect.exact_window.start),
      /outside their row window/,
    );
    await rejectAlternatives(
      ([row]) => (row.states[1].operator.provenance.item_id = "inner"),
      /changes the rectangle leaf/,
    );
  } finally {
    provider.close();
    globalThis.fetch = originalFetch;
  }
  assert.equal(provider.paintResources().raster_preview_charged_bytes, 0);
});

test("paused animation ticks do not queue the seek already in flight", async () => {
  let finish;
  let calls = 0;
  const provider = new SharedSceneProvider({ close() {} }, [], {}, "build");
  provider.sample = async (timeMs) => {
    calls++;
    await new Promise((resolve) => {
      finish = resolve;
    });
    return { timeMs };
  };
  provider.paint = (frame) => {
    provider.lastFrame = frame;
  };
  try {
    provider.render(5, { seek: true });
    assert.equal(calls, 1);
    for (let tick = 0; tick < 5; tick++) provider.render(5);
    assert.equal(provider.latest, null);
    finish();
    await new Promise(setImmediate);
    assert.equal(provider.lastFrame.timeMs, 5);
    assert.equal(provider.running, false);
    assert.equal(calls, 1);
  } finally {
    provider.close();
  }
});

test("preview updates frame recovery immediately and preserves concurrent status", async () => {
  class Element {
    textContent = "";
    style = {};
    append() {}
    addEventListener() {}
    setAttribute() {}
  }
  const elements = new Map();
  const element = (id) => {
    if (!elements.has(id)) elements.set(id, new Element());
    return elements.get(id);
  };
  const audio = element("audio");
  audio.pause = () => {};
  audio.play = async () => {
    throw new Error("Audio playback failed");
  };
  audio.src = "/audio";
  const data = {
    build: { id: "build" },
    project: {},
    revision: 1,
    scenes: [{ format: "beatwright.draw_scene" }],
  };
  let networkError = false;
  let poll;
  const preview = vm.createContext({
    AbortController,
    Error,
    HTMLElement: Element,
    HTMLAudioElement: Element,
    HTMLInputElement: Element,
    HTMLSelectElement: Element,
    HTMLButtonElement: Element,
    performance,
    document: {
      getElementById: element,
      createElement: () => ({ style: {} }),
      addEventListener() {},
    },
    window: { addEventListener() {} },
    fetch: async () => {
      if (networkError) throw new Error("Connection lost");
      return { ok: true, json: async () => data };
    },
    setInterval: (callback) => (poll = callback),
    requestAnimationFrame() {},
    renderTransport: () => {},
    syncTransportSelects: () => {},
    shouldCaptureKey: () => false,
    bindWheelSeek: () => {},
  });
  let commits = 0;
  const provider = new SharedSceneProvider(
    { close() {} },
    [],
    {
      width: 2,
      height: 2,
      getContext: () => ({
        fillRect() {
          commits++;
        },
      }),
    },
    "build",
  );
  let refuse = true;
  provider.sample = async (timeMs) => {
    if (refuse) throw new Error("Sample rejected");
    return { timeMs, drawables: [] };
  };
  preview.provider = provider;
  const previewSource = fs
    .readFileSync(
      path.join(
        import.meta.dirname,
        "../src/beatwright/preview/web/preview.js",
      ),
      "utf8",
    )
    .replace(/^import .*\n/gm, "");
  try {
    vm.runInContext(
      `${previewSource}
      shared = provider;
      mode = "shared";
      revision = "build";
      globalThis.previewTest = { render, play };`,
      preview,
    );
    await new Promise(setImmediate);
    const { render, play } = preview.previewTest;
    const message = () => element("connection").textContent;
    const seek = async () => {
      render(true);
      await new Promise(setImmediate);
    };
    const watching = "Watching Python scenes for changes";
    assert.equal(message(), watching);
    await seek();
    assert.match(message(), /Sample rejected.*showing last good frame/);
    assert.equal(commits, 0);
    refuse = false;
    await seek();
    assert.equal(commits, 1);
    assert.equal(message(), watching);

    const recoverWith = async (update, status) => {
      refuse = true;
      await poll();
      await seek();
      assert.ok(provider.frameError);
      await update();
      assert.match(message(), status);
      refuse = false;
      await seek();
      assert.equal(provider.frameError, null);
      assert.match(message(), status);
    };
    await recoverWith(async () => {
      data.errors = { source: { message: "Build error" } };
      await poll();
    }, /Showing previous build/);
    delete data.errors;
    await recoverWith(async () => {
      networkError = true;
      await poll();
    }, /Connection lost/);
    networkError = false;
    await recoverWith(play, /Audio playback failed/);

    const callbackErrors = [];
    globalThis.reportError = (error) => callbackErrors.push(error.message);
    refuse = true;
    provider.render(5, { seek: true });
    await new Promise(setImmediate);
    refuse = false;
    provider.render(5, {
      seek: true,
      onRecovery() {
        throw new Error("Status callback failed");
      },
    });
    await new Promise(setImmediate);
    assert.deepEqual(callbackErrors, ["Status callback failed"]);
    assert.equal(provider.lastFrame.timeMs, 5);
    assert.equal(provider.frameError, null);
    assert.equal(provider.running, false);
  } finally {
    delete globalThis.reportError;
    provider.close();
  }
});

test("mixed Canvas and raster admission accounts for retained and pending buffers in either direction", () => {
  const cap = 16 * 1024 * 1024;
  const previousOffscreen = globalThis.OffscreenCanvas;
  const surfaces = [];
  class Surface {
    constructor(width, height) {
      Object.assign(this, { width, height });
      surfaces.push(this);
    }
    getContext() {
      return { fillRect() {}, drawImage() {} };
    }
  }
  globalThis.OffscreenCanvas = Surface;
  const width = 1440;
  const height = 1440;
  const surfaceBytes = 4 * width * height;
  const makeOwner = (width, height) =>
    new SharedSceneProvider(
      { close() {} },
      [{ scene: { version: 4, canvas: { width, height } } }],
      new Surface(0, 0),
      "build",
    );
  const frame = {
    drawables: [],
    passes: [],
    composition_profile: "encoded_srgb_source_over_v1",
  };
  const outgoing = makeOwner(width, height);
  const incoming = makeOwner(400, 400);
  const nearLimit = makeOwner(1280, 1280);
  let releaseRaster;
  try {
    outgoing.trackCanvas();
    outgoing.paint(frame);
    // Represent an already decoded image and an existing tint cache.
    outgoing.capturedImageBytes = 40000;
    outgoing.tint = { surface: new Surface(100, 100) };
    outgoing.chargePendingImage(60000);
    assert.equal(
      outgoing.paintResources().mixed_preview_charged_bytes,
      2 * surfaceBytes + 140000,
    );
    assert.throws(() => reservePreviewRaster(100000), /raster preview overlap/);
    assert.equal(outgoing.lastFrame, frame);
    assert.equal(outgoing.canvas.width, width);
    releaseRaster = reservePreviewRaster(32000);
    assert.equal(
      outgoing.paintResources().mixed_preview_charged_bytes,
      2 * surfaceBytes + 172000,
    );
    releaseRaster();
    releaseRaster = null;
    outgoing.chargePendingImage(0);
    outgoing.close();
    assert.equal(outgoing.paintResources().mixed_preview_charged_bytes, 0);

    nearLimit.trackCanvas();
    nearLimit.paint(frame);
    const rasterJobBytes = (edge) =>
      5 * edge * edge * 4 + 3 * maxRasterEnvelope;
    assert.throws(
      () => reservePreviewRaster(rasterJobBytes(320)),
      /raster preview overlap/,
    );
    assert.equal(nearLimit.lastFrame, frame);
    releaseRaster = reservePreviewRaster(rasterJobBytes(64));
    assert.equal(
      nearLimit.paintResources().mixed_preview_charged_bytes,
      2 * 1280 * 1280 * 4 + rasterJobBytes(64),
    );
    releaseRaster();
    releaseRaster = null;
    nearLimit.close();

    releaseRaster = reservePreviewRaster(cap - 500000);
    incoming.trackCanvas();
    incoming.chargePendingImage(100000);
    assert.throws(
      () => incoming.chargePendingImage(600000),
      /Canvas preview overlap/,
    );
    assert.equal(incoming.paintResources().pending_image_bytes, 100000);
    incoming.chargePendingImage(0);
    assert.throws(() => incoming.paint(frame), /Canvas preview overlap/);
    assert.equal(incoming.lastFrame, null);
    assert.equal(incoming.canvas.width, 0);
    assert.equal(incoming.paintResources().live_staging_pixels, 0);
    releaseRaster();
    releaseRaster = reservePreviewRaster(32000);
    incoming.paint(frame);
    assert.equal(incoming.lastFrame, frame);
    assert.equal(
      incoming.paintResources().mixed_preview_charged_bytes,
      2 * 400 * 400 * 4 + 32000,
    );
  } finally {
    releaseRaster?.();
    outgoing.close();
    incoming.close();
    nearLimit.close();
    if (previousOffscreen) globalThis.OffscreenCanvas = previousOffscreen;
    else delete globalThis.OffscreenCanvas;
  }
  assert.equal(incoming.paintResources().mixed_preview_charged_bytes, 0);
  assert(
    surfaces.every((surface) => surface.width === 0 && surface.height === 0),
  );
});

test("cancelled Canvas preparation holds each pending image charge until its decode settles", async () => {
  const cap = 16 * 1024 * 1024;
  const bytes = new Uint8Array(33);
  bytes.set([137, 80, 78, 71, 13, 10, 26, 10]);
  bytes.set([0, 0, 0, 13, 73, 72, 68, 82], 8);
  bytes.set([0, 0, 0, 4, 0, 0, 0, 2, 8, 6, 0, 0, 0], 16);
  const asset = {
    pixel_width: 4,
    pixel_height: 2,
    capture_sha256: Buffer.from(
      await webcrypto.subtle.digest("SHA-256", bytes),
    ).toString("hex"),
  };
  const previousFetch = globalThis.fetch,
    previousDecode = globalThis.createImageBitmap;
  globalThis.Blob = Blob;
  globalThis.fetch = async () =>
    new Response(bytes, { headers: { "Content-Length": bytes.length } });
  const decodes = [];
  let decoding;
  const decodeStarted = new Promise((resolve) => {
    decoding = resolve;
  });
  globalThis.createImageBitmap = () =>
    new Promise((resolve) => {
      decodes.push(resolve);
      if (decodes.length === 2) decoding();
    });
  let bitmapClosed = 0;
  const bitmap = {
    width: 4,
    height: 2,
    close() {
      bitmapClosed++;
    },
  };
  const controller = new AbortController();
  const provider = new SharedSceneProvider(
    { close() {} },
    [],
    { width: 0, height: 0 },
    "build",
    new Map(),
    controller,
  );
  const releaseRaster = reservePreviewRaster(cap - 256);
  const pending = [];
  try {
    provider.trackCanvas();
    pending.push(provider.loadImage(asset, controller.signal, bytes.length));
    pending.push(provider.loadImage(asset, controller.signal, bytes.length));
    await decodeStarted;
    const charged =
      2 * bytes.length + 4 * asset.pixel_width * asset.pixel_height;
    assert.equal(provider.paintResources().pending_image_bytes, 2 * charged);
    provider.close();
    assert.equal(
      provider.paintResources().mixed_preview_charged_bytes,
      cap - 256 + 2 * charged,
    );
    assert.throws(
      () => provider.chargePendingImage(charged + 1),
      /provider closed/,
    );
    assert.throws(
      () => reservePreviewRaster(256 - 2 * charged + 1),
      /raster preview overlap/,
    );
    // The two digest checks can finish in either order. Each decoder releases
    // its own charge when it settles, regardless of which request started first.
    const cancellations = pending.map((request) =>
      assert.rejects(request, /Captured image preparation cancelled/),
    );
    decodes[0](bitmap);
    await Promise.race(cancellations);
    assert.equal(bitmapClosed, 1);
    assert.equal(provider.paintResources().pending_image_bytes, charged);
    assert.equal(
      provider.paintResources().mixed_preview_charged_bytes,
      cap - 256 + charged,
    );
    decodes[1](bitmap);
    await Promise.all(cancellations);
    assert.equal(bitmapClosed, 2);
    assert.equal(provider.paintResources().pending_image_bytes, 0);
    assert.equal(
      provider.paintResources().mixed_preview_charged_bytes,
      cap - 256,
    );
    reservePreviewRaster(256)();
  } finally {
    provider.close();
    for (const release of decodes) release(bitmap);
    await Promise.allSettled(pending);
    releaseRaster();
    globalThis.fetch = previousFetch;
    globalThis.createImageBitmap = previousDecode;
  }
  assert.equal(provider.paintResources().mixed_preview_charged_bytes, 0);
});

test("compiled preview counts all in-flight image bytes before reading payloads", async () => {
  const build = "a".repeat(64);
  const drawables = Array.from({ length: 4 }, (_, index) => ({
    kind: "image",
    asset: {
      capture_sha256: String(index).repeat(64),
      pixel_width: 1,
      pixel_height: 1,
    },
  }));
  const provider = new TimelineSceneProvider(
    null,
    [{ scene: { end_ms: 1000 } }],
    { width: 0, height: 0 },
    build,
    new Map(),
    new AbortController(),
  );
  provider.timelineImages = new Map();
  const globals = {
    AbortController,
    AbortSignal,
    URLSearchParams,
    performance,
  };
  const previous = { fetch: globalThis.fetch };
  for (const key of Object.keys(globals)) previous[key] = globalThis[key];
  Object.assign(globalThis, globals, {
    fetch: async () => ({
      ok: true,
      json: async () => ({
        build,
        numerator: "0",
        denominator: "1",
        composition_profile: "encoded_srgb_source_over_v1",
        drawables,
        passes: [],
      }),
    }),
  });
  let started = 0;
  provider.loadImage = async (_asset, signal, _limit, reserve) => {
    started++;
    const size = 10 * 1024 * 1024;
    reserve(size);
    await Promise.resolve();
    signal.throwIfAborted();
    return size;
  };
  try {
    await assert.rejects(
      provider.sample(0),
      /compiled timeline exceeds image byte limit/,
    );
    assert.equal(started, 4);
    assert.equal(provider.timelineImages.size, 0);
  } finally {
    provider.close();
    Object.assign(globalThis, previous);
  }
});

test("raster worker binds frame-local Alpha8 handles and retires partial ingress", () => {
  const workerSource = fs.readFileSync(
    path.join(
      import.meta.dirname,
      "../src/beatwright/preview/web/owned-worker.mjs",
    ),
    "utf8",
  );
  const worker = vm.createContext({
    self: {},
    TextEncoder,
    TextDecoder,
    Uint8Array,
  });
  vm.runInContext(workerSource.replace(/^export \{\};$/m, ""), worker);
  const memory = { buffer: new ArrayBuffer(8192) };
  const buffers = new Map();
  const handles = new Set();
  const events = [];
  const digest = ["a".repeat(64), "b".repeat(64)];
  let next = 1;
  let mode;
  let token;
  const encoder = new TextEncoder();
  const decoder = new TextDecoder();
  const allocate = (length) => {
    const id = next++;
    buffers.set(id, { offset: id * 256, length });
    return id;
  };
  const view = (id) => {
    const { offset, length } = buffers.get(id);
    return new Uint8Array(memory.buffer, offset, length);
  };
  const respond = (value) => {
    const bytes = encoder.encode(JSON.stringify(value));
    const id = allocate(bytes.length);
    view(id).set(bytes);
    return id;
  };
  const hold = (kind, handle = kind) => {
    handles.add(handle);
    events.push(["hold", kind, handle]);
    return { status: "ok", handle };
  };
  worker.kernel = {
    memory,
    bw_owned_alloc: allocate,
    bw_owned_len: (id) => buffers.get(id).length,
    bw_owned_ptr: (id) => buffers.get(id).offset,
    bw_owned_drop_buffer: (id) => assert.equal(buffers.delete(id), true),
    bw_raster_create: () => 1,
    bw_raster_close: () => {},
    bw_raster_ingest_alpha(owner, width, height, id) {
      assert.equal(owner, 1);
      const index = view(id)[0] - 1;
      if (mode === "cancel" && index === 0) Atomics.store(token, 0, 1);
      return respond({
        ...hold("alpha", `1:a:1:${index + 1}`),
        identity: {
          profile: "raw-alpha8-v1",
          width,
          height,
          sha256:
            mode === "wrong digest" && index === 1 ? digest[0] : digest[index],
        },
      });
    },
    bw_raster_dispatch(owner, id) {
      assert.equal(owner, 1);
      const request = JSON.parse(decoder.decode(view(id)));
      switch (request.op) {
        case "request":
          assert.deepEqual(
            request.layers.map((layer) => layer.alpha),
            ["1:a:1:1", "1:a:1:2", "1:a:1:1"],
          );
          return respond(hold("request"));
        case "session":
          return respond(hold("session"));
        case "render":
          return respond(hold("frame"));
        case "transport":
          return respond(hold("transport"));
        case "release":
          assert.equal(handles.delete(request.handle), true);
          events.push(["release", request.kind, request.handle]);
          return respond({ status: "ok" });
        case "snapshot":
          assert.equal(handles.size, 0);
          return respond({ status: "ok", bytes: 0, work: 0 });
        default:
          throw Error("unexpected raster command");
      }
    },
    bw_raster_read() {
      const id = allocate(4);
      view(id).set([1, 2, 3, 4]);
      return respond({ status: "ok", buffer: String(id) });
    },
  };
  const input = {
    bytes: encoder.encode(
      JSON.stringify({
        op: "request",
        layers: [digest[0], digest[1], digest[0]].map((value) => ({
          type: "alpha",
          alpha: `alpha8:${value}`,
        })),
      }),
    ),
    replyReservationBytes: 4,
    alphaSources: digest.map((sha256, index) => ({
      sha256,
      width: 1,
      height: 1,
      bytes: Uint8Array.of(index + 1),
    })),
  };
  for (const scenario of ["wrong digest", "cancel", "success"]) {
    mode = scenario;
    next = 1;
    events.length = 0;
    token = new Int32Array(new SharedArrayBuffer(16));
    worker.jobToken = token;
    worker.input = input;
    const result = vm.runInContext(
      "core = kernel; active = { token: jobToken, polls: 0 }; renderRaster(input)",
      worker,
    );
    const released = events.filter(([event]) => event === "release");
    assert.deepEqual(
      released.map(([, kind, handle]) => [kind, handle]),
      events
        .filter(([event]) => event === "hold")
        .map(([, kind, handle]) => [kind, handle])
        .reverse(),
    );
    assert.equal(buffers.size, 0);
    assert.equal(
      released.length,
      { "wrong digest": 2, cancel: 1, success: 6 }[mode],
    );
    if (scenario === "success")
      assert.deepEqual([...result.bytes], [1, 2, 3, 4]);
    else if (scenario === "cancel") assert.equal(result.status, "cancelled");
    else assert.match(result.error, /identity mismatch/);
  }
});

test("prepared raster fetches verified Alpha8 only for the active command", async () => {
  const previousFetch = globalThis.fetch;
  const alpha = Uint8Array.of(17, 211);
  const digest = async (bytes) =>
    Buffer.from(await webcrypto.subtle.digest("SHA-256", bytes)).toString(
      "hex",
    );
  const sha256 = await digest(alpha);
  const source = { sha256, width: 2, height: 1 };
  const asset = {
    source_ref: `sha256:${"d".repeat(64)}`,
    capture_sha256: "d".repeat(64),
    pixel_width: source.width,
    pixel_height: source.height,
  };
  const start = { numerator: "1", denominator: "1" };
  const end = { numerator: "2", denominator: "1" };
  const drawable = {
    id: "run",
    kind: "image",
    asset,
    exact_window: { start, end },
    source_path: ["run"],
  };
  const scene = {
    id: "scene",
    version: 4,
    digest: "a".repeat(64),
    plan_sha256: "b".repeat(64),
    exact_window: { start, end },
    canvas: { space: "canvas", width: 4, height: 4 },
    composition: { passes: [] },
    drawables: [drawable],
  };
  const profile = "beatwright.prepared_raster_preview_v1";
  const engine = { bundle: "test" };
  const readGrid = () => ({ cssWidth: 6, cssHeight: 4, dpr: 1 });
  const grid = rasterGrid(readGrid);
  const geometry = { x: 0, y: 0, width: 6, height: 4, stride: 24 };
  const operator = {
    kind: "alpha",
    provenance: {
      build: "build",
      scene: scene.id,
      frame_index: 0,
      item_id: drawable.id,
      source_path: drawable.source_path,
    },
    source_identity: `alpha8:${sha256}`,
    destination: [1, 1, 2, 1],
    paint: [255, 64, 0, 255],
    opacity: 255,
    translation: [1, 1],
  };
  const binding = {
    entry: "main.py",
    scene_id: scene.id,
    drawable_id: drawable.id,
    producer_profile: "host-raqm-whole-run-v1",
    registration: "baseline_union_v1",
    font_sha256: "a".repeat(64),
    source_sha256: "b".repeat(64),
    drawable_sha256: "c".repeat(64),
    png_sha256: asset.capture_sha256,
    ...source,
  };
  const commandLayer = {
    type: "alpha",
    opacity: operator.opacity,
    clip: null,
    alpha: operator.source_identity,
    paint: operator.paint,
    translation: operator.translation,
    destination: { x: 1, y: 1, width: 2, height: 1, stride: 8 },
  };
  let identity;
  let reads = 0;
  let frames = 0;
  let renders = 0;
  let refusal;
  globalThis.fetch = async (url, { signal, cache }) => {
    assert.equal(cache, "no-store");
    signal.throwIfAborted();
    const { pathname, searchParams } = new URL(url, "http://localhost");
    for (const [key, value] of Object.entries(grid.query))
      assert.equal(searchParams.get(key), value);
    assert.equal(searchParams.get("build"), "build");
    if (pathname.endsWith("/raster-preparation")) {
      const wrongKind = refusal === "wrong kind";
      const preparation_json = JSON.stringify({
        build_id: "build",
        profile: "experimental_encoded_straight_byte_source_over_v1",
        engine,
        grid: {
          logical: [4, 4],
          backing: [6, 4],
          css: ["4018000000000000", "4010000000000000"],
          dpr: "3ff0000000000000",
        },
        scenes: [
          {
            entry: binding.entry,
            scene_id: scene.id,
            version: scene.version,
            manifest_sha256: scene.digest,
            plan_sha256: scene.plan_sha256,
            snapshot_sha256: "c".repeat(64),
            canvas: ["canvas", 4, 4],
          },
        ],
        membership: [
          {
            rows: [drawable],
            passes: [],
            operators: [
              wrongKind
                ? {
                    kind: "rectangle",
                    provenance: operator.provenance,
                    source_identity: "test-rectangle",
                    logical_edges_f64_bits: [1, 1, 3, 2].map((edge) => {
                      const bytes = Buffer.alloc(8);
                      bytes.writeDoubleBE(edge);
                      return bytes.toString("hex");
                    }),
                    destination: operator.destination,
                    rgba: operator.paint,
                    opacity: operator.opacity,
                  }
                : operator,
            ],
          },
        ],
        alpha_sources: wrongKind ? [] : [source],
        alpha_bindings: wrongKind
          ? []
          : [
              refusal === "wrong producer"
                ? { ...binding, png_sha256: "e".repeat(64) }
                : binding,
            ],
      });
      identity = await digest(Buffer.from(preparation_json));
      return Response.json({
        profile,
        preparation: { identity },
        preparation_json,
      });
    }
    assert.equal(searchParams.get("preparation"), identity);
    if (pathname.endsWith("/raster-coverage")) {
      assert.equal(searchParams.get("source"), sha256);
      reads++;
      return new Response(
        refusal === "wrong bytes" ? Uint8Array.of(1, 2) : alpha,
        {
          headers: {
            "Content-Type": "application/octet-stream",
            "Content-Length": "2",
          },
        },
      );
    }
    frames++;
    const side = searchParams.get("side");
    return Response.json({
      profile,
      preparation: identity,
      build_id: "build",
      snapshot_identity: "c".repeat(64),
      engine,
      time: start,
      side,
      request: {
        op: "request",
        version: 1,
        profile: "straight-encoded-v1",
        geometry,
        layers:
          side === "left"
            ? []
            : [
                refusal === "wrong command"
                  ? { ...commandLayer, translation: [2, 1] }
                  : commandLayer,
              ],
      },
    });
  };
  const controller = new AbortController();
  const provider = new SharedSceneProvider(
    {
      async rasterFrame(payload, size, { alphaSources }) {
        renders++;
        const request = JSON.parse(new TextDecoder().decode(payload));
        if (request.layers.length) {
          assert.equal(alphaSources.length, 1);
          assert.equal(alphaSources[0].sha256, sha256);
          assert.deepEqual([...alphaSources[0].bytes], [...alpha]);
        } else assert.equal(alphaSources.length, 0);
        return { bytes: new Uint8Array(size), geometry };
      },
      close() {},
    },
    [{ scene }],
    {},
    "build",
    new Map(),
    controller,
  );
  try {
    refusal = "wrong kind";
    await assert.rejects(
      provider.prepareRaster(grid, engine, controller.signal),
      /rectangle operator requires a published rectangle/,
    );
    assert.equal(reads, 0);
    assert.equal(frames, 0);
    assert.equal(renders, 0);
    assert.equal(provider.paintResources().mixed_preview_charged_bytes, 0);
    refusal = "wrong producer";
    await assert.rejects(
      provider.prepareRaster(grid, engine, controller.signal),
      /producer changes its published drawable/,
    );
    refusal = null;
    const prepared = await provider.prepareRaster(
      grid,
      engine,
      controller.signal,
    );
    provider.raster = { readGrid, identity: engine, prepared, grid };
    await provider.sampleRaster(start, "left");
    assert.equal(reads, 0);
    await provider.sampleRaster(start, "right");
    assert.equal(reads, 1);
    await provider.sampleRaster(start, "right");
    assert.equal(reads, 2);
    // Path coverage uses the same transport and image lowering. It has no font
    // claim. Require an exact match for the path registration.
    delete binding.font_sha256;
    binding.producer_profile = "host-resvg-path-v1";
    binding.registration = "baseline_union_v1";
    await assert.rejects(
      provider.prepareRaster(grid, engine, controller.signal),
      /invalid prepared Alpha8 producer binding/,
    );
    binding.registration = "centered_viewport_v1";
    binding.font_sha256 = "a".repeat(64);
    await assert.rejects(
      provider.prepareRaster(grid, engine, controller.signal),
      /invalid prepared Alpha8 producer binding/,
    );
    delete binding.font_sha256;
    const pathPrepared = await provider.prepareRaster(
      grid,
      engine,
      controller.signal,
    );
    provider.raster.prepared.release();
    provider.raster = {
      readGrid,
      identity: engine,
      prepared: pathPrepared,
      grid,
    };
    refusal = "wrong command";
    await assert.rejects(
      provider.sampleRaster(start, "right"),
      /prepared identity or operators/,
    );
    assert.equal(reads, 2);
    refusal = "wrong bytes";
    await assert.rejects(
      provider.sampleRaster(start, "right"),
      /Alpha8 response identity changed/,
    );
    assert.equal(reads, 3);
    assert.equal(renders, 3);
  } finally {
    provider.close();
    globalThis.fetch = previousFetch;
  }
  assert.equal(provider.paintResources().mixed_preview_charged_bytes, 0);
});

test("a frame needing the paint budget retires its optional prefix", () => {
  class Canvas {
    width = 960;
    height = 540;
  }
  const previous = globalThis.HTMLCanvasElement;
  globalThis.HTMLCanvasElement = Canvas;
  try {
    const provider = new SharedSceneProvider(null, [], new Canvas(), "owned");
    const prefix = new Canvas();
    provider.paintPrefix = { surface: prefix, ctx: {}, keys: [] };
    provider.paintStats.peak_charged_pixels = 16 * 1024 * 1024 - 1;
    let filled = 0;
    provider.paintComposition(
      { fillRect: () => filled++ },
      {
        children: [],
        live: 960 * 540,
      },
      960,
      540,
    );
    assert.equal(filled, 1);
    assert.equal(provider.paintResources().live_prefix_pixels, 0);
    assert.equal(prefix.width, 0);
  } finally {
    globalThis.HTMLCanvasElement = previous;
  }
});

test("path preview expands two neighboring chroma blocks without rounding up", () => {
  const image = { width: 4, height: 2, data: new Uint8ClampedArray(32) };
  const planes = new Uint8Array([
    16, 235, 81, 81, 0, 255, 81, 81, 128, 90, 128, 240,
  ]);
  expandPathFrame(planes, image);
  assert.deepEqual(
    [...image.data],
    [
      0, 0, 0, 255, 254, 254, 254, 255, 254, 0, 0, 255, 254, 0, 0, 255, 0, 0, 0,
      255, 255, 255, 255, 255, 254, 0, 0, 255, 254, 0, 0, 255,
    ],
  );
  assert.throws(
    () => expandPathFrame(planes.slice(1), image),
    /invalid path color planes/,
  );
});

test("monochrome path frames preserve the neutral YUV result for all 256 codes", () => {
  const image = { width: 16, height: 16, data: new Uint8ClampedArray(1024) };
  const planes = Uint8Array.from({ length: 384 }, (_, i) =>
    i < 256 ? i : 128,
  );
  expandPathFrame(planes, image);
  const expected = image.data.slice();
  image.data.fill(0);
  expandPathFrame(planes.slice(0, 256), image);
  assert.deepEqual(image.data, expected);
});
