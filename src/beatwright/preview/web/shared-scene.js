import { OwnedEvaluator, TransportCreditPool } from "./owned-client.mjs";

/** @import { ProviderOptions, TimelineSceneOptions } from "../../../../web/contracts.js" */

const encoder = new TextEncoder();
const decoder = new TextDecoder("utf-8", { fatal: true });
const credits = new TransportCreditPool();
const hex64 = /^[0-9a-f]{64}$/;
const hex16 = /^[0-9a-f]{16}$/;
const maxCapturedBytes = 16 * 1024 * 1024;
const maxCapturedPixels = 4 * 1024 * 1024;
const maxBuildCapturedBytes = 32 * 1024 * 1024;
const maxBuildCapturedPixels = 16 * 1024 * 1024;
const maxTimelineImageLoads = 4;
const prefixKeyLimit = Symbol("composition prefix key limit");
const rasterPreviewProfile = "beatwright.prepared_raster_preview_v1";
export const maxRasterEnvelope = 1024 * 1024 + 64 * 1024;
const maxRasterAlternativeStates = 48;
const maxRasterAlphaSources = 16;
const maxRasterAlphaBytes = 256 * 1024;
const maxPreviewRasterBytes = 16 * 1024 * 1024;
const maxOwnerRasterBytes = 8 * 1024 * 1024;
let previewRasterBytes = 0;
const canvasProviders = new Set();
const consumerFiles = [
  "preview.js",
  "shared-scene.js",
  "owned-client.mjs",
  "owned-worker.mjs",
];
let consumerFingerprint = null;
function identifier(value) {
  return (
    typeof value === "string" &&
    value.length > 0 &&
    value.trim() === value &&
    !/[\u0000-\u001f\u007f-\u009f]/.test(value) &&
    !/[\ud800-\udbff](?![\udc00-\udfff])|(?<![\ud800-\udbff])[\udc00-\udfff]/.test(
      value,
    )
  );
}
function encodedPath(path) {
  return (
    "a" +
    path
      .map((part) => {
        const bytes = encoder.encode(part);
        const hex = Array.from(bytes, (byte) =>
          byte.toString(16).padStart(2, "0"),
        ).join("");
        return `_${bytes.length}_${hex}`;
      })
      .join("")
  );
}
export function sourcePassId(path) {
  return "@bw/pass/" + encodedPath(path);
}
export function sourceDrawId(path) {
  const encoded = encodedPath(path);
  if (path.length === 1)
    return path[0].startsWith("@bw/") ? `@bw/global/${encoded}` : path[0];
  return `@bw/instance/${encoded}`;
}

