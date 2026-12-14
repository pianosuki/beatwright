// The browser parser reads the same committed page the Python writer produced.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { parsePage } from "../src/beatwright/preview/web/playback.js";

const bytes = readFileSync(
  new URL("../tests/fixtures/playback/page.bin", import.meta.url),
);
const page = parsePage(
  bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength),
);
assert.equal(page.start, 4000);
assert.equal(page.fps, 30);
assert.deepEqual(page.assets, [7]);
assert.equal(page.frames.length, 1);
const [row] = page.frames[0];
assert.equal(row[0], 1);
assert.equal(row[1], 0.5);
assert.equal(row[2], -0.25);
assert.equal(row[3], 1.25);
assert.equal(row[4], -0.5);
assert.equal(row[5], 320);
assert.equal(row[6], 240);
assert.equal(row[7], 0.125);
assert.equal(row[8], 0.0625);
assert.equal(row[9], 0.5);
assert.equal(row[10], 1);
assert.equal(row[11], 64 / 255);
assert.equal(row[12], 0);
assert.equal(row[13], 1);
console.log("playback page format: ok");
