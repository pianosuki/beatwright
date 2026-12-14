import assert from "node:assert/strict";
import { test } from "node:test";
import { SharedSceneProvider } from "../src/beatwright/preview/web/shared-scene.js";

test("an image tint cannot overlap the next run allocation, including across seeks", () => {
  const surfaces = [];
  let peak = 0;
  let loseRun = false;
  let commits = 0;
  class Surface {
    constructor(width, height) {
      this.width = width;
      this.height = height;
      surfaces.push(this);
      peak = Math.max(
        peak,
        surfaces.reduce((n, item) => n + item.width * item.height, 0),
      );
    }
    getContext() {
      let drew = false;
      return {
        drawImage() {
          drew = true;
        },
        fillRect() {},
        transform() {},
        save() {},
        restore() {},
        isContextLost: () =>
          loseRun && drew && this.width === 1024 && this.height === 1024,
      };
    }
  }
  const previous = globalThis.OffscreenCanvas;
  globalThis.OffscreenCanvas = Surface;
  const width = 4096;
  const height = 3072;
  const image = {
    capture_sha256: "a".repeat(64),
    pixel_width: 2048,
    pixel_height: 2048,
  };
  const mask = {
    capture_sha256: "b".repeat(64),
    pixel_width: 1,
    pixel_height: 1,
  };
  const map = { a: 1, b: 0, c: 0, d: 1, tx: 0, ty: 0 };
  const color = { r: 1, g: 1, b: 1, a: 1 };
  const ordinary = {
    kind: "image",
    asset: image,
    width: 2048,
    height: 2048,
    map,
    color,
    opacity: 1,
  };
  const run = {
    kind: "text",
    map,
    opacity: 1,
    paints: [color],
    text_run: {
      capture: [0, 0, 1024, 1024],
      masks: [mask],
      font_size: 48,
      pixel_em: 48,
      contributions: [0, 1023].map((n) => ({
        slot: 0,
        mask_index: 0,
        left: n,
        top: n,
      })),
    },
  };
  const canvas = {
    width,
    height,
    getContext: () => ({ drawImage: () => commits++ }),
  };
  const provider = new SharedSceneProvider(
    { close() {} },
    [{ scene: { version: 5, canvas: { width, height } } }],
    canvas,
    "held",
    new Map([
      [image.capture_sha256, {}],
      [mask.capture_sha256, {}],
    ]),
  );
  const frame = (drawables) => ({
    drawables,
    passes: [],
    composition_profile: "encoded_srgb_source_over_v1",
  });
  try {
    provider.paint(frame([ordinary]));
    const mixed = frame([ordinary, run, ordinary]);
    provider.paint(mixed);
    assert.equal(peak, 16 * 1024 * 1024);
    assert.equal(
      provider.paintResources().tint_work_pixels,
      2 * 2048 ** 2 + 1024 ** 2 + 2,
    );
    loseRun = true;
    assert.throws(() => provider.paint(frame([run])), /lost/);
    assert.equal(commits, 2);
    assert.equal(provider.lastFrame, mixed);
    assert(
      surfaces.every((surface) => surface.width === 0 && surface.height === 0),
    );
  } finally {
    provider.close();
    if (previous === undefined) delete globalThis.OffscreenCanvas;
    else globalThis.OffscreenCanvas = previous;
  }
});