function requireValue(ok, message) {
  if (!ok) throw new Error(`Shared scene: ${message}`);
}
function hasFields(value, fields) {
  return (
    value !== null &&
    typeof value === "object" &&
    !Array.isArray(value) &&
    Object.keys(value).length === fields.length &&
    fields.every((field) => Object.hasOwn(value, field))
  );
}
function sampledColor(value) {
  requireValue(
    hasFields(value, ["type", "space", "r", "g", "b", "a"]) &&
      value.type === "color" &&
      value.space === "encoded_srgb",
    "invalid sampled encoded sRGB color",
  );
  const color = { space: value.space };
  for (const channel of ["r", "g", "b", "a"]) {
    const number = finiteBits(value[channel]);
    requireValue(number >= 0 && number <= 1, "sampled color outside [0,1]");
    color[channel] = number;
  }
  return color;
}
function sampledOpacity(value) {
  requireValue(
    hasFields(value, ["type", "bits"]) && value.type === "scalar",
    "invalid sampled opacity",
  );
  const alpha = finiteBits(value.bits);
  requireValue(alpha >= 0 && alpha <= 1, "sampled opacity outside [0,1]");
  return alpha;
}
function canonical(value) {
  if (Array.isArray(value)) return `[${value.map(canonical).join(",")}]`;
  if (value && typeof value === "object")
    return `{${Object.keys(value)
      .sort()
      .map((key) => `${JSON.stringify(key)}:${canonical(value[key])}`)
      .join(",")}}`;
  return JSON.stringify(value);
}
export function exactNumber(number) {
  requireValue(Number.isFinite(number), "invalid preview time");
  const bits = new DataView(new ArrayBuffer(8));
  bits.setFloat64(0, number, false);
  const high = bits.getUint32(0, false);
  const low = bits.getUint32(4, false);
  const exponent = (high >>> 20) & 0x7ff;
  const fraction = (BigInt(high & 0xfffff) << 32n) | BigInt(low);
  if (!exponent && !fraction) return { numerator: "0", denominator: "1" };
  let numerator = exponent ? (1n << 52n) | fraction : fraction;
  if (high >>> 31) numerator = -numerator;
  const shift = (exponent || 1) - 1023 - 52;
  let denominator = 1n;
  if (shift >= 0) numerator <<= BigInt(shift);
  else denominator <<= BigInt(-shift);
  while (denominator > 1n && !(numerator & 1n)) {
    numerator >>= 1n;
    denominator >>= 1n;
  }
  return { numerator: String(numerator), denominator: String(denominator) };
}
function rational(value) {
  requireValue(
    value &&
      typeof value === "object" &&
      !Array.isArray(value) &&
      Object.keys(value).length === 2 &&
      Object.hasOwn(value, "numerator") &&
      Object.hasOwn(value, "denominator") &&
      typeof value.numerator === "string" &&
      typeof value.denominator === "string" &&
      /^-?(0|[1-9][0-9]*)$/.test(value.numerator) &&
      /^[1-9][0-9]*$/.test(value.denominator),
    "invalid exact window",
  );
  return [BigInt(value.numerator), BigInt(value.denominator)];
}
export function canonicalRational(value) {
  const [numerator, denominator] = rational(value);
  const bits = (number) => (number < 0n ? -number : number).toString(2).length;
  requireValue(
    bits(numerator) <= 4096 && bits(denominator) <= 4096,
    "exact time exceeds query limit",
  );
  let a = numerator < 0n ? -numerator : numerator;
  let b = denominator;
  while (b) [a, b] = [b, a % b];
  requireValue(
    a === 1n &&
      String(numerator) === value.numerator &&
      String(denominator) === value.denominator,
    "noncanonical exact time",
  );
  return value;
}
function compare(left, right) {
  const [a, b] = rational(left),
    [c, d] = rational(right);
  return a * d < c * b ? -1 : a * d > c * b ? 1 : 0;
}
export function rationalFloat(value) {
  const [numerator, denominator] = rational(value);
  if (numerator === 0n) return 0;
  const negative = numerator < 0n;
  const absolute = negative ? -numerator : numerator;
  let exponent = absolute.toString(2).length - denominator.toString(2).length;
  if (
    exponent >= 0
      ? absolute < denominator << BigInt(exponent)
      : absolute << BigInt(-exponent) < denominator
  )
    exponent--;
  const rounded = (shift) => {
    const scaledNumerator = shift >= 0 ? absolute << BigInt(shift) : absolute;
    const scaledDenominator =
      shift >= 0 ? denominator : denominator << BigInt(-shift);
    const quotient = scaledNumerator / scaledDenominator;
    const remainder = scaledNumerator % scaledDenominator;
    return 2n * remainder > scaledDenominator ||
      (2n * remainder === scaledDenominator && quotient % 2n === 1n)
      ? quotient + 1n
      : quotient;
  };
  let magnitude;
  if (exponent < -1022) {
    magnitude = Number(rounded(1074)) * Number.MIN_VALUE;
  } else {
    let significand = rounded(52 - exponent);
    if (significand === 1n << 53n) {
      significand >>= 1n;
      exponent++;
    }
    if (exponent > 1023) return null;
    magnitude = Number(significand) * 2 ** (exponent - 52);
  }
  return negative ? -magnitude : magnitude;
}
export function visible(scene, time, side) {
  const start = compare(time, scene.exact_window.start);
  const end = compare(time, scene.exact_window.end);
  return (
    (start > 0 || (start === 0 && side !== "left")) &&
    (end < 0 || (end === 0 && side === "left"))
  );
}
export function activeDrawables(scene, time, side) {
  if (!visible(scene, time, side)) return [];
  return scene.version === 1
    ? scene.drawables
    : scene.drawables.filter((item) => visible(item, time, side));
}
const compositionProfile = "encoded_srgb_source_over_v1";
const maxPaintPixels = 16 * 1024 * 1024;
const maxPassWorkPixels = 32 * 1024 * 1024;
function descendant(path, ancestor) {
  return (
    path.length > ancestor.length &&
    ancestor.every((part, i) => path[i] === part)
  );
}
function inspectComposition(scene) {
  const composition = scene.composition;
  requireValue(
    hasFields(composition, ["profile", "passes"]) &&
      composition.profile === compositionProfile &&
      Array.isArray(composition.passes) &&
      composition.passes.length <= 16,
    "invalid composition profile or pass count",
  );
  const occupied = new Set(scene.drawables.map((item) => item.id));
  const stack = [];
  let previousFirst = -1;
  for (const pass of composition.passes) {
    requireValue(
      hasFields(pass, [
        "id",
        "source_path",
        "parent_id",
        "first",
        "end",
        "opacity_ref",
        "bounds",
      ]) &&
        Array.isArray(pass.source_path) &&
        pass.source_path.length &&
        pass.source_path.length <= 17 &&
        pass.source_path.every(identifier) &&
        pass.id === sourcePassId(pass.source_path) &&
        !occupied.has(pass.id) &&
        identifier(pass.opacity_ref),
      "invalid pass identity",
    );
    occupied.add(pass.id);
    const { first, end, bounds } = pass;
    const drawableAtPassPath = sourceDrawId(pass.source_path);
    requireValue(
      Number.isSafeInteger(first) &&
        Number.isSafeInteger(end) &&
        first >= 0 &&
        first >= previousFirst &&
        end > first &&
        end <= scene.drawables.length &&
        scene.drawables.every(
          (item, i) =>
            item.id !== drawableAtPassPath &&
            descendant(item.source_path, pass.source_path) ===
              (i >= first && i < end),
        ),
      "invalid pass order or drawable interval",
    );
    previousFirst = first;
    while (stack.length && stack.at(-1).end <= first) stack.pop();
    const parent = stack.at(-1);
    requireValue(
      pass.parent_id === (parent?.id ?? null) &&
        (!parent ||
          (end <= parent.end &&
            descendant(pass.source_path, parent.source_path))) &&
        stack.length < 8,
      "invalid pass parent or depth",
    );
    requireValue(
      hasFields(bounds, ["x", "y", "width", "height"]) &&
        Object.values(bounds).every(Number.isSafeInteger) &&
        Math.abs(bounds.x) <= 16384 &&
        Math.abs(bounds.y) <= 16384 &&
        bounds.width > 0 &&
        bounds.height > 0 &&
        bounds.width <= 16384 &&
        bounds.height <= 16384,
      "invalid pass canvas bounds",
    );
    stack.push(pass);
  }
}
export function projectPasses(scene, drawables) {
  if (!scene.composition) return [];
  const active = new Set(drawables);
  const prefix = [0];
  for (const item of scene.drawables)
    prefix.push(prefix.at(-1) + Number(active.has(item)));
  return scene.composition.passes.flatMap((pass) => {
    const first = prefix[pass.first];
    const end = prefix[pass.end];
    return first === end ? [] : [{ ...pass, first, end }];
  });
}
export function drawableOutputs(drawables, passes = []) {
  const outputs = [];
  const seen = new Set();
  for (const [index, item] of drawables.entries()) {
    const roots = passes
      .filter((pass) => pass.first === index)
      .map((pass) => pass.opacity_ref);
    roots.push(item.map_ref ?? item.center_ref, item.opacity_ref);
    if (item.color_ref !== undefined) roots.push(item.color_ref);
    if (item.paint_refs !== undefined) roots.push(...item.paint_refs);
    for (const ref of roots)
      if (!seen.has(ref)) {
        seen.add(ref);
        outputs.push(ref);
      }
  }
  return outputs;
}
function finiteBits(bits) {
  requireValue(
    typeof bits === "string" && hex16.test(bits),
    "invalid f64 bits",
  );
  const view = new DataView(new ArrayBuffer(8));
  view.setBigUint64(0, BigInt(`0x${bits}`), false);
  const number = view.getFloat64(0, false);
  requireValue(Number.isFinite(number), "nonfinite sampled value");
  return number;
}
function inspectTextRun(run) {
  requireValue(
    hasFields(run, [
      "version",
      "profile",
      "geometry_sha256",
      "run_sha256",
      "font_size",
      "pixel_em",
      "glyph_count",
      "active_slots",
      "capture",
      "masks",
      "contributions",
    ]) &&
      run.version === 1 &&
      run.profile === "reference_glyph_paint_v1" &&
      typeof run.geometry_sha256 === "string" &&
      hex64.test(run.geometry_sha256) &&
      typeof run.run_sha256 === "string" &&
      hex64.test(run.run_sha256) &&
      Number.isFinite(run.font_size) &&
      run.font_size > 0 &&
      Number.isSafeInteger(run.pixel_em) &&
      run.pixel_em > 0 &&
      run.pixel_em <= 4096 &&
      Number.isSafeInteger(run.glyph_count) &&
      run.glyph_count > 0 &&
      run.glyph_count <= 4096 &&
      Array.isArray(run.active_slots) &&
      run.active_slots.length <= 16 &&
      Array.isArray(run.masks) &&
      Array.isArray(run.contributions) &&
      run.masks.length <= run.glyph_count &&
      run.contributions.length <= run.glyph_count,
    "invalid text run",
  );
  requireValue(
    run.active_slots.every(
      (v, i) =>
        Number.isInteger(v) &&
        v >= 0 &&
        v < 16 &&
        (i === 0 || v > run.active_slots[i - 1]),
    ),
    "invalid text slots",
  );
  const hashes = new Set();
  for (const asset of run.masks) {
    requireValue(
      hasFields(asset, [
        "source_ref",
        "capture_sha256",
        "pixel_width",
        "pixel_height",
      ]) &&
        typeof asset.capture_sha256 === "string" &&
        hex64.test(asset.capture_sha256) &&
        asset.source_ref === `sha256:${asset.capture_sha256}` &&
        !hashes.has(asset.capture_sha256) &&
        Number.isSafeInteger(asset.pixel_width) &&
        Number.isSafeInteger(asset.pixel_height) &&
        asset.pixel_width > 0 &&
        asset.pixel_height > 0 &&
        asset.pixel_width <= 16384 &&
        asset.pixel_height <= 16384 &&
        asset.pixel_width * asset.pixel_height <= maxCapturedPixels,
      "invalid text mask",
    );
    hashes.add(asset.capture_sha256);
  }
  let previous = -1,
    nextMask = 0,
    draw = 0,
    left = Infinity,
    top = Infinity,
    right = -Infinity,
    bottom = -Infinity;
  const slots = new Set();
  for (const glyph of run.contributions) {
    requireValue(
      hasFields(glyph, ["glyph_index", "mask_index", "left", "top", "slot"]) &&
        Number.isSafeInteger(glyph.glyph_index) &&
        glyph.glyph_index > previous &&
        glyph.glyph_index < run.glyph_count &&
        Number.isSafeInteger(glyph.mask_index) &&
        glyph.mask_index >= 0 &&
        glyph.mask_index <= nextMask &&
        glyph.mask_index < run.masks.length &&
        Number.isSafeInteger(glyph.left) &&
        Number.isSafeInteger(glyph.top) &&
        Number.isSafeInteger(glyph.slot) &&
        glyph.slot >= 0 &&
        glyph.slot < run.active_slots.length,
      "invalid text contribution",
    );
    previous = glyph.glyph_index;
    if (glyph.mask_index === nextMask) nextMask++;
    const mask = run.masks[glyph.mask_index];
    requireValue(
      Number.isSafeInteger(glyph.left + mask.pixel_width) &&
        Number.isSafeInteger(glyph.top + mask.pixel_height),
      "invalid text contribution extent",
    );
    slots.add(glyph.slot);
    draw += mask.pixel_width * mask.pixel_height;
    left = Math.min(left, glyph.left);
    top = Math.min(top, glyph.top);
    right = Math.max(right, glyph.left + mask.pixel_width);
    bottom = Math.max(bottom, glyph.top + mask.pixel_height);
  }
  const capture = run.contributions.length
    ? [left, top, right - left, bottom - top]
    : [0, 0, 1, 1];
  const scale = run.font_size / run.pixel_em;
  requireValue(
    nextMask === run.masks.length &&
      slots.size === run.active_slots.length &&
      Array.isArray(run.capture) &&
      run.capture.length === 4 &&
      run.capture.every((v, i) => v === capture[i]) &&
      capture[2] <= 8192 &&
      capture[3] <= 4096 &&
      capture[2] * capture[3] <= maxCapturedPixels &&
      draw <= maxCapturedPixels &&
      scale > 0 &&
      [
        capture[0],
        capture[1],
        capture[0] + capture[2],
        capture[1] + capture[3],
        capture[2],
        capture[3],
      ].every((v) => Number.isFinite(v * scale)),
    "invalid text capture",
  );
}
async function verifyTextRunHash(run) {
  const bits = new DataView(new ArrayBuffer(8));
  bits.setFloat64(0, run.font_size, false);
  const floatHex = bits.getBigUint64(0, false).toString(16).padStart(16, "0");
  const sort = (value) =>
    Array.isArray(value)
      ? value.map(sort)
      : value && typeof value === "object"
        ? Object.fromEntries(
            Object.keys(value)
              .sort()
              .map((key) => [key, sort(value[key])]),
          )
        : value;
  const fields = { ...run, font_size: floatHex };
  delete fields.run_sha256;
  requireValue(
    (await hashBytes(encoder.encode(JSON.stringify(sort(fields))))) ===
      run.run_sha256,
    "text run hash mismatch",
  );
}
function drawableAssets(item) {
  return item.kind === "image"
    ? [item.asset]
    : item.kind === "text"
      ? item.text_run.masks
      : [];
}
export function inspectSnapshot(scene, descriptor) {
  requireValue(
    scene?.format === "beatwright.draw_scene" &&
      [1, 2, 3, 4, 5].includes(scene.version) &&
      Object.hasOwn(scene, "composition") === scene.version >= 4,
    "unsupported snapshot format",
  );
  requireValue(
    scene.id === descriptor.id && identifier(scene.id),
    "snapshot identity mismatch",
  );
  requireValue(
    hex64.test(scene.digest) &&
      hex64.test(scene.plan_sha256) &&
      hex64.test(scene.author_sha256),
    "invalid snapshot hashes",
  );
  if (descriptor.digest)
    requireValue(
      scene.digest === descriptor.digest,
      "snapshot digest mismatch",
    );
  requireValue(typeof scene.plan === "string", "missing prepared plan");
  requireValue(
    scene.canvas &&
      Number.isSafeInteger(scene.canvas.width) &&
      Number.isSafeInteger(scene.canvas.height) &&
      scene.canvas.width > 0 &&
      scene.canvas.height > 0 &&
      scene.canvas.width <= 16384 &&
      scene.canvas.height <= 16384 &&
      scene.canvas.width * scene.canvas.height <= 16 * 1024 * 1024 &&
      typeof scene.canvas.space === "string" &&
      scene.canvas.space.length > 0,
    "invalid canvas",
  );
  requireValue(
    scene.exact_window &&
      typeof scene.exact_window === "object" &&
      !Array.isArray(scene.exact_window) &&
      Object.keys(scene.exact_window).length === 2 &&
      Object.hasOwn(scene.exact_window, "start") &&
      Object.hasOwn(scene.exact_window, "end"),
    "invalid scene window",
  );
  canonicalRational(scene.exact_window.start);
  canonicalRational(scene.exact_window.end);
  const durationOrder = compare(
    scene.exact_window.start,
    scene.exact_window.end,
  );
  requireValue(
    (scene.version === 1 ? durationOrder < 0 : durationOrder <= 0) &&
      Number.isFinite(scene.start_ms) &&
      Number.isFinite(scene.end_ms) &&
      scene.start_ms === rationalFloat(scene.exact_window.start) &&
      scene.end_ms === rationalFloat(scene.exact_window.end),
    "invalid scene window",
  );
  requireValue(
    Array.isArray(scene.drawables) && scene.drawables.length <= 64,
    "invalid drawable list",
  );
  const ids = new Set();
  for (const item of scene.drawables) {
    const affine = scene.version >= 3;
    const v4 = scene.version >= 4;
    const required = affine
      ? [
          "id",
          "kind",
          "map_ref",
          "opacity_ref",
          "local_space",
          "width",
          "height",
          "exact_window",
          "source_path",
          ...(item?.kind === "text"
            ? ["text_run", "paint_refs"]
            : item?.kind === "image"
              ? ["asset"]
              : v4
                ? []
                : ["fill"]),
          ...(v4 && item?.kind !== "text" ? ["color_ref"] : []),
        ]
      : [
          "id",
          "kind",
          "center_ref",
          "opacity_ref",
          "width",
          "height",
          "fill",
          ...(scene.version === 2 ? ["exact_window"] : []),
        ];
    requireValue(
      (item?.kind === "rect" ||
        (affine && item?.kind === "image") ||
        (scene.version === 5 && item?.kind === "text")) &&
        identifier(item.id) &&
        !ids.has(item.id) &&
        Object.keys(item).length === required.length &&
        required.every((key) => Object.hasOwn(item, key)),
      "invalid drawable identity",
    );
    ids.add(item.id);
    requireValue(
      identifier(affine ? item.map_ref : item.center_ref) &&
        identifier(item.opacity_ref) &&
        (!affine || identifier(item.local_space)) &&
        (!v4 || item.kind === "text" || identifier(item.color_ref)),
      "invalid property reference",
    );
    requireValue(
      Number.isFinite(item.width) &&
        item.width > 0 &&
        Number.isFinite(item.height) &&
        item.height > 0 &&
        (v4 || item.kind === "image" || /^#[0-9a-f]{6}$/.test(item.fill)),
      "invalid rectangle style",
    );
    if (item.kind === "text") {
      inspectTextRun(item.text_run);
      requireValue(
        Array.isArray(item.paint_refs) &&
          item.paint_refs.length === item.text_run.active_slots.length &&
          item.paint_refs.every(identifier),
        "invalid paint refs",
      );
    }
    if (affine) {
      requireValue(
        Array.isArray(item.source_path) &&
          item.source_path.length > 0 &&
          item.source_path.every(identifier) &&
          item.id === sourceDrawId(item.source_path),
        "invalid drawable source path",
      );
      if (item.kind === "image")
        requireValue(
          item.asset &&
            typeof item.asset === "object" &&
            !Array.isArray(item.asset) &&
            Object.keys(item.asset).length === 4 &&
            [
              "source_ref",
              "capture_sha256",
              "pixel_width",
              "pixel_height",
            ].every((key) => Object.hasOwn(item.asset, key)) &&
            /^sha256:[0-9a-f]{64}$/.test(item.asset.source_ref) &&
            hex64.test(item.asset.capture_sha256) &&
            Number.isSafeInteger(item.asset.pixel_width) &&
            Number.isSafeInteger(item.asset.pixel_height) &&
            item.asset.pixel_width > 0 &&
            item.asset.pixel_height > 0 &&
            item.asset.pixel_width <= 16384 &&
            item.asset.pixel_height <= 16384 &&
            item.asset.pixel_width * item.asset.pixel_height <=
              maxCapturedPixels,
          "invalid image asset",
        );
    }
    if (scene.version >= 2) {
      requireValue(
        item.exact_window &&
          typeof item.exact_window === "object" &&
          !Array.isArray(item.exact_window) &&
          Object.keys(item.exact_window).length === 2 &&
          Object.hasOwn(item.exact_window, "start") &&
          Object.hasOwn(item.exact_window, "end"),
        "invalid drawable window",
      );
      canonicalRational(item.exact_window.start);
      canonicalRational(item.exact_window.end);
      requireValue(
        compare(item.exact_window.start, item.exact_window.end) < 0,
        "invalid drawable window",
      );
    }
  }
  requireValue(
    scene.version !== 5 || scene.drawables.some((item) => item.kind === "text"),
    "draw scene v5 requires a text run",
  );
  if (scene.version >= 2) {
    const first = scene.drawables[0];
    const minStart = scene.drawables.reduce(
      (value, item) =>
        compare(item.exact_window.start, value) < 0
          ? item.exact_window.start
          : value,
      first?.exact_window.start ?? { numerator: "0", denominator: "1" },
    );
    const maxEnd = scene.drawables.reduce(
      (value, item) =>
        compare(item.exact_window.end, value) > 0
          ? item.exact_window.end
          : value,
      first?.exact_window.end ?? { numerator: "0", denominator: "1" },
    );
    requireValue(
      compare(scene.exact_window.start, minStart) === 0 &&
        compare(scene.exact_window.end, maxEnd) === 0,
      "scene window does not match drawable envelope",
    );
  }
  if (scene.version >= 4) {
    inspectComposition(scene);
    planPaint(
      {
        drawables: scene.drawables,
        passes: scene.composition.passes.map((pass) => ({
          ...pass,
          opacity: 1,
        })),
      },
      scene.canvas.width,
      scene.canvas.height,
      newPaintStats(),
    );
  }
  const outputs = drawableOutputs(scene.drawables, scene.composition?.passes);
  requireValue(
    Array.isArray(scene.outputs) &&
      scene.outputs.length === outputs.length &&
      scene.outputs.every((ref, index) => ref === outputs[index]),
    "snapshot output order mismatch",
  );
  return outputs;
}
export function inspectPlanRoots(planData, scene) {
  requireValue(Array.isArray(planData.instructions), "plan lacks instructions");
  const instructions = new Map(
    planData.instructions.map((item) => [item?.id, item]),
  );
  const root = (ref, kind, basis = {}) => {
    const instruction = instructions.get(ref);
    requireValue(
      instruction?.type?.kind === kind &&
        Object.entries(basis).every(
          ([key, value]) => instruction.type[key] === value,
        ) &&
        (instruction.query == null ||
          (typeof instruction.query === "object" &&
            !Array.isArray(instruction.query) &&
            instruction.query.local_domain == null)),
      `invalid drawable root ${ref}`,
    );
  };
  for (const item of scene.drawables) {
    if (scene.version >= 3)
      root(item.map_ref, "map", {
        source: item.local_space,
        destination: scene.canvas.space,
      });
    else root(item.center_ref, "point", { source: scene.canvas.space });
    root(item.opacity_ref, "scalar");
    if (scene.version >= 4)
      for (const ref of item.kind === "text"
        ? item.paint_refs
        : [item.color_ref])
        root(ref, "color", { color_space: "encoded_srgb" });
  }
  for (const pass of scene.composition?.passes ?? [])
    root(pass.opacity_ref, "scalar");
}
export function inspectResult(
  result,
  scene,
  drawables,
  outputs,
  space,
  passes = [],
  framePasses = [],
  offset = 0,
) {
  requireValue(
    hasFields(result, [
      "format",
      "version",
      "author_sha256",
      "plan_sha256",
      "results",
    ]) &&
      result.format === "beatwright.exact_result" &&
      result.version === 1 &&
      result.author_sha256 === scene.author_sha256 &&
      result.plan_sha256 === scene.plan_sha256 &&
      Array.isArray(result.results) &&
      result.results.length === 1,
    "sampled source identity mismatch",
  );
  const row = result.results[0];
  requireValue(
    hasFields(row, ["query_index", "status", "values"]) &&
      row.query_index === 0 &&
      row.status === "success" &&
      Array.isArray(row.values) &&
      row.values.length === outputs.length,
    "incomplete sampled frame",
  );
  const values = new Map();
  row.values.forEach((entry, index) => {
    requireValue(
      hasFields(entry, ["output", "value"]) && entry.output === outputs[index],
      "sampled output order mismatch",
    );
    values.set(entry.output, entry.value);
  });
  for (const { opacity_ref, first, end, ...pass } of passes) {
    framePasses.push({
      ...pass,
      first: first + offset,
      end: end + offset,
      opacity: sampledOpacity(values.get(opacity_ref)),
    });
  }
  return drawables.map((item) => {
    const center = values.get(
      scene.version >= 3 ? item.map_ref : item.center_ref,
    );
    const opacity = values.get(item.opacity_ref);
    if (scene.version >= 3) {
      requireValue(
        center?.type === "map" &&
          Object.keys(center).length === 9 &&
          [
            "type",
            "source",
            "destination",
            "a",
            "b",
            "c",
            "d",
            "tx",
            "ty",
          ].every((key) => Object.hasOwn(center, key)) &&
          center.source === item.local_space &&
          center.destination === space,
        "sampled type or space mismatch",
      );
      const map = Object.fromEntries(
        ["a", "b", "c", "d", "tx", "ty"].map((key) => [
          key,
          finiteBits(center[key]),
        ]),
      );
      return {
        id: item.id,
        kind: item.kind,
        map,
        source_space: item.local_space,
        destination_space: space,
        width: item.width,
        height: item.height,
        opacity: sampledOpacity(opacity),
        source_path: item.source_path,
        ...(item.kind === "text"
          ? {
              text_run: item.text_run,
              paints: item.paint_refs.map((ref) =>
                sampledColor(values.get(ref)),
              ),
            }
          : item.kind === "image"
            ? { asset: item.asset }
            : scene.version >= 4
              ? {}
              : { fill: item.fill }),
        ...(scene.version >= 4 && item.kind !== "text"
          ? { color: sampledColor(values.get(item.color_ref)) }
          : {}),
      };
    }
    requireValue(
      center?.type === "point" &&
        center.space === space &&
        opacity?.type === "scalar",
      "sampled type or space mismatch",
    );
    const x = finiteBits(center.x),
      y = finiteBits(center.y);
    const alpha = finiteBits(opacity.bits);
    requireValue(alpha >= 0 && alpha <= 1, "sampled opacity outside [0,1]");
    return {
      id: item.id,
      x,
      y,
      width: item.width,
      height: item.height,
      fill: item.fill,
      opacity: alpha,
    };
  });
}
async function hashBytes(bytes) {
  return Array.from(
    new Uint8Array(await crypto.subtle.digest("SHA-256", bytes)),
    (byte) => byte.toString(16).padStart(2, "0"),
  ).join("");
}
async function verifyConsumers(identity, sharedEngine) {
  const expected = identity.consumer_sha256;
  requireValue(
    expected &&
      typeof expected === "object" &&
      Object.keys(expected).length === consumerFiles.length &&
      consumerFiles.every(
        (name) =>
          hex64.test(expected[name]) &&
          sharedEngine?.consumer_sha256?.[name] === expected[name],
      ),
    "browser consumer identity mismatch",
  );
  const fingerprint = consumerFiles.map((name) => expected[name]).join(":");
  requireValue(
    consumerFingerprint === null || consumerFingerprint === fingerprint,
    "browser consumer generation changed; reload preview",
  );
  if (consumerFingerprint === fingerprint) return;
  for (const name of consumerFiles) {
    const response = await fetch(`/preview/${name}`, { cache: "no-store" });
    requireValue(response.ok, `browser consumer ${name} unavailable`);
    requireValue(
      (await hashBytes(await response.arrayBuffer())) === expected[name],
      `browser consumer ${name} bytes changed`,
    );
  }
  consumerFingerprint = fingerprint;
}
async function fetchJson(url) {
  const response = await fetch(url, { cache: "no-store" });
  if (!response.ok) throw new Error(`${url}: HTTP ${response.status}`);
  return response.json();
}

function surfaceBytes(surface) {
  return surface ? 4 * surface.width * surface.height : 0;
}

function mixedPreviewBytes() {
  let bytes = previewRasterBytes;
  for (const owner of canvasProviders) {
    bytes +=
      surfaceBytes(owner.canvas) +
      surfaceBytes(owner.paintSurface?.surface) +
      surfaceBytes(owner.paintPrefix?.surface) +
      surfaceBytes(owner.tint?.surface) +
      owner.capturedImageBytes +
      owner.pendingImageBytes +
      4 * (owner.livePassPixels + owner.liveRunPixels);
  }
  return bytes;
}

function admitCanvasAllocation(owner, bytes) {
  if (previewRasterBytes && canvasProviders.has(owner)) {
    requireValue(
      bytes <= maxPreviewRasterBytes - mixedPreviewBytes(),
      "Canvas preview overlap exceeds its byte budget",
    );
  }
}

export function reservePreviewRaster(bytes) {
  if (bytes > maxPreviewRasterBytes - mixedPreviewBytes())
    for (const owner of canvasProviders) owner.discardPaintPrefix();
  requireValue(
    bytes <= maxPreviewRasterBytes - mixedPreviewBytes(),
    "raster preview overlap exceeds its byte budget",
  );
  previewRasterBytes += bytes;
  let remaining = bytes;
  return (amount = remaining) => {
    requireValue(amount <= remaining, "invalid raster preview retirement");
    remaining -= amount;
    previewRasterBytes -= amount;
  };
}

function rasterFrameBytes(gridBytes) {
  return 5 * gridBytes + 3 * maxRasterEnvelope;
}

function rasterAlphaTransferBytes(alphaBytes) {
  // Stream chunks, assembly, digest input, worker transport, Wasm input
  // and ingress clone, and Rust-retained planes.
  return 7 * alphaBytes;
}

export function rasterGrid(readGrid) {
  const { cssWidth, cssHeight, dpr } = readGrid();
  const width = Math.round(cssWidth * dpr);
  const height = Math.round(cssHeight * dpr);
  const bytes = width * height * 4;
  const query = {
    width: String(width),
    height: String(height),
    css_width: String(cssWidth),
    css_height: String(cssHeight),
    dpr: String(dpr),
  };
  const admissible =
    width >= 1 &&
    width <= 4096 &&
    height >= 1 &&
    height <= 4096 &&
    cssWidth > 0 &&
    cssWidth <= 16384 &&
    cssHeight > 0 &&
    cssHeight <= 16384 &&
    dpr > 0 &&
    dpr <= 16 &&
    2 * bytes <= maxOwnerRasterBytes &&
    bytes + rasterFrameBytes(bytes) <= maxPreviewRasterBytes;
  return { width, height, bytes, query, admissible, key: canonical(query) };
}

function numberBits(number) {
  const view = new DataView(new ArrayBuffer(8));
  view.setFloat64(0, number);
  return view.getBigUint64(0).toString(16).padStart(16, "0");
}

function rasterGeometry([x, y, width, height]) {
  return { x, y, width, height, stride: width * 4 };
}

function inspectRasterAlphaSources(sources, grid) {
  const table = new Map();
  requireValue(
    Array.isArray(sources) && sources.length <= maxRasterAlphaSources,
    "invalid prepared Alpha8 source table",
  );
  let bytes = 0;
  for (const source of sources) {
    requireValue(
      hasFields(source, ["sha256", "width", "height"]) &&
        typeof source.sha256 === "string" &&
        hex64.test(source.sha256) &&
        !table.has(`alpha8:${source.sha256}`) &&
        Number.isSafeInteger(source.width) &&
        Number.isSafeInteger(source.height) &&
        source.width > 0 &&
        source.height > 0 &&
        source.width <= grid.width &&
        source.height <= grid.height,
      "invalid prepared Alpha8 source",
    );
    bytes += source.width * source.height;
    table.set(`alpha8:${source.sha256}`, source);
  }
  requireValue(bytes <= maxRasterAlphaBytes, "prepared Alpha8 byte limit");
  return table;
}

function inspectRasterAlphaBindings(bindings, scenes, sources) {
  const table = new Map();
  let bytes = 0;
  requireValue(
    Array.isArray(bindings) && bindings.length <= maxRasterAlphaSources,
    "invalid prepared Alpha8 producer bindings",
  );
  const commonDigestFields = [
    "source_sha256",
    "drawable_sha256",
    "png_sha256",
    "sha256",
  ];
  for (const binding of bindings) {
    // Verify producer metadata as well as image bytes. Text also needs a font identity.
    const text = binding?.producer_profile === "host-raqm-whole-run-v1";
    const path = binding?.producer_profile === "host-resvg-path-v1";
    const digestFields = text
      ? ["font_sha256", ...commonDigestFields]
      : commonDigestFields;
    const registration = text ? "baseline_union_v1" : "centered_viewport_v1";
    const source = sources.get(`alpha8:${binding?.sha256}`);
    const key = canonical([binding?.scene_id, binding?.drawable_id]);
    requireValue(
      hasFields(binding, [
        "entry",
        "scene_id",
        "drawable_id",
        "producer_profile",
        "registration",
        "width",
        "height",
        ...digestFields,
      ]) &&
        identifier(binding.entry) &&
        identifier(binding.scene_id) &&
        identifier(binding.drawable_id) &&
        scenes.some(
          (scene) =>
            scene.entry === binding.entry &&
            scene.scene_id === binding.scene_id,
        ) &&
        !table.has(key) &&
        (text || path) &&
        binding.registration === registration &&
        digestFields.every(
          (field) =>
            typeof binding[field] === "string" && hex64.test(binding[field]),
        ) &&
        source &&
        binding.width === source.width &&
        binding.height === source.height,
      "invalid prepared Alpha8 producer binding",
    );
    bytes += source.width * source.height;
    table.set(key, binding);
  }
  requireValue(
    bytes <= maxRasterAlphaBytes,
    "prepared Alpha8 producer byte limit",
  );
  return table;
}

function withinRasterFit(
  [x, y, width, height],
  [logicalWidth, logicalHeight],
  grid,
) {
  const widthLimited = grid.width * logicalHeight <= grid.height * logicalWidth;
  const denominator = widthLimited ? logicalWidth : logicalHeight;
  const numerator = widthLimited ? grid.width : grid.height;
  const within = (start, size, logical, backing) =>
    2 * start * denominator >= backing * denominator - logical * numerator &&
    2 * (start + size) * denominator <=
      backing * denominator + logical * numerator;
  return (
    within(x, width, logicalWidth, grid.width) &&
    within(y, height, logicalHeight, grid.height)
  );
}

function inspectRasterAlpha(item, drawable, sources, usedSources, grid) {
  const source = sources.get(item.source_identity);
  const byte = (value) => Number.isInteger(value) && value >= 0 && value <= 255;
  const destination = item.destination;
  requireValue(
    hasFields(item, [
      "kind",
      "provenance",
      "source_identity",
      "destination",
      "paint",
      "opacity",
      "translation",
    ]) &&
      drawable?.kind === "image" &&
      source &&
      source.width === drawable.asset.pixel_width &&
      source.height === drawable.asset.pixel_height &&
      canonical(item.provenance.source_path) ===
        canonical(drawable.source_path) &&
      Array.isArray(destination) &&
      destination.length === 4 &&
      destination.every(Number.isSafeInteger) &&
      destination[0] >= 0 &&
      destination[1] >= 0 &&
      destination[2] === source.width &&
      destination[3] === source.height &&
      destination[0] + source.width <= grid.width &&
      destination[1] + source.height <= grid.height &&
      canonical(item.translation) === canonical(destination.slice(0, 2)) &&
      Array.isArray(item.paint) &&
      item.paint.length === 4 &&
      item.paint.every(byte) &&
      byte(item.opacity),
    "invalid prepared Alpha8 operator",
  );
  usedSources.add(item.source_identity);
}

function projectRasterOperators(operators, active, grid) {
  return operators.flatMap((item) => {
    if (item.kind === "rectangle" || item.kind === "alpha") {
      const id = item.provenance.item_id;
      if (!active.has(id)) return [];
      const leaf = active.get(id) ?? item;
      if (leaf.kind === "alpha")
        return [
          {
            type: "alpha",
            opacity: leaf.opacity,
            clip: null,
            alpha: leaf.source_identity,
            paint: leaf.paint,
            translation: leaf.translation,
            destination: rasterGeometry(leaf.destination),
          },
        ];
      return [
        {
          type: "rectangle",
          opacity: leaf.opacity,
          clip: null,
          identity: leaf.source_identity,
          grid,
          edges: leaf.logical_edges_f64_bits,
          rgba: leaf.rgba,
          destination: rasterGeometry(leaf.destination),
        },
      ];
    }
    requireValue(item.kind === "group", "unknown prepared raster operator");
    const children = projectRasterOperators(item.children, active, grid);
    return children.length
      ? [
          {
            type: "group",
            opacity: item.opacity,
            clip: rasterGeometry(item.clip),
            children,
          },
        ]
      : [];
  });
}

function inspectRasterOperators(
  operators,
  scene,
  index,
  buildId,
  sources,
  usedSources,
  grid,
) {
  const rows = [];
  const passes = [];
  const visit = (items, parent, depth) => {
    requireValue(
      Array.isArray(items) && depth <= 16,
      "invalid prepared raster tree",
    );
    for (const item of items) {
      const { provenance } = item;
      requireValue(
        provenance.build === buildId &&
          provenance.scene === scene.id &&
          provenance.frame_index === index,
        "prepared raster operator provenance changed",
      );
      if (item.kind === "alpha") {
        inspectRasterAlpha(
          item,
          scene.drawables[rows.length],
          sources,
          usedSources,
          grid,
        );
        requireValue(
          withinRasterFit(
            item.destination,
            [scene.canvas.width, scene.canvas.height],
            grid,
          ),
          "prepared Alpha8 operator extends outside fitted canvas",
        );
        rows.push(item);
      } else if (item.kind === "rectangle") {
        requireValue(
          scene.drawables[rows.length]?.kind === "rect",
          "prepared rectangle operator requires a published rectangle",
        );
        rows.push(item);
      } else {
        requireValue(item.kind === "group", "unknown prepared raster operator");
        const pass = {
          id: provenance.item_id,
          parent_id: parent,
          first: rows.length,
          end: null,
        };
        passes.push(pass);
        visit(item.children, pass.id, depth + 1);
        pass.end = rows.length;
      }
    }
  };
  visit(operators, null, 0);
  requireValue(
    rows.length === scene.drawables.length &&
      rows.every(
        (item, i) => item.provenance.item_id === scene.drawables[i].id,
      ) &&
      passes.length === scene.composition.passes.length &&
      passes.every((pass, i) =>
        Object.entries(pass).every(
          ([key, value]) => value === scene.composition.passes[i][key],
        ),
      ),
    "prepared raster operator tree changes ordered scene membership",
  );
  return rows;
}

function inspectRasterAlternatives(alternatives, rows, leaves, scene, budget) {
  const statesById = new Map();
  if (alternatives === undefined) return statesById;
  requireValue(
    Array.isArray(alternatives) && alternatives.length <= rows.length,
    "invalid prepared raster alternatives",
  );
  let previousIndex = -1;
  for (const alternative of alternatives) {
    requireValue(
      hasFields(alternative, ["id", "states"]),
      "invalid prepared raster alternative row",
    );
    const index = rows.findIndex((row) => row.id === alternative.id);
    const { states } = alternative;
    requireValue(
      index > previousIndex &&
        Array.isArray(states) &&
        states.length > 0 &&
        states.length <= budget.remaining,
      "prepared raster alternative rows are unordered or exceed their limit",
    );
    previousIndex = index;
    budget.remaining -= states.length;
    const baseline = leaves[index];
    const row = rows[index];
    const { start, end } = scene.drawables[index].exact_window;
    requireValue(
      canonical(row.window) === canonical([start, end]) &&
        canonical(baseline.provenance.source_path) ===
          canonical(scene.drawables[index].source_path),
      "prepared raster alternative changes its source row",
    );
    let previousCut = start;
    for (const state of states) {
      requireValue(
        hasFields(state, ["cut", "map", "operator"]),
        "invalid prepared raster alternative state",
      );
      const { cut, map, operator } = state;
      canonicalRational(cut);
      requireValue(
        compare(previousCut, cut) < 0 && compare(cut, end) < 0,
        "prepared raster cuts are unordered or outside their row window",
      );
      previousCut = cut;
      requireValue(
        hasFields(map, ["a", "b", "c", "d", "tx", "ty"]) &&
          Object.values(map).every(Number.isFinite) &&
          ["a", "b", "c", "d"].every((key) =>
            Object.is(map[key], row.map?.[key]),
          ),
        "prepared raster alternative changes its linear map",
      );
      requireValue(
        hasFields(operator, [
          "kind",
          "provenance",
          "source_identity",
          "logical_edges_f64_bits",
          "destination",
          "rgba",
          "opacity",
        ]) &&
          baseline.kind === "rectangle" &&
          operator.kind === "rectangle" &&
          canonical(operator.provenance) === canonical(baseline.provenance) &&
          operator.source_identity === baseline.source_identity &&
          canonical(operator.rgba) === canonical(baseline.rgba) &&
          operator.opacity === baseline.opacity &&
          Array.isArray(operator.logical_edges_f64_bits) &&
          operator.logical_edges_f64_bits.length === 4 &&
          Array.isArray(operator.destination) &&
          operator.destination.length === 4 &&
          operator.destination.every(Number.isSafeInteger) &&
          operator.destination.slice(2).every((dimension) => dimension > 0),
        "prepared raster alternative changes the rectangle leaf",
      );
      operator.logical_edges_f64_bits.forEach(finiteBits);
    }
    statesById.set(alternative.id, states);
  }
  return statesById;
}

function activeRasterOperators(scene, member, time, side, grid) {
  const active = new Map();
  for (const item of activeDrawables(scene, time, side)) {
    let operator = null;
    for (const state of member.alternatives.get(item.id) ?? []) {
      const order = compare(state.cut, time);
      if (order > 0 || (order === 0 && side === "left")) break;
      operator = state.operator;
    }
    active.set(item.id, operator);
  }
  return projectRasterOperators(member.operators, active, grid);
}

function activeRasterAlpha(layers, sources) {
  const active = new Set();
  const visit = (items) => {
    for (const layer of items) {
      if (layer.type === "alpha") active.add(layer.alpha);
      if (layer.type === "group") visit(layer.children);
    }
  };
  visit(layers);
  return Array.from(active, (identity) => sources.get(identity));
}

async function fetchRasterAlpha(source, query, signal) {
  const response = await fetch(
    `/api/shared-engine/raster-coverage?${new URLSearchParams({
      ...query,
      source: source.sha256,
    })}`,
    { cache: "no-store", signal },
  );
  const length = source.width * source.height;
  const reader = response.body?.getReader();
  requireValue(reader, "Alpha8 response is not streamable");
  try {
    requireValue(
      response.ok &&
        response.headers.get("Content-Type") === "application/octet-stream" &&
        response.headers.get("Content-Length") === String(length),
      `invalid Alpha8 response (HTTP ${response.status})`,
    );
    const bytes = new Uint8Array(length);
    let offset = 0;
    for (;;) {
      signal.throwIfAborted();
      const { done, value } = await reader.read();
      if (done) break;
      requireValue(
        offset + value.byteLength <= length,
        "Alpha8 response exceeds its byte limit",
      );
      bytes.set(value, offset);
      offset += value.byteLength;
    }
    requireValue(
      offset === length && (await hashBytes(bytes)) === source.sha256,
      "Alpha8 response identity changed",
    );
    signal.throwIfAborted();
    return { ...source, bytes };
  } catch (error) {
    await reader.cancel().catch(() => {});
    throw error;
  } finally {
    reader.releaseLock();
  }
}

async function fetchRasterJson(path, query, signal) {
  const response = await fetch(
    `/api/shared-engine/${path}?${new URLSearchParams(query)}`,
    {
      cache: "no-store",
      signal,
    },
  );
  const reader = response.body?.getReader();
  requireValue(reader, "raster response is not streamable");
  const chunks = [];
  let length = 0;
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      length += value.length;
      requireValue(
        length <= maxRasterEnvelope,
        "raster response exceeds its byte limit",
      );
      chunks.push(value);
    }
  } catch (error) {
    await reader.cancel().catch(() => {});
    throw error;
  } finally {
    reader.releaseLock();
  }
  const bytes = new Uint8Array(length);
  let offset = 0;
  for (const chunk of chunks) {
    bytes.set(chunk, offset);
    offset += chunk.length;
  }
  const envelope = JSON.parse(decoder.decode(bytes));
  if (response.ok) return envelope;
  if (
    response.status === 422 &&
    envelope.detail?.code === "raster_unsupported"
  ) {
    if (path === "raster-preparation")
      return { unsupported: envelope.detail.message };
    throw new Error(`Raster frame refused: ${envelope.detail.message}`);
  }
  throw new Error(`Shared ${path}: HTTP ${response.status}`);
}
/**
 * @param {any} asset
 * @param {string} buildId
 * @param {AbortSignal} signal
 * @param {number} byteLimit
 * @param {(bytes: number) => void} [charge]
 * @param {(bytes: number) => void} [reserve]
 */
export async function loadCapturedImage(
  asset,
  buildId,
  signal,
  byteLimit,
  charge = () => {},
  reserve = () => {},
) {
  const response = await fetch(
    `/api/assets/${asset.capture_sha256}?build=${encodeURIComponent(buildId)}`,
    { cache: "no-store", signal },
  );
  requireValue(
    response.ok,
    `captured image ${asset.capture_sha256} unavailable`,
  );
  const chunks = [];
  let length = 0;
  const reader = response.body?.getReader();
  requireValue(reader, "captured image response is not streamable");
  try {
    const limit = Math.min(maxCapturedBytes, byteLimit);
    const advertised = response.headers?.get("Content-Length");
    const expected = advertised == null ? limit : Number(advertised);
    requireValue(
      Number.isSafeInteger(expected) && expected > 0 && expected <= limit,
      "captured image exceeds byte limit",
    );
    // Admit the full bounded payload before asking the stream for a chunk.
    reserve(expected);
    charge(expected);
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      length += value.byteLength;
      requireValue(length <= expected, "captured image exceeds byte limit");
      chunks.push(value);
    }
  } catch (error) {
    await reader.cancel().catch(() => {});
    throw error;
  } finally {
    reader.releaseLock?.();
  }
  charge(2 * length);
  const bytes = new Uint8Array(length);
  let offset = 0;
  for (const chunk of chunks) {
    bytes.set(chunk, offset);
    offset += chunk.byteLength;
  }
  chunks.length = 0;
  charge(length);
  requireValue(
    (await hashBytes(bytes)) === asset.capture_sha256,
    "captured image hash mismatch",
  );
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  requireValue(
    bytes.length >= 33 &&
      [137, 80, 78, 71, 13, 10, 26, 10].every(
        (byte, index) => bytes[index] === byte,
      ) &&
      view.getUint32(8, false) === 13 &&
      bytes[12] === 73 &&
      bytes[13] === 72 &&
      bytes[14] === 68 &&
      bytes[15] === 82 &&
      bytes[24] === 8 &&
      bytes[25] === 6 &&
      bytes[26] === 0 &&
      bytes[27] === 0 &&
      bytes[28] === 0 &&
      view.getUint32(16, false) === asset.pixel_width &&
      view.getUint32(20, false) === asset.pixel_height &&
      view.getUint32(16, false) <= 16384 &&
      view.getUint32(20, false) <= 16384 &&
      view.getUint32(16, false) * view.getUint32(20, false) <=
        maxCapturedPixels,
    "captured image PNG header mismatch",
  );
  charge(2 * length + 4 * asset.pixel_width * asset.pixel_height);
  const blob = new Blob([bytes], { type: "image/png" });
  let image;
  if (typeof createImageBitmap === "function") {
    image = await createImageBitmap(blob, {
      colorSpaceConversion: "none",
      premultiplyAlpha: "none",
    });
  } else {
    const url = URL.createObjectURL(blob);
    try {
      image = new Image();
      image.src = url;
      await image.decode();
    } finally {
      URL.revokeObjectURL(url);
    }
  }
  if (signal.aborted) {
    image.close?.();
    throw new Error("Captured image preparation cancelled");
  }
  if (
    (image.naturalWidth ?? image.width) !== asset.pixel_width ||
    (image.naturalHeight ?? image.height) !== asset.pixel_height
  ) {
    image.close?.();
    throw new Error("Shared scene: captured image dimensions mismatch");
  }
  return { image, bytes: length };
}

function releaseSurface(surface) {
  surface.width = 0;
  surface.height = 0;
}

function resizeSurface(surface, width, height) {
  if (surface.width === width && surface.height === height) return;
  // Attribute updates are separate. Keep one axis empty until both fit.
  surface.height = 0;
  surface.width = width;
  surface.height = height;
}

function allocateSurface(width, height, readOften = false) {
  const surface =
    typeof OffscreenCanvas === "function"
      ? new OffscreenCanvas(width, height)
      : document.createElement("canvas");
  try {
    resizeSurface(surface, width, height);
    const ctx = surface.getContext("2d", {
      colorSpace: "srgb",
      willReadFrequently: readOften,
    });
    requireValue(
      ctx && !ctx.isContextLost?.(),
      "Canvas 2D surface unavailable",
    );
    return { surface, ctx };
  } catch (error) {
    releaseSurface(surface);
    throw error;
  }
}

function needsTint(color) {
  return color && (color.r !== 1 || color.g !== 1 || color.b !== 1);
}
function discardTint(owner) {
  if (owner.tint) releaseSurface(owner.tint.surface);
  owner.tint = null;
}
function preparedImage(image, asset, color, owner) {
  if (color === undefined) return image;
  if (owner.tint?.digest !== asset.capture_sha256) discardTint(owner);
  let entry = owner.tint;
  requireValue(!entry?.ctx.isContextLost?.(), "image tint surface lost");
  if (
    entry &&
    entry.r === color.r &&
    entry.g === color.g &&
    entry.b === color.b
  )
    return entry.surface;
  const width = asset.pixel_width;
  const height = asset.pixel_height;
  const pixelsBytes = 4 * width * height;
  const tinted = needsTint(color);
  admitCanvasAllocation(
    owner,
    (entry ? 0 : pixelsBytes) + (tinted ? pixelsBytes : 0),
  );
  entry ??= allocateSurface(width, height, true);
  try {
    // v4 samples a premultiplied surface even for neutral RGB, which affects filtered edges.
    entry.ctx.globalCompositeOperation = "copy";
    entry.ctx.drawImage(image, 0, 0);
    if (tinted) {
      const pixels = entry.ctx.getImageData(0, 0, width, height);
      const rgba = pixels.data;
      for (let index = 0; index < rgba.length; index += 4) {
        rgba[index] = Math.round(rgba[index] * color.r);
        rgba[index + 1] = Math.round(rgba[index + 1] * color.g);
        rgba[index + 2] = Math.round(rgba[index + 2] * color.b);
      }
      entry.ctx.putImageData(pixels, 0, 0);
      owner.paintStats.tint_readback_pixels += width * height;
    }
    requireValue(!entry.ctx.isContextLost?.(), "image tint surface lost");
    Object.assign(entry, {
      digest: asset.capture_sha256,
      r: color.r,
      g: color.g,
      b: color.b,
    });
    owner.tint = entry;
    return entry.surface;
  } catch (error) {
    owner.tint = null;
    releaseSurface(entry.surface);
    throw error;
  }
}

function intersectBounds(parent, bounds) {
  const x = Math.max(parent.x, bounds.x);
  const y = Math.max(parent.y, bounds.y);
  return {
    x,
    y,
    width: Math.max(
      0,
      Math.min(parent.x + parent.width, bounds.x + bounds.width) - x,
    ),
    height: Math.max(
      0,
      Math.min(parent.y + parent.height, bounds.y + bounds.height) - y,
    ),
  };
}

export function planPaint(frame, width, height, stats) {
  const root = {
    end: frame.drawables.length,
    bounds: { x: 0, y: 0, width, height },
    children: [],
    live: width * height,
  };
  const stack = [root];
  const charge = (pixels) => {
    stats.peak_charged_pixels = Math.max(stats.peak_charged_pixels, pixels);
    requireValue(
      pixels <= maxPaintPixels,
      "composition exceeds 16 Mi-pixel live surface budget",
    );
  };
  charge(root.live);
  let next = 0;
  // Start cold so admission is deterministic across seeks. The actual cache
  // may save the first readback when the preceding frame used the same tint.
  let cached = null;
  for (const [index, item] of frame.drawables.entries()) {
    while (stack.at(-1).end <= index) stack.pop();
    let parent = stack.at(-1);
    while (frame.passes[next]?.first === index) {
      const pass = frame.passes[next++];
      requireValue(
        Number.isSafeInteger(pass.end) &&
          pass.end > index &&
          pass.end <= parent.end &&
          stack.length <= 8 &&
          Number.isFinite(pass.opacity) &&
          pass.opacity >= 0 &&
          pass.opacity <= 1,
        "invalid active pass interval or opacity",
      );
      const bounds = intersectBounds(parent.bounds, pass.bounds);
      const area = bounds.width * bounds.height;
      stats.pass_work_pixels += area;
      requireValue(
        stats.pass_work_pixels <= maxPassWorkPixels,
        "composition exceeds 32 Mi-pixel pass work budget",
      );
      const live = parent.live + area;
      charge(live);
      if (cached && live + cached.pixels > maxPaintPixels) cached = null;
      const group = {
        bounds,
        live,
        opacity: pass.opacity,
        end: pass.end,
        children: [],
      };
      if (area) parent.children.push(group);
      stack.push(group);
      parent = group;
    }
    if (parent.bounds.width && parent.bounds.height) {
      if (item.kind === "text") {
        cached = null;
        const run = item.text_run;
        const area = run.capture[2] * run.capture[3];
        let largest = 0,
          draw = 0;
        for (const glyph of run.contributions) {
          const mask = run.masks[glyph.mask_index];
          const pixels = mask.pixel_width * mask.pixel_height;
          largest = Math.max(largest, pixels);
          draw += pixels;
        }
        charge(parent.live + area + 2 * largest);
        stats.tint_work_pixels += area + draw;
        requireValue(
          stats.tint_work_pixels + stats.pass_work_pixels <= maxPassWorkPixels,
          "composition exceeds 32 Mi-pixel text work budget",
        );
      }
      if (item.kind === "image" && item.color !== undefined) {
        const pixels = item.asset.pixel_width * item.asset.pixel_height;
        charge(parent.live + pixels);
        const { r, g, b } = item.color;
        const digest = item.asset.capture_sha256;
        if (
          !cached ||
          cached.digest !== digest ||
          cached.r !== r ||
          cached.g !== g ||
          cached.b !== b
        ) {
          if (needsTint(item.color)) charge(parent.live + 2 * pixels);
          // Preparation work counts every source copy, including neutral RGB.
          // Only non-neutral RGB also needs a temporary straight RGBA8 readback.
          stats.tint_work_pixels += pixels;
          requireValue(
            stats.tint_work_pixels <= maxPassWorkPixels,
            "composition exceeds 32 Mi-pixel image preparation work budget",
          );
          cached = { digest, r, g, b, pixels };
        }
      }
      parent.children.push(item);
    }
  }
  requireValue(
    stats.tint_work_pixels + stats.pass_work_pixels <= maxPassWorkPixels,
    "composition exceeds 32 Mi-pixel total work budget",
  );
  requireValue(next === frame.passes.length, "active pass order mismatch");
  return root;
}

function drawLeaf(ctx, item, owner) {
  const color = item.color;
  ctx.globalAlpha = item.opacity * (color?.a ?? 1);
  if (!item.map) {
    ctx.fillStyle = item.fill;
    ctx.fillRect(
      item.x - item.width / 2,
      item.y - item.height / 2,
      item.width,
      item.height,
    );
    return;
  }
  const { a, b, c, d, tx, ty } = item.map;
  ctx.save();
  try {
    ctx.transform(a, b, c, d, tx, ty);
    if (item.kind === "text") {
      const run = item.text_run;
      const [left, top, width, height] = run.capture;
      discardTint(owner);
      admitCanvasAllocation(owner, 4 * width * height);
      const entry = allocateSurface(width, height);
      owner.liveRunPixels += width * height;
      try {
        for (const glyph of run.contributions) {
          const asset = run.masks[glyph.mask_index];
          const paint = item.paints[glyph.slot];
          const image = preparedImage(
            owner.images.get(asset.capture_sha256),
            asset,
            paint,
            owner,
          );
          entry.ctx.globalAlpha = paint.a;
          entry.ctx.drawImage(image, glyph.left - left, glyph.top - top);
        }
        requireValue(!entry.ctx.isContextLost?.(), "text run surface lost");
        const scale = run.font_size / run.pixel_em;
        ctx.drawImage(
          entry.surface,
          left * scale,
          top * scale,
          width * scale,
          height * scale,
        );
      } finally {
        releaseSurface(entry.surface);
        owner.liveRunPixels -= width * height;
      }
    } else if (item.kind === "image") {
      const image = preparedImage(
        owner.images.get(item.asset.capture_sha256),
        item.asset,
        color,
        owner,
      );
      ctx.drawImage(
        image,
        -item.width / 2,
        -item.height / 2,
        item.width,
        item.height,
      );
    } else {
      ctx.fillStyle = color
        ? `color(srgb ${color.r} ${color.g} ${color.b})`
        : item.fill;
      ctx.fillRect(-item.width / 2, -item.height / 2, item.width, item.height);
    }
  } finally {
    ctx.restore();
  }
}
function drawPassChildren(ctx, nodes, owner) {
  for (const node of nodes) {
    if (!node.children) {
      drawLeaf(ctx, node, owner);
      continue;
    }
    const { x, y, width, height } = node.bounds;
    const occupied = owner.tint
      ? owner.tint.surface.width * owner.tint.surface.height
      : 0;
    if (node.live + occupied > maxPaintPixels) discardTint(owner);
    else
      owner.paintStats.peak_charged_pixels = Math.max(
        owner.paintStats.peak_charged_pixels,
        node.live + occupied,
      );
    admitCanvasAllocation(owner, 4 * width * height);
    const pass = allocateSurface(width, height);
    owner.livePassPixels += width * height;
    try {
      pass.ctx.translate(-x, -y);
      drawPassChildren(pass.ctx, node.children, owner);
      requireValue(!pass.ctx.isContextLost?.(), "isolated pass surface lost");
      ctx.globalAlpha = node.opacity;
      ctx.drawImage(pass.surface, x, y);
    } finally {
      releaseSurface(pass.surface);
      owner.livePassPixels -= width * height;
    }
  }
}
function newPaintStats() {
  return {
    peak_charged_pixels: 0,
    pass_work_pixels: 0,
    tint_work_pixels: 0,
    tint_readback_pixels: 0,
  };
}
export class SharedSceneProvider {
  /** @type {Promise<unknown>} */
  operations;

  constructor(
    evaluator,
    scenes,
    canvas,
    buildId,
    images = new Map(),
    imageController = null,
  ) {
    this.evaluator = evaluator;
    this.scenes = scenes;
    this.canvas = canvas;
    this.buildId = buildId;
    this.closed = false;
    this.epoch = 0;
    this.running = false;
    this.latest = null;
    this.inFlight = null;
    this.lastFrame = null;
    this.frameError = null;
    this.failedTime = null;
    this.operations = Promise.resolve();
    this.images = images;
    this.tint = null;
    this.livePassPixels = 0;
    this.liveRunPixels = 0;
    this.capturedImageBytes = 0;
    this.pendingImageBytes = 0;
    this.paintStats = newPaintStats();
    this.paintSurface = null;
    this.paintPrefix = null;
    this.previousPaintNodes = [];
    this.imageController = imageController;
    this.raster = null;
    this.pendingRasterFrame = null;
    this.rasterSurface = null;
    this.frameController = null;
    this.rasterIntent = null;
    this.failedGrid = null;
    /** @type {Map<string, any>} */
    this.timelineImages = new Map();
  }

  /** @param {ProviderOptions} options */
  static async prepare(options) {
    if (options.kind !== "shared")
      throw new TypeError("SharedSceneProvider requires shared scene options");
    const {
      descriptors,
      buildId,
      sharedEngine,
      time,
      canvas,
      readGrid = null,
      replaceCanvas = null,
      signal,
    } = options;
    const wasmSha256 = sharedEngine?.wasm_sha256;
    requireValue(
      typeof buildId === "string" && buildId && hex64.test(wasmSha256),
      "missing build or pinned Wasm hash",
    );
    requireValue(
      Array.isArray(descriptors) && descriptors.length <= 4,
      "invalid scene descriptors",
    );
    let evaluator;
    let provider;
    const images = new Map();
    const imageController = new AbortController();
    const preparationSignal = signal
      ? AbortSignal.any([signal, imageController.signal])
      : imageController.signal;
    let capturedBytes = 0;
    let capturedPixels = 0;
    try {
      preparationSignal.throwIfAborted();
      const identity = await fetchJson("/api/shared-engine/identity");
      requireValue(
        identity?.profile === "beatwright.shared_engine_bundle_v1" &&
          identity.protocol === "beatwright.owned_json_v1" &&
          identity.wasm_sha256 === wasmSha256 &&
          hex64.test(identity.native_sha256) &&
          identity.numerical_profile === "beatwright.libm_0_2_16_v1" &&
          identity.clock_profile === "beatwright.exact_clocks_v1" &&
          sharedEngine?.profile === identity.profile &&
          sharedEngine?.protocol === identity.protocol &&
          sharedEngine?.native_sha256 === identity.native_sha256 &&
          sharedEngine?.numerical_profile === identity.numerical_profile &&
          sharedEngine?.clock_profile === identity.clock_profile,
        "shared engine identity changed",
      );
      await verifyConsumers(identity, sharedEngine);
      evaluator = await OwnedEvaluator.open({
        wasmUrl: "/api/shared-engine/wasm",
        expectedSha256: wasmSha256,
        transportCredits: credits,
      });
      preparationSignal.throwIfAborted();
      const scenes = [];
      for (const descriptor of descriptors) {
        preparationSignal.throwIfAborted();
        requireValue(
          descriptor && typeof descriptor.id === "string",
          "invalid scene descriptor",
        );
        const sceneUrl = new URL(descriptor.scene_url, location.href);
        requireValue(
          sceneUrl.origin === location.origin &&
            sceneUrl.pathname ===
              `/api/shared-engine/scene/${descriptor.digest}` &&
            hex64.test(descriptor.digest) &&
            sceneUrl.searchParams.get("build") === buildId &&
            [...sceneUrl.searchParams.keys()].length === 1,
          "scene URL does not bind digest and build",
        );
        const received = await fetchJson(sceneUrl.href);
        requireValue(
          typeof received.manifest === "string" &&
            typeof received.plan === "string",
          "snapshot lacks exact manifest or plan bytes",
        );
        const digest = Array.from(
          new Uint8Array(
            await crypto.subtle.digest(
              "SHA-256",
              encoder.encode(received.manifest),
            ),
          ),
          (byte) => byte.toString(16).padStart(2, "0"),
        ).join("");
        requireValue(
          digest === received.digest && digest === descriptor.digest,
          "snapshot manifest digest mismatch",
        );
        const manifest = JSON.parse(received.manifest);
        requireValue(
          Object.hasOwn(received, "reference_sources") ===
            (manifest?.version === 5),
          "reference sources require draw scene v5",
        );
        requireValue(
          manifest &&
            typeof manifest === "object" &&
            !Array.isArray(manifest) &&
            !Object.hasOwn(manifest, "plan") &&
            !Object.hasOwn(manifest, "digest") &&
            !Object.hasOwn(manifest, "manifest"),
          "invalid snapshot manifest",
        );
        const scene = { ...manifest, plan: received.plan, digest };
        requireValue(
          received.id === scene.id &&
            received.author_sha256 === scene.author_sha256 &&
            received.plan_sha256 === scene.plan_sha256,
          "snapshot envelope identity mismatch",
        );
        const outputs = inspectSnapshot(scene, descriptor);
        for (const item of scene.drawables)
          if (item.kind === "text") await verifyTextRunHash(item.text_run);
        const planHash = Array.from(
          new Uint8Array(
            await crypto.subtle.digest("SHA-256", encoder.encode(scene.plan)),
          ),
          (byte) => byte.toString(16).padStart(2, "0"),
        ).join("");
        requireValue(
          planHash === scene.plan_sha256,
          "prepared plan hash mismatch",
        );
        const planData = JSON.parse(scene.plan);
        requireValue(
          planData?.format === "beatwright.exact_fixture" &&
            planData.version === 1 &&
            planData.author_sha256 === scene.author_sha256 &&
            typeof planData.author_payload === "string",
          "prepared source identity mismatch",
        );
        const authorHash = Array.from(
          new Uint8Array(
            await crypto.subtle.digest(
              "SHA-256",
              encoder.encode(planData.author_payload),
            ),
          ),
          (byte) => byte.toString(16).padStart(2, "0"),
        ).join("");
        requireValue(
          authorHash === scene.author_sha256,
          "prepared author bytes mismatch",
        );
        inspectPlanRoots(planData, scene);
        if (scenes.length) {
          const prior = scenes[0].scene.canvas;
          requireValue(
            prior.width === scene.canvas.width &&
              prior.height === scene.canvas.height &&
              prior.space === scene.canvas.space,
            "shared scenes use different canvases",
          );
        }
        scenes.push({
          scene,
          outputs,
          plan: null,
          selection: null,
          selectedOutputs: null,
        });
      }
      provider = new SharedSceneProvider(
        evaluator,
        scenes,
        canvas,
        buildId,
        images,
        imageController,
      );
      if (
        readGrid &&
        scenes.length &&
        scenes.every(({ scene }) => scene.version === 4)
      ) {
        const grid = rasterGrid(readGrid);
        if (grid.admissible) {
          const prepared = await provider.prepareRaster(
            grid,
            identity,
            preparationSignal,
          );
          if (!prepared.unsupported) {
            provider.raster = {
              readGrid,
              replaceCanvas,
              identity,
              prepared,
              grid,
            };
            provider.lastFrame = await provider.sample(
              time,
              null,
              preparationSignal,
            );
            return provider;
          }
        }
      }
      provider.trackCanvas();
      for (const entry of scenes) {
        entry.plan = await evaluator.load(encoder.encode(entry.scene.plan), {
          signal: preparationSignal,
        });
      }
      const assets = new Map();
      for (const { scene } of scenes)
        for (const item of scene.drawables)
          for (const asset of drawableAssets(item)) {
            const prior = assets.get(asset.capture_sha256);
            if (prior) {
              requireValue(
                prior.pixel_width === asset.pixel_width &&
                  prior.pixel_height === asset.pixel_height,
                "captured image dimensions disagree",
              );
              continue;
            }
            capturedPixels += asset.pixel_width * asset.pixel_height;
            requireValue(
              capturedPixels <= maxBuildCapturedPixels,
              "captured images exceed build pixel limit",
            );
            assets.set(asset.capture_sha256, asset);
          }
      for (const asset of assets.values()) {
        capturedBytes += await provider.loadImage(
          asset,
          preparationSignal,
          maxBuildCapturedBytes - capturedBytes,
        );
      }
      provider.lastFrame = await provider.sample(time);
      return provider;
    } catch (error) {
      if (provider) provider.close();
      else {
        imageController.abort();
        evaluator?.close();
      }
      throw error;
    }
  }

  intervals() {
    return this.scenes.map(({ scene }) => ({ end_ms: scene.end_ms }));
  }

  trackCanvas() {
    if (previewRasterBytes)
      requireValue(
        surfaceBytes(this.canvas) <=
          maxPreviewRasterBytes - mixedPreviewBytes(),
        "Canvas preview overlap exceeds its byte budget",
      );
    canvasProviders.add(this);
  }

  chargePendingImage(bytes) {
    requireValue(!this.closed, "provider closed");
    this.imageController?.signal.throwIfAborted();
    admitCanvasAllocation(this, Math.max(0, bytes - this.pendingImageBytes));
    this.pendingImageBytes = bytes;
  }

  async loadImage(asset, signal, byteLimit, reserve) {
    requireValue(!this.closed, "provider closed");
    signal.throwIfAborted();
    let charged = 0;
    try {
      const captured = await loadCapturedImage(
        asset,
        this.buildId,
        signal,
        byteLimit,
        (bytes) => {
          signal.throwIfAborted();
          this.chargePendingImage(this.pendingImageBytes - charged + bytes);
          charged = bytes;
        },
        reserve,
      );
      if (this.closed || signal.aborted) {
        captured.image.close?.();
        throw new Error("Captured image preparation cancelled");
      }
      this.images.set(asset.capture_sha256, captured.image);
      this.capturedImageBytes += 4 * asset.pixel_width * asset.pixel_height;
      return captured.bytes;
    } finally {
      this.pendingImageBytes -= charged;
      if (this.closed && !this.pendingImageBytes) canvasProviders.delete(this);
    }
  }

  async prepareRaster(grid, engine, signal) {
    const release = reservePreviewRaster(3 * maxRasterEnvelope);
    let retained = false;
    try {
      const result = await fetchRasterJson(
        "raster-preparation",
        {
          build: this.buildId,
          ...grid.query,
        },
        signal,
      );
      if (result.unsupported) return result;
      const identity = result.preparation?.identity;
      const receiptBytes =
        typeof result.preparation_json === "string"
          ? encoder.encode(result.preparation_json)
          : null;
      requireValue(
        result.profile === rasterPreviewProfile &&
          hex64.test(identity) &&
          receiptBytes &&
          (await hashBytes(receiptBytes)) === identity,
        "invalid raster preparation identity",
      );
      const receipt = JSON.parse(result.preparation_json);
      const { width, height } = this.scenes[0].scene.canvas;
      const wantedGrid = {
        logical: [width, height],
        backing: [grid.width, grid.height],
        css: [grid.query.css_width, grid.query.css_height].map((value) =>
          numberBits(Number(value)),
        ),
        dpr: numberBits(Number(grid.query.dpr)),
      };
      requireValue(
        receipt.build_id === this.buildId &&
          receipt.profile ===
            "experimental_encoded_straight_byte_source_over_v1" &&
          canonical(receipt.engine) === canonical(engine) &&
          canonical(receipt.grid) === canonical(wantedGrid) &&
          Array.isArray(receipt.scenes) &&
          receipt.scenes.length === this.scenes.length &&
          Array.isArray(receipt.membership) &&
          receipt.membership.length === this.scenes.length,
        "raster preparation build, engine, grid, or scene set changed",
      );
      const alternativeBudget = { remaining: maxRasterAlternativeStates };
      const sources = inspectRasterAlphaSources(
        Object.hasOwn(receipt, "alpha_sources") ? receipt.alpha_sources : [],
        grid,
      );
      const bindings = inspectRasterAlphaBindings(
        Object.hasOwn(receipt, "alpha_bindings") ? receipt.alpha_bindings : [],
        receipt.scenes,
        sources,
      );
      const usedSources = new Set();
      const members = this.scenes.map(({ scene }, index) => {
        const member = receipt.scenes[index];
        const { rows, passes, operators, alternatives } =
          receipt.membership[index];
        requireValue(
          member.scene_id === scene.id &&
            member.version === scene.version &&
            member.manifest_sha256 === scene.digest &&
            member.plan_sha256 === scene.plan_sha256 &&
            hex64.test(member.snapshot_sha256) &&
            canonical(member.canvas) ===
              canonical([scene.canvas.space, width, height]) &&
            Array.isArray(rows) &&
            rows.length === scene.drawables.length &&
            rows.every((row, item) => row.id === scene.drawables[item].id) &&
            Array.isArray(passes) &&
            passes.length === scene.composition.passes.length &&
            passes.every(
              (pass, item) => pass.id === scene.composition.passes[item].id,
            ) &&
            Array.isArray(operators),
          "raster preparation omits or changes a drawable or pass",
        );
        const leaves = inspectRasterOperators(
          operators,
          scene,
          index,
          this.buildId,
          sources,
          usedSources,
          grid,
        );
        leaves.forEach((leaf, item) => {
          if (leaf.kind !== "alpha") return;
          const key = canonical([scene.id, rows[item].id]);
          const binding = bindings.get(key);
          const published = scene.drawables[item].asset;
          requireValue(
            binding &&
              `alpha8:${binding.sha256}` === leaf.source_identity &&
              binding.png_sha256 === published.capture_sha256 &&
              canonical(rows[item].asset) === canonical(published),
            "prepared Alpha8 producer changes its published drawable",
          );
          bindings.delete(key);
        });
        return {
          operators,
          alternatives: inspectRasterAlternatives(
            alternatives,
            rows,
            leaves,
            scene,
            alternativeBudget,
          ),
        };
      });
      requireValue(
        usedSources.size === sources.size && bindings.size === 0,
        "unused prepared Alpha8 source or producer binding",
      );
      signal.throwIfAborted();
      release(3 * maxRasterEnvelope - receiptBytes.byteLength);
      const alphaBytes = [...sources.values()].reduce(
        (sum, source) => sum + source.width * source.height,
        0,
      );
      // Admission covers the first replacement and subsequent paints, even
      // when every plane is inactive at the initial sample time.
      const retainedSurfaceBytes = Math.max(
        this.rasterSurface?.bytes ?? 0,
        grid.bytes,
      );
      if (
        2 * grid.bytes + alphaBytes > maxOwnerRasterBytes ||
        receiptBytes.byteLength +
          retainedSurfaceBytes +
          rasterFrameBytes(grid.bytes) +
          rasterAlphaTransferBytes(alphaBytes) >
          maxPreviewRasterBytes
      )
        return {
          unsupported: "steady-state raster preview exceeds its byte budget",
        };
      retained = true;
      return {
        identity,
        grid: receipt.grid,
        members,
        sources,
        release,
      };
    } finally {
      if (!retained) release();
    }
  }

  discardRasterFrame() {
    const frame = this.pendingRasterFrame;
    this.pendingRasterFrame = null;
    if (frame) {
      frame.pixels = null;
      frame.release();
    }
  }

  async sampleRaster(time, side, signal) {
    requireValue(!this.closed, "provider closed");
    const cancellation = signal
      ? AbortSignal.any([signal, this.imageController.signal])
      : this.imageController.signal;
    cancellation.throwIfAborted();
    this.discardRasterFrame();
    const grid = rasterGrid(this.raster.readGrid);
    requireValue(
      grid.admissible,
      "raster backing grid exceeds its byte or geometry limit",
    );
    if (grid.key !== this.raster.grid.key) {
      const prepared = await this.prepareRaster(
        grid,
        this.raster.identity,
        cancellation,
      );
      requireValue(
        !prepared.unsupported,
        `raster backing grid refused: ${prepared.unsupported}`,
      );
      if (cancellation.aborted) {
        prepared.release();
        cancellation.throwIfAborted();
      }
      this.raster.prepared.release();
      this.raster.prepared = prepared;
      this.raster.grid = grid;
    }
    const { prepared } = this.raster;
    const release = reservePreviewRaster(rasterFrameBytes(grid.bytes));
    try {
      const result = await fetchRasterJson(
        "raster-frame",
        {
          build: this.buildId,
          ...grid.query,
          preparation: prepared.identity,
          ...time,
          ...(side ? { side } : {}),
        },
        cancellation,
      );
      const geometry = rasterGeometry([0, 0, grid.width, grid.height]);
      const layers = this.scenes.flatMap(({ scene }, index) =>
        activeRasterOperators(
          scene,
          prepared.members[index],
          time,
          side,
          prepared.grid,
        ),
      );
      const expected = {
        op: "request",
        version: 1,
        profile: "straight-encoded-v1",
        geometry,
        layers,
      };
      requireValue(
        result.profile === rasterPreviewProfile &&
          result.preparation === prepared.identity &&
          result.build_id === this.buildId &&
          hex64.test(result.snapshot_identity) &&
          canonical(result.engine) === canonical(this.raster.identity) &&
          canonical(result.time) === canonical(time) &&
          result.side === side &&
          canonical(result.request) === canonical(expected),
        "sampled raster frame disagrees with its prepared identity or operators",
      );
      const sources = activeRasterAlpha(layers, prepared.sources);
      const alphaBytes = sources.reduce(
        (sum, source) => sum + source.width * source.height,
        0,
      );
      requireValue(
        2 * grid.bytes + alphaBytes <= maxOwnerRasterBytes,
        "raster backing and Alpha8 sources exceed the owner byte limit",
      );
      const releaseAlpha = reservePreviewRaster(
        rasterAlphaTransferBytes(alphaBytes),
      );
      let rendered;
      try {
        const alphaSources = [];
        for (const source of sources)
          alphaSources.push(
            await fetchRasterAlpha(
              source,
              {
                build: this.buildId,
                preparation: prepared.identity,
                ...grid.query,
              },
              cancellation,
            ),
          );
        rendered = await this.evaluator.rasterFrame(
          encoder.encode(JSON.stringify(result.request)),
          grid.bytes,
          { signal: cancellation, alphaSources },
        );
      } finally {
        releaseAlpha();
      }
      cancellation.throwIfAborted();
      requireValue(
        canonical(rendered.geometry) === canonical(geometry),
        "raster frame geometry changed",
      );
      const frame = {
        grid,
        pixels: rendered.bytes,
        timeMs: rationalFloat(time),
        release,
      };
      this.pendingRasterFrame = frame;
      return frame;
    } catch (error) {
      release();
      throw error;
    }
  }

  async sample(timeMs, side = null, signal) {
    const frame = await this.sampleExact(exactNumber(timeMs), side, signal);
    frame.timeMs = timeMs;
    return frame;
  }

  async sampleExact(exactTime, side = null, signal) {
    requireValue(
      !this.closed && (side === null || side === "left" || side === "right"),
      "provider closed or invalid endpoint side",
    );
    const validated = canonicalRational(exactTime);
    const time = {
      numerator: validated.numerator,
      denominator: validated.denominator,
    };
    const operation = this.operations.then(async () =>
      this.raster
        ? this.sampleRaster(time, side, signal)
        : this.#sampleSelected(time, side, signal),
    );
    this.operations = operation.catch(() => {});
    return operation;
  }

  async #sampleSelected(time, side, signal) {
    requireValue(!this.closed, "provider closed");
    const timeMs = rationalFloat(time);
    const drawables = [];
    const passes = [];
    for (const entry of this.scenes) {
      signal?.throwIfAborted();
      const { scene, plan } = entry;
      const active = activeDrawables(scene, time, side);
      if (!active.length) continue;
      const activePasses = projectPasses(scene, active);
      const outputs = drawableOutputs(active, activePasses);
      if (
        !entry.selectedOutputs ||
        entry.selectedOutputs.length !== outputs.length ||
        !entry.selectedOutputs.every((ref, index) => ref === outputs[index])
      ) {
        if (entry.selection) {
          const old = entry.selection;
          entry.selection = null;
          entry.selectedOutputs = null;
          await this.evaluator.drop(old);
        }
        entry.selection = await this.evaluator.select(plan, outputs, {
          signal,
        });
        entry.selectedOutputs = outputs;
      }
      const query = {
        format: "beatwright.exact_batch",
        version: 1,
        outputs,
        queries: [{ kind: "global", time, side }],
      };
      const bytes = await this.evaluator.sample(
        entry.selection,
        encoder.encode(canonical(query)),
        { signal },
      );
      const result = JSON.parse(decoder.decode(bytes));
      drawables.push(
        ...inspectResult(
          result,
          scene,
          active,
          outputs,
          scene.canvas.space,
          activePasses,
          passes,
          drawables.length,
        ),
      );
    }
    signal?.throwIfAborted();
    requireValue(!this.closed, "provider closed");
    return this.scenes.some(({ scene }) => scene.version >= 4)
      ? { timeMs, drawables, composition_profile: compositionProfile, passes }
      : { timeMs, drawables };
  }

  paintResources() {
    const area = (entry) =>
      entry ? entry.surface.width * entry.surface.height : 0;
    return {
      ...this.paintStats,
      live_staging_pixels: area(this.paintSurface),
      live_prefix_pixels: area(this.paintPrefix),
      live_tint_pixels: area(this.tint),
      live_pass_pixels: this.livePassPixels,
      live_captured_image_bytes: this.capturedImageBytes,
      pending_image_bytes: this.pendingImageBytes,
      mixed_preview_charged_bytes: mixedPreviewBytes(),
      ...(this.raster
        ? {
            live_raster_surface_bytes: this.rasterSurface?.bytes ?? 0,
            live_raster_frame_bytes: this.pendingRasterFrame?.grid.bytes ?? 0,
            raster_preview_charged_bytes: previewRasterBytes,
          }
        : {}),
    };
  }

  discardPaintPrefix() {
    if (this.paintPrefix) releaseSurface(this.paintPrefix.surface);
    this.paintPrefix = null;
    this.previousPaintNodes = [];
  }

  paintComposition(staged, plan, width, height) {
    const pixels = width * height;
    const peak = this.paintStats.peak_charged_pixels;
    const retainedTint = surfaceBytes(this.tint?.surface) / 4;
    const pendingCanvas = Math.max(0, pixels * 4 - surfaceBytes(this.canvas));
    const mixedPeak =
      mixedPreviewBytes() -
      surfaceBytes(this.paintPrefix?.surface) +
      4 * (peak + pixels - plan.live) +
      pendingCanvas;
    const hasRoom =
      typeof HTMLCanvasElement === "function" &&
      this.canvas instanceof HTMLCanvasElement &&
      pixels <= 512 * 1024 &&
      peak + retainedTint + pixels <= maxPaintPixels &&
      (!previewRasterBytes || mixedPeak <= maxPreviewRasterBytes);
    if (!hasRoom) this.discardPaintPrefix();
    else {
      const keys = [];
      let remaining = 128 * 1024;
      const account = (name, value) => {
        remaining -= 6 * name.length + 24;
        if (typeof value === "string") remaining -= 6 * value.length;
        if (remaining < 0) throw prefixKeyLimit;
        return value;
      };
      for (const node of plan.children.slice(0, 64)) {
        try {
          keys.push(JSON.stringify(node, account));
        } catch (error) {
          if (error !== prefixKeyLimit) throw error;
          break;
        }
      }
      if (
        this.paintPrefix &&
        (this.paintPrefix.surface.width !== width ||
          this.paintPrefix.surface.height !== height ||
          this.paintPrefix.ctx.isContextLost?.() ||
          this.paintPrefix.keys.some((key, index) => key !== keys[index]))
      )
        this.discardPaintPrefix();
      if (!this.paintPrefix) {
        let count = 0;
        while (
          count < keys.length &&
          keys[count] === this.previousPaintNodes[count]
        )
          count++;
        const stable = plan.children.slice(0, count);
        if (
          stable.some(
            (node) =>
              node.children || node.kind === "image" || node.kind === "text",
          )
        ) {
          try {
            const prefix = allocateSurface(width, height);
            this.paintPrefix = { ...prefix, keys: keys.slice(0, count) };
            prefix.surface.addEventListener?.("contextlost", () => {
              if (this.paintPrefix?.surface === prefix.surface)
                this.discardPaintPrefix();
            });
            prefix.ctx.fillStyle = "#0c1520";
            prefix.ctx.fillRect(0, 0, width, height);
            drawPassChildren(prefix.ctx, stable, this);
            requireValue(
              !prefix.ctx.isContextLost?.(),
              "composition prefix surface lost",
            );
          } catch {
            this.discardPaintPrefix();
            discardTint(this);
          }
        }
      }
      this.previousPaintNodes = keys;
    }
    staged.globalAlpha = 1;
    if (this.paintPrefix) {
      this.paintStats.peak_charged_pixels = peak + retainedTint + pixels;
      staged.drawImage(this.paintPrefix.surface, 0, 0);
    } else {
      staged.fillStyle = "#0c1520";
      staged.fillRect(0, 0, width, height);
    }
    drawPassChildren(
      staged,
      plan.children.slice(this.paintPrefix?.keys.length ?? 0),
      this,
    );
  }

  paintRaster(frame) {
    requireValue(
      frame === this.pendingRasterFrame && frame.pixels,
      "raster frame is no longer owned",
    );
    const { grid, pixels } = frame;
    const old = this.rasterSurface;
    let canvas;
    try {
      canvas = this.canvas.cloneNode(false);
      resizeSurface(canvas, grid.width, grid.height);
      requireValue(
        canvas.width === grid.width && canvas.height === grid.height,
        "Canvas backing differs from the admitted raster grid",
      );
      const context = canvas.getContext("2d", { colorSpace: "srgb" });
      requireValue(
        context && !context.isContextLost?.(),
        "raster Canvas 2D unavailable",
      );
      const rgba = new Uint8ClampedArray(
        pixels.buffer,
        pixels.byteOffset,
        pixels.byteLength,
      );
      context.putImageData(new ImageData(rgba, grid.width, grid.height), 0, 0);
      requireValue(!context.isContextLost?.(), "raster Canvas surface lost");
      const [width, height] = this.raster.prepared.grid.logical;
      const scale = Math.min(grid.width / width, grid.height / height);
      // Paint the preview backdrop in CSS below the transparent exact backing.
      canvas.style.backgroundImage = "linear-gradient(#0c1520, #0c1520)";
      canvas.style.backgroundRepeat = "no-repeat";
      canvas.style.backgroundPosition = "center";
      canvas.style.backgroundSize = `${(100 * width * scale) / grid.width}% ${(100 * height * scale) / grid.height}%`;
      canvas.dataset.rasterPreview = "prepared";
      if (old) {
        if (this.raster.replaceCanvas)
          this.raster.replaceCanvas(canvas, old.canvas);
        else old.canvas.replaceWith?.(canvas);
      }
      this.canvas = canvas;
      const release = frame.release;
      release(rasterFrameBytes(grid.bytes) - grid.bytes);
      this.rasterSurface = { canvas, bytes: grid.bytes, release };
      this.pendingRasterFrame = null;
      frame.pixels = null;
      if (old) {
        releaseSurface(old.canvas);
        old.release();
      }
      this.lastFrame = frame;
      this.frameError = null;
      this.failedTime = null;
      this.failedGrid = null;
    } catch (error) {
      if (canvas) releaseSurface(canvas);
      this.discardRasterFrame();
      throw error;
    }
  }

  paint(frame = this.lastFrame) {
    if (this.closed || !frame) return;
    if (this.raster) {
      this.paintRaster(frame);
      if (this.canvas.dataset)
        this.canvas.dataset.frameTimeMs = String(frame.timeMs);
      return;
    }
    requireValue(
      this.scenes.some(({ scene }) => scene.version >= 4)
        ? Array.isArray(frame.passes) &&
            frame.composition_profile === compositionProfile
        : !Object.hasOwn(frame, "passes") &&
            !Object.hasOwn(frame, "composition_profile"),
      "composition frame is missing its pass order",
    );
    for (const item of frame.drawables) {
      if (!item.map) continue;
      requireValue(
        ["a", "b", "c", "d", "tx", "ty"].every((key) =>
          Number.isFinite(item.map[key]),
        ) &&
          Number.isFinite(item.opacity) &&
          item.opacity >= 0 &&
          item.opacity <= 1 &&
          drawableAssets(item).every((asset) =>
            this.images.has(asset.capture_sha256),
          ),
        "incomplete affine frame",
      );
    }
    const canvas = this.canvas;
    const { width, height } = this.scenes[0]?.scene.canvas || {
      width: canvas.width || 960,
      height: canvas.height || 540,
    };
    const ctx = canvas.getContext("2d");
    requireValue(ctx && !ctx.isContextLost?.(), "Canvas 2D unavailable");
    if (frame.passes) {
      this.paintStats = newPaintStats();
      try {
        const plan = planPaint(frame, width, height, this.paintStats);
        this.paintStats.peak_charged_pixels = Math.max(
          this.paintStats.peak_charged_pixels,
          plan.live +
            (this.tint
              ? this.tint.surface.width * this.tint.surface.height
              : 0),
        );
        if (!this.paintSurface) {
          admitCanvasAllocation(this, 4 * width * height);
          this.paintSurface = allocateSurface(width, height);
        }
        const staged = this.paintSurface.ctx;
        this.paintComposition(staged, plan, width, height);
        requireValue(!staged.isContextLost?.(), "composition surface lost");
        if (canvas.width !== width || canvas.height !== height)
          admitCanvasAllocation(this, 4 * width * height);
        resizeSurface(canvas, width, height);
        ctx.globalAlpha = 1;
        ctx.drawImage(this.paintSurface.surface, 0, 0);
      } catch (error) {
        if (this.paintSurface) releaseSurface(this.paintSurface.surface);
        this.paintSurface = null;
        this.discardPaintPrefix();
        discardTint(this);
        throw error;
      }
    } else {
      this.discardPaintPrefix();
      if (canvas.width !== width || canvas.height !== height)
        admitCanvasAllocation(this, 4 * width * height);
      resizeSurface(canvas, width, height);
      ctx.globalAlpha = 1;
      ctx.fillStyle = "#0c1520";
      ctx.fillRect(0, 0, width, height);
      for (const item of frame.drawables) drawLeaf(ctx, item, this);
      ctx.globalAlpha = 1;
    }
    this.lastFrame = frame;
    if (canvas.dataset) canvas.dataset.frameTimeMs = String(frame.timeMs);
    this.frameError = null;
    this.failedTime = null;
  }

  /**
   * @param {number} timeMs
   * @param {{seek?: boolean, onError?: (error: Error) => void, onRecovery?: () => void}} [options]
   */
  render(timeMs, { seek = false, onError, onRecovery } = {}) {
    if (this.closed) return;
    const grid = this.raster ? rasterGrid(this.raster.readGrid).key : null;
    const pending = this.latest ?? this.inFlight;
    if (!seek) {
      if (pending?.timeMs === timeMs && pending.grid === grid) return;
      if (!this.running && this.hasFrameResult(timeMs, grid)) return;
    }
    if (seek || (this.raster && this.rasterIntent !== grid)) {
      this.epoch++;
      this.frameController?.abort();
    }
    this.rasterIntent = grid;
    this.latest = {
      timeMs,
      epoch: this.epoch,
      onError,
      onRecovery,
      grid,
      seek,
    };
    if (this.running) return;
    this.running = true;
    void this.drain();
  }

  hasFrameResult(timeMs, grid) {
    return (
      (this.lastFrame?.timeMs === timeMs &&
        (this.lastFrame.grid?.key ?? null) === grid) ||
      (this.failedTime === timeMs && this.failedGrid === grid)
    );
  }

  async drain() {
    while (!this.closed && this.latest) {
      const request = this.latest;
      this.latest = null;
      if (!request.seek && this.hasFrameResult(request.timeMs, request.grid))
        continue;
      this.inFlight = request;
      const controller = new AbortController();
      this.frameController = controller;
      let notify;
      try {
        const frame = await this.sample(
          request.timeMs,
          null,
          controller.signal,
        );
        if (!this.closed && request.epoch === this.epoch) {
          const recovering = this.frameError !== null;
          this.paint(frame);
          if (recovering) notify = request.onRecovery;
        } else if (this.pendingRasterFrame === frame) this.discardRasterFrame();
      } catch (error) {
        if (!this.closed && request.epoch === this.epoch) {
          this.frameError = error;
          this.failedTime = request.timeMs;
          this.failedGrid = request.grid;
          notify = () => request.onError?.(error);
        }
      } finally {
        this.frameController = null;
        this.inFlight = null;
      }
      try {
        notify?.();
      } catch (error) {
        globalThis.reportError?.(error);
      }
    }
    this.running = false;
  }

  close() {
    if (this.closed) return;
    this.closed = true;
    this.epoch++;
    this.latest = null;
    this.frameController?.abort();
    this.imageController?.abort();
    this.discardRasterFrame();
    this.raster?.prepared.release();
    if (this.rasterSurface) {
      releaseSurface(this.rasterSurface.canvas);
      this.rasterSurface.release();
      this.rasterSurface = null;
    }
    if (this.paintSurface) releaseSurface(this.paintSurface.surface);
    this.paintSurface = null;
    this.discardPaintPrefix();
    discardTint(this);
    for (const image of this.images.values()) image.close?.();
    this.images.clear();
    this.capturedImageBytes = 0;
    if (canvasProviders.has(this)) {
      releaseSurface(this.canvas);
      // A browser decode can settle after cancellation. Its lease stays live.
      if (!this.pendingImageBytes) canvasProviders.delete(this);
    }
    for (const entry of this.scenes) {
      entry.selection = null;
      entry.selectedOutputs = null;
    }
    this.evaluator?.close();
  }
}

// Construct the palette in the host byte order used by ImageData.
const pathGrays = new Uint32Array(256);
const grayBytes = new Uint8ClampedArray(pathGrays.buffer);
for (let i = 0; i < 256; i++) {
  const code = Math.trunc((i - 16) * 1.164);
  grayBytes.set([code, code, code, 255], 4 * i);
}

// Match the Rust painter's limited-range BT.601 expansion, including
// truncation before clamping. Browser video conversion can round differently.
/** @param {Uint8Array} planes @param {Pick<ImageData, "data" | "width" | "height">} image */
export function expandPathFrame(planes, image) {
  const { width, height, data } = image;
  const pixels = width * height;
  if (planes.length === pixels && data.length === 4 * pixels) {
    const packed = new Uint32Array(data.buffer, data.byteOffset, pixels);
    for (let i = 0; i < pixels; i++) packed[i] = pathGrays[planes[i]];
    return;
  }
  requireValue(
    width % 2 === 0 &&
      height % 2 === 0 &&
      planes.length === pixels * 1.5 &&
      data.length === pixels * 4,
    "invalid path color planes",
  );
  for (let row = 0; row < height; row++) {
    const chroma = pixels + (row >> 1) * (width >> 1);
    for (let x = 0; x < width; x++) {
      const n = row * width + x;
      const offset = chroma + (x >> 1);
      const y = (planes[n] - 16) * 1.164;
      const u = planes[offset] - 128;
      const v = planes[offset + pixels / 4] - 128;
      data[4 * n] = Math.trunc(y + 1.596 * v);
      data[4 * n + 1] = Math.trunc(y - 0.392 * u - 0.813 * v);
      data[4 * n + 2] = Math.trunc(y + 2.017 * u);
      data[4 * n + 3] = 255;
    }
  }
}

export class TimelineSceneProvider extends SharedSceneProvider {
  paths = false;

  /** @param {TimelineSceneOptions} options */
  static async prepare(options) {
    if (options.kind !== "timeline")
      throw new TypeError(
        "TimelineSceneProvider requires compiled timeline options",
      );
    const { timeline, buildId, time, canvas, signal } = options;
    const [width, height] = timeline.canvas ?? [];
    requireValue(
      hex64.test(buildId) &&
        [width, height].every(
          (v) => Number.isSafeInteger(v) && v > 0 && v <= 16384,
        ) &&
        Number.isSafeInteger(timeline.duration_ms) &&
        timeline.duration_ms > 0,
      "invalid compiled timeline metadata",
    );
    const provider = new TimelineSceneProvider(
      null,
      [
        {
          scene: {
            version: 4,
            canvas: { width, height },
            end_ms: timeline.duration_ms,
          },
        },
      ],
      canvas,
      buildId,
      new Map(),
      new AbortController(),
    );
    provider.timelineImages = new Map();
    provider.paths = timeline.kind === "connected_paths";
    try {
      provider.trackCanvas();
      provider.lastFrame = await provider.sample(time, null, signal);
      return provider;
    } catch (error) {
      provider.close();
      throw error;
    }
  }

  async sample(timeMs, side = null, signal) {
    const operation = this.operations.then(async () => {
      requireValue(
        !this.closed && side === null,
        "invalid compiled timeline request",
      );
      const maximum = this.scenes[0].scene.end_ms;
      const timelineTimeMs = Math.max(0, Math.min(timeMs, maximum));
      const time = exactNumber(timelineTimeMs);
      const cancellation = signal
        ? AbortSignal.any([signal, this.imageController.signal])
        : this.imageController.signal;
      const query = new URLSearchParams({ build: this.buildId, ...time });
      const deadline = performance.now() + 30000;
      let response;
      do {
        cancellation.throwIfAborted();
        response = await fetch(`/api/timeline-frame?${query}`, {
          cache: "no-store",
          signal: cancellation,
        });
        if (response.status !== 429 || performance.now() >= deadline) break;
        await response.body?.cancel();
        await new Promise((resolve) => setTimeout(resolve, 1000));
      } while (true);
      requireValue(
        response.ok,
        `compiled timeline frame: HTTP ${response.status}`,
      );
      if (this.paths) {
        const { width, height } = this.scenes[0].scene.canvas;
        const size = Number(response.headers.get("content-length"));
        const mode = response.headers.get("x-beatwright-format");
        const sampleMs = response.headers.get("x-beatwright-sample");
        requireValue(
          response.headers.get("content-type") === "application/octet-stream" &&
            (mode === "gray8" || mode === "yuv420p") &&
            sampleMs &&
            response.headers.get("x-beatwright-build") === this.buildId &&
            response.headers.get("x-beatwright-time") ===
              `${time.numerator}/${time.denominator}` &&
            width * height <= maxBuildCapturedPixels &&
            width % 2 === 0 &&
            height % 2 === 0 &&
            size === width * height * (mode === "gray8" ? 1 : 1.5),
          "invalid path frame response",
        );
        const planes = new Uint8Array(await response.arrayBuffer());
        cancellation.throwIfAborted();
        requireValue(planes.length === size, "truncated path frame");
        const pixels = new ImageData(width, height);
        expandPathFrame(planes, pixels);
        return { pixels, timeMs, timelineTimeMs, sampleMs };
      }
      const frame = await response.json();
      requireValue(
        frame.build === this.buildId &&
          frame.numerator === time.numerator &&
          frame.denominator === time.denominator &&
          frame.composition_profile === compositionProfile &&
          Array.isArray(frame.passes) &&
          frame.passes.length === 0 &&
          Array.isArray(frame.drawables) &&
          frame.drawables.length <= 1024,
        "invalid compiled timeline frame",
      );
      const active = new Map();
      let pixels = 0;
      for (const row of frame.drawables) {
        const asset = row.asset;
        requireValue(
          row.kind === "image" &&
            hex64.test(asset?.capture_sha256) &&
            [asset.pixel_width, asset.pixel_height].every(
              (v) => Number.isSafeInteger(v) && v > 0 && v <= 16384,
            ),
          "invalid compiled timeline image",
        );
        const digest = asset.capture_sha256;
        const prior = active.get(digest) ?? this.timelineImages.get(digest);
        requireValue(
          !prior ||
            (prior.pixel_width === asset.pixel_width &&
              prior.pixel_height === asset.pixel_height),
          "compiled timeline image dimensions changed",
        );
        if (!active.has(digest)) {
          pixels += asset.pixel_width * asset.pixel_height;
          requireValue(
            pixels <= maxBuildCapturedPixels,
            "compiled timeline exceeds image pixel limit",
          );
          active.set(digest, asset);
        }
      }
      cancellation.throwIfAborted();
      let loadedBytes = 0;
      for (const [digest, asset] of this.timelineImages) {
        if (active.has(digest)) {
          loadedBytes += asset.bytes;
          continue;
        }
        this.images.get(digest).close?.();
        this.images.delete(digest);
        this.timelineImages.delete(digest);
        this.capturedImageBytes -= 4 * asset.pixel_width * asset.pixel_height;
      }
      const missing = [...active].filter(
        ([digest]) => !this.images.has(digest),
      );
      // Bound both the number of concurrent decodes and their combined input.
      for (
        let index = 0;
        index < missing.length;
        index += maxTimelineImageLoads
      ) {
        const batch = new AbortController();
        const signal = AbortSignal.any([cancellation, batch.signal]);
        let reserved = 0;
        await Promise.all(
          missing
            .slice(index, index + maxTimelineImageLoads)
            .map(async ([digest, asset]) => {
              let admitted = 0;
              try {
                const bytes = await this.loadImage(
                  asset,
                  signal,
                  maxBuildCapturedBytes - loadedBytes,
                  (expected) => {
                    if (
                      expected >
                      maxBuildCapturedBytes - loadedBytes - reserved
                    ) {
                      batch.abort(
                        new Error(
                          "Shared scene: compiled timeline exceeds image byte limit",
                        ),
                      );
                      signal.throwIfAborted();
                    }
                    admitted = expected;
                    reserved += admitted;
                  },
                );
                this.timelineImages.set(digest, { ...asset, bytes });
                loadedBytes += bytes;
              } catch (error) {
                batch.abort(error);
              } finally {
                reserved -= admitted;
              }
            }),
        );
        signal.throwIfAborted();
      }
      cancellation.throwIfAborted();
      return { ...frame, timeMs, timelineTimeMs };
    });
    this.operations = operation.catch(() => {});
    return operation;
  }

  paint(frame = this.lastFrame) {
    if (this.closed || !frame) return;
    if (this.paths) {
      const ctx = this.canvas.getContext("2d");
      requireValue(ctx && !ctx.isContextLost?.(), "Canvas 2D unavailable");
      const { width, height } = this.scenes[0].scene.canvas;
      if (this.canvas.width !== width || this.canvas.height !== height)
        admitCanvasAllocation(this, 4 * width * height);
      resizeSurface(this.canvas, width, height);
      ctx.putImageData(frame.pixels, 0, 0);
      this.canvas.dataset.pathSampleMs = frame.sampleMs;
      this.lastFrame = frame;
      this.canvas.dataset.frameTimeMs = String(frame.timeMs);
      this.frameError = null;
      this.failedTime = null;
    } else super.paint(frame);
    this.canvas.dataset.timelineTimeMs = String(frame.timelineTimeMs);
  }

  close() {
    super.close();
    if (this.paths) this.lastFrame = null;
  }
}
