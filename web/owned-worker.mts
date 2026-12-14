// Each dedicated worker owns one kernel instance and runs one synchronous call at a time.
const MAX_BYTES = 8 * 1024 * 1024;
const MAX_RASTER_COMMAND_BYTES = 1024 * 1024;
const MAX_RASTER_ALPHA_BYTES = 256 * 1024;
const MAX_RASTER_ALPHA_SOURCES = 16;
const RASTER_WORK = 100_000_000;
const PREPARATION_PHASES: Readonly<Record<number, string>> = Object.freeze({
  [-2]: "decode",
  [-3]: "derived_validation",
  [-4]: "author_validation",
  [-5]: "clocks_and_indexes",
  [-6]: "selection",
});
type WorkerState = "new" | "initializing" | "ready" | "closed";
type KernelFunction = (...args: number[]) => number;
type Kernel = WebAssembly.Exports & {
  memory: WebAssembly.Memory;
  bw_owned_alloc: KernelFunction;
  bw_owned_ptr: KernelFunction;
  bw_owned_len: KernelFunction;
  bw_owned_drop_buffer: KernelFunction;
  bw_owned_dispatch: KernelFunction;
  bw_raster_create: KernelFunction;
  bw_raster_close: KernelFunction;
  bw_raster_dispatch: KernelFunction;
  bw_raster_read: KernelFunction;
  bw_raster_ingest_alpha: KernelFunction;
};
type RasterOperation =
  "bw_raster_dispatch" | "bw_raster_read" | "bw_raster_ingest_alpha";
type RasterHandle = "alpha" | "request" | "session" | "frame" | "transport";
type Command = Record<string, unknown>;
type ActiveCall = {
  id: number;
  started: number;
  token: Int32Array<SharedArrayBuffer>;
  pauseBeforeQuery: number | null;
  pauseAtPhase: string | null;
  phaseOccurrence: number;
  preparationCheckpoints: Record<string, number>;
  polls: number;
  checkpoints: number;
  failure: string | null;
  waitStatus: string | null;
};
type Reply = {
  status: string;
  error?: string;
  identity?: Record<string, unknown>;
  buffer?: string;
  bytes?: Uint8Array<ArrayBuffer> | number;
  handle?: string;
  work?: number;
  stats?: Record<string, number>;
  diagnostics?: Record<string, unknown>;
};
type AlphaSource = {
  sha256: string;
  width: number;
  height: number;
  bytes: Uint8Array;
};
type RasterLayer = { type: string; children?: RasterLayer[]; alpha: string };
type RasterRequest = { op: string; layers: RasterLayer[] };
type Initialize = {
  op: "init";
  wasmUrl: string;
  expectedSha256: string;
  diagnostics: boolean;
};
type RequestCall = {
  token: SharedArrayBuffer;
  pauseBeforeQuery: number | null;
  pauseAtPhase: string | null;
  phaseOccurrence: number;
};
type RenderRaster = RequestCall & {
  op: "raster-frame";
  bytes: Uint8Array;
  replyReservationBytes: number;
  alphaSources?: AlphaSource[];
};
type WorkerRequest = { id: number } & (
  | Initialize
  | { op: "read"; handle: string; replyReservationBytes: number }
  | { op: "drop"; handle: string; kind: string }
  | { op: "stats" }
  | (RequestCall & { op: "load"; bytes: Uint8Array })
  | (RequestCall & { op: "select"; plan: string; outputs: string[] })
  | (RequestCall & { op: "evaluate"; selection: string; bytes: Uint8Array })
  | (RequestCall & {
      op: "sample";
      selection: string;
      bytes: Uint8Array;
      replyReservationBytes: number;
    })
  | RenderRaster
);
const worker = self as DedicatedWorkerGlobalScope;

const encoder = new TextEncoder();
const decoder = new TextDecoder("utf-8", { fatal: true });
let core: Kernel | null = null;
let diagnosticMode = false;
let active: ActiveCall | null = null;
let state: WorkerState = "new";
let rasterOwner = 0;

function poll(queryIndex: number) {
  // Never throw or reenter Wasm from this import.
  if (!active) return 0;
  try {
    active.polls++;
    let checkpoint:
      { queryIndex: number } | { phase: string; occurrence: number } | null =
      null;
    if (queryIndex >= 0) {
      active.checkpoints++;
      Atomics.store(active.token, 1, queryIndex + 1);
      if (queryIndex === active.pauseBeforeQuery) checkpoint = { queryIndex };
    } else if (queryIndex !== -1) {
      const phase = PREPARATION_PHASES[queryIndex];
      if (!phase) {
        active.failure = "Unknown preparation checkpoint";
        return 1;
      }
      const occurrence = (active.preparationCheckpoints[phase] || 0) + 1;
      active.preparationCheckpoints[phase] = occurrence;
      if (
        phase === active.pauseAtPhase &&
        occurrence === active.phaseOccurrence
      )
        checkpoint = { phase, occurrence };
    }
    if (diagnosticMode && checkpoint) {
      worker.postMessage({ type: "checkpoint", id: active.id, ...checkpoint });
      active.waitStatus = Atomics.wait(active.token, 2, 0, 5000);
      if (active.waitStatus === "timed-out")
        active.failure = "Diagnostic handshake timed out";
    }
    return active.failure || Atomics.load(active.token, 0) !== 0 ? 1 : 0;
  } catch {
    active.failure = "Cancellation import failed";
    return 1;
  }
}

function requireKernel(): Kernel {
  if (!core) throw Error("Worker is not initialized");
  return core;
}

function view(id: number) {
  const core = requireKernel();
  const length = core.bw_owned_len(id) >>> 0;
  const ptr = core.bw_owned_ptr(id) >>> 0;
  const buffer = core.memory.buffer;
  if (!ptr || length > MAX_BYTES || ptr + length > buffer.byteLength)
    throw Error("Invalid kernel byte range");
  return new Uint8Array(buffer, ptr, length);
}

function allocate(bytes: Uint8Array) {
  const core = requireKernel();
  if (!(bytes instanceof Uint8Array) || bytes.byteLength > MAX_BYTES)
    throw Error("Invalid byte payload");
  const id = core.bw_owned_alloc(bytes.byteLength) >>> 0;
  if (!id) throw Error("Kernel buffer admission refused");
  try {
    const destination = view(id);
    if (destination.length !== bytes.length)
      throw Error("Kernel allocation length mismatch");
    destination.set(bytes);
    return id;
  } catch (error) {
    core.bw_owned_drop_buffer(id);
    throw error;
  }
}

function dispatch(command: Command, payload: Uint8Array | null = null): Reply {
  const core = requireKernel();
  let input = 0,
    control = 0,
    output = 0,
    data = 0;
  try {
    if (payload !== null) {
      input = allocate(payload);
      command = { ...command, bytes: String(input) };
    }
    control = allocate(encoder.encode(JSON.stringify(command)));
    output = core.bw_owned_dispatch(control) >>> 0;
    if (!output) throw Error("Kernel response admission refused");
    const response: Reply = JSON.parse(decoder.decode(view(output)));
    if (response.status === "ok" && response.buffer !== undefined) {
      if (!/^[1-9][0-9]*$/.test(response.buffer))
        throw Error("Invalid returned buffer identity");
      data = Number(response.buffer);
      if (!Number.isSafeInteger(data) || data > 0xffffffff)
        throw Error("Invalid returned buffer identity");
      response.bytes = view(data).slice();
    }
    return response;
  } finally {
    for (const id of [data, output, control, input])
      if (id) core.bw_owned_drop_buffer(id);
  }
}

function sample(
  selection: string,
  bytes: Uint8Array,
  replyBytes: number,
): Reply {
  if (replyBytes !== MAX_BYTES) throw Error("Invalid sample reply reservation");
  const result = dispatch({ op: "evaluate", selection }, bytes);
  if (result.status !== "ok") return result;
  const handle = result.handle;
  if (typeof handle !== "string") throw Error("Missing sample result handle");
  try {
    if (poll(-1)) return { status: "cancelled" };
    const frame = dispatch({ op: "read", handle });
    return poll(-1) ? { status: "cancelled" } : frame;
  } finally {
    if (dispatch({ op: "drop", kind: "result", handle }).status !== "ok")
      throw Error("Sample result retirement failed");
  }
}

function rasterCall(
  bytes: Uint8Array,
  operation: RasterOperation,
  replyBytes = 0,
  sourceSize: number[] = [],
): Reply {
  const core = requireKernel();
  let input = 0,
    output = 0,
    data = 0;
  try {
    input = allocate(bytes);
    output = core[operation](rasterOwner, ...sourceSize, input) >>> 0;
    if (!output) throw Error("Raster response admission refused");
    const result: Reply = JSON.parse(decoder.decode(view(output)));
    if (result.status === "ok" && result.buffer !== undefined) {
      if (
        !/^[1-9][0-9]*$/.test(result.buffer) ||
        Number(result.buffer) > 0xffffffff
      )
        throw Error("Invalid raster reply buffer");
      data = Number(result.buffer);
      const pixels = view(data);
      if (pixels.byteLength !== replyBytes)
        throw Error("Raster reply differs from reserved frame length");
      result.bytes = pixels.slice();
    }
    return result;
  } finally {
    for (const id of [data, output, input])
      if (id) core.bw_owned_drop_buffer(id);
  }
}

function rasterCommand(command: Command) {
  return rasterCall(
    encoder.encode(JSON.stringify({ version: 1, ...command })),
    "bw_raster_dispatch",
  );
}

function bindRasterAlpha(
  bytes: Uint8Array,
  sources: AlphaSource[],
  hold: (kind: RasterHandle, result: Reply) => Reply,
): Reply {
  const request: RasterRequest = JSON.parse(decoder.decode(bytes));
  if (request?.op !== "request")
    throw Error("Invalid raster request operation");
  const refs = new Map<string, RasterLayer[]>();
  let layerCount = 0;
  const visit = (layers: RasterLayer[] | undefined, depth: number) => {
    if (!Array.isArray(layers) || depth > 16)
      throw Error("Invalid raster request layers");
    for (const layer of layers) {
      if (++layerCount > 256) throw Error("Raster request layer limit");
      if (layer.type === "group") visit(layer.children, depth + 1);
      if (layer.type !== "alpha") continue;
      if (!/^alpha8:[0-9a-f]{64}$/.test(layer.alpha))
        throw Error("Invalid logical Alpha8 reference");
      const references = refs.get(layer.alpha) ?? [];
      references.push(layer);
      refs.set(layer.alpha, references);
    }
  };
  visit(request.layers, 0);
  if (refs.size !== sources.length)
    throw Error("Raster request Alpha8 source count mismatch");
  let remaining = MAX_RASTER_ALPHA_BYTES;
  for (const { sha256, width, height, bytes: plane } of sources) {
    const id = `alpha8:${sha256}`;
    const references = refs.get(id);
    if (
      !references ||
      typeof sha256 !== "string" ||
      !Number.isSafeInteger(width) ||
      !Number.isSafeInteger(height) ||
      width < 1 ||
      height < 1 ||
      width * height > remaining ||
      !(plane instanceof Uint8Array) ||
      plane.byteLength !== width * height
    )
      throw Error("Invalid raster Alpha8 source");
    refs.delete(id);
    remaining -= plane.byteLength;
    if (poll(-1)) return { status: "cancelled" };
    const result = hold(
      "alpha",
      rasterCall(plane, "bw_raster_ingest_alpha", 0, [width, height]),
    );
    if (result.status !== "ok") return result;
    const identity = result.identity;
    if (
      identity?.profile !== "raw-alpha8-v1" ||
      identity.width !== width ||
      identity.height !== height ||
      identity.sha256 !== sha256
    )
      return { status: "error", error: "Raster Alpha8 identity mismatch" };
    if (typeof result.handle !== "string") throw Error("Invalid raster handle");
    for (const layer of references) layer.alpha = result.handle;
  }
  if (poll(-1)) return { status: "cancelled" };
  const command = sources.length
    ? encoder.encode(JSON.stringify(request))
    : bytes;
  if (command.byteLength > MAX_RASTER_COMMAND_BYTES)
    throw Error("Bound raster request exceeds command limit");
  return rasterCall(command, "bw_raster_dispatch");
}

function renderRaster(message: RenderRaster): Reply {
  const core = requireKernel();
  const { bytes, replyReservationBytes, alphaSources = [] } = message;
  if (
    !(bytes instanceof Uint8Array) ||
    !bytes.length ||
    bytes.length > MAX_RASTER_COMMAND_BYTES ||
    !Number.isSafeInteger(replyReservationBytes) ||
    replyReservationBytes < 4 ||
    replyReservationBytes > MAX_BYTES ||
    !Array.isArray(alphaSources) ||
    alphaSources.length > MAX_RASTER_ALPHA_SOURCES
  )
    throw Error("Invalid raster frame reservation");
  for (const name of [
    "bw_raster_create",
    "bw_raster_close",
    "bw_raster_dispatch",
    "bw_raster_read",
    ...(alphaSources.length ? ["bw_raster_ingest_alpha"] : []),
  ])
    if (typeof core[name] !== "function")
      throw Error(`Missing raster export ${name}`);
  rasterOwner ||= core.bw_raster_create(MAX_BYTES, RASTER_WORK) >>> 0;
  if (!rasterOwner)
    return { status: "error", error: "Raster owner admission refused" };
  const handles: [RasterHandle, string][] = [];
  const hold = (kind: RasterHandle, result: Reply): Reply => {
    if (result.status !== "ok") return result;
    if (typeof result.handle !== "string") throw Error("Invalid raster handle");
    handles.push([kind, result.handle]);
    return result;
  };
  try {
    const request = hold("request", bindRasterAlpha(bytes, alphaSources, hold));
    if (request.status !== "ok") return request;
    const session = hold(
      "session",
      rasterCommand({ op: "session", request: request.handle }),
    );
    if (session.status !== "ok") return session;
    const frame = hold(
      "frame",
      rasterCommand({
        op: "render",
        session: session.handle,
        replacement: null,
      }),
    );
    if (frame.status !== "ok") return frame;
    const transport = hold(
      "transport",
      rasterCommand({ op: "transport", frame: frame.handle }),
    );
    if (transport.status !== "ok") return transport;
    return rasterCall(
      encoder.encode(transport.handle),
      "bw_raster_read",
      replyReservationBytes,
    );
  } finally {
    // End cancellation polling for this job, then retire handles with the same owner.
    active = null;
    for (const [kind, handle] of handles.reverse()) {
      if (rasterCommand({ op: "release", kind, handle }).status !== "ok")
        throw Error("Raster handle retirement failed");
    }
    const usage = rasterCommand({ op: "snapshot" });
    if (usage.status !== "ok" || usage.bytes !== 0 || usage.work !== 0)
      throw Error("Raster owner retained frame resources");
  }
}

async function initialize(message: Initialize): Promise<Reply> {
  if (core) throw Error("Worker is already initialized");
  if (
    !worker.isSecureContext ||
    !worker.crossOriginIsolated ||
    typeof SharedArrayBuffer !== "function"
  )
    throw Error("Worker lacks isolated shared-memory capability");
  const url = new URL(message.wasmUrl);
  if (url.origin !== worker.location.origin)
    throw Error("Wasm origin differs from worker origin");
  const response = await fetch(url);
  if (!response.ok) throw Error(`Wasm HTTP ${response.status}`);
  const bytes = await response.arrayBuffer();
  const digest = Array.from(
    new Uint8Array(await crypto.subtle.digest("SHA-256", bytes)),
    (x) => x.toString(16).padStart(2, "0"),
  ).join("");
  if (digest !== message.expectedSha256) throw Error("Wasm hash mismatch");
  const module = await WebAssembly.compile(bytes);
  const instance = await WebAssembly.instantiate(module, {
    env: { bw_cancel_poll: poll },
  });
  const exports = instance.exports;
  for (const name of [
    "bw_owned_alloc",
    "bw_owned_ptr",
    "bw_owned_len",
    "bw_owned_drop_buffer",
    "bw_owned_dispatch",
  ]) {
    if (typeof exports[name] !== "function")
      throw Error(`Missing owned export ${name}`);
  }
  if (!(exports.memory instanceof WebAssembly.Memory))
    throw Error("Missing Wasm memory");
  core = exports as Kernel;
  if (core.memory.buffer instanceof SharedArrayBuffer)
    throw Error("The evaluator requires unshared Wasm linear memory");
  diagnosticMode = message.diagnostics === true;
  return {
    status: "ok",
    identity: {
      protocol: "beatwright.owned_json_v1",
      maxReplyBytes: MAX_BYTES,
      wasmSha256: digest,
      sharedWasmMemory: false,
      crossOriginIsolated: worker.crossOriginIsolated,
      imports: WebAssembly.Module.imports(module),
      exports: WebAssembly.Module.exports(module),
    },
  };
}

worker.onmessage = async ({ data: message }: MessageEvent<WorkerRequest>) => {
  let response: Reply;
  try {
    if (!message || !Number.isSafeInteger(message.id) || message.id < 1)
      throw Error("Invalid request identity");
    if (message.op === "init") {
      if (state !== "new") throw Error("Worker initialization already started");
      state = "initializing";
      response = await initialize(message);
      state = "ready";
    } else {
      if (state !== "ready" || !core) throw Error("Worker is not initialized");
      switch (message.op) {
        case "read":
          if (message.replyReservationBytes !== MAX_BYTES)
            throw Error("Invalid read reply reservation");
          response = dispatch({ op: "read", handle: message.handle });
          if (
            response.bytes instanceof Uint8Array &&
            response.bytes.byteLength > message.replyReservationBytes
          )
            throw Error("Read reply exceeds reservation");
          break;
        case "drop":
          response = dispatch({
            op: "drop",
            handle: message.handle,
            kind: message.kind,
          });
          break;
        case "stats":
          response = dispatch({ op: "stats" });
          if (response.status === "ok" && response.stats)
            response.stats.wasm_memory_bytes = core.memory.buffer.byteLength;
          break;
        case "load":
        case "select":
        case "evaluate":
        case "sample":
        case "raster-frame": {
          if (
            !(message.token instanceof SharedArrayBuffer) ||
            message.token.byteLength !== 16
          )
            throw Error("Invalid call cancellation token");
          const query = message.pauseBeforeQuery;
          const phase = message.pauseAtPhase;
          if (
            query !== null &&
            (!diagnosticMode ||
              message.op !== "evaluate" ||
              !Number.isInteger(query) ||
              query < 0 ||
              query > 4095 ||
              phase !== null)
          )
            throw Error("Invalid diagnostic query checkpoint");
          if (
            phase !== null &&
            (!diagnosticMode ||
              !Object.values(PREPARATION_PHASES).includes(phase) ||
              (message.op === "load"
                ? phase === "selection"
                : message.op !== "select" || phase !== "selection") ||
              !Number.isSafeInteger(message.phaseOccurrence) ||
              message.phaseOccurrence < 1 ||
              message.phaseOccurrence > 1000000)
          )
            throw Error("Invalid diagnostic preparation checkpoint");
          active = {
            id: message.id,
            started: performance.now(),
            token: new Int32Array(message.token),
            pauseBeforeQuery: query,
            pauseAtPhase: phase,
            phaseOccurrence: message.phaseOccurrence,
            preparationCheckpoints: {},
            polls: 0,
            checkpoints: 0,
            failure: null,
            waitStatus: null,
          };
          try {
            if (message.op === "raster-frame") {
              const call = active;
              response = renderRaster(message);
              if (call.failure) throw Error(call.failure);
              if (Atomics.load(call.token, 0) !== 0)
                response = { status: "cancelled" };
              break;
            } else if (message.op === "load")
              response = dispatch({ op: "load" }, message.bytes);
            else if (message.op === "select")
              response = dispatch({
                op: "select",
                plan: message.plan,
                outputs: message.outputs,
              });
            else if (message.op === "sample")
              response = sample(
                message.selection,
                message.bytes,
                message.replyReservationBytes,
              );
            else
              response = dispatch(
                { op: "evaluate", selection: message.selection },
                message.bytes,
              );
            response.diagnostics = {
              polls: active.polls,
              workerCallMs: performance.now() - active.started,
              queryCheckpoints: active.checkpoints,
              preparationCheckpoints: active.preparationCheckpoints,
              waitStatus: active.waitStatus,
            };
            if (active.failure) throw Error(active.failure);
          } finally {
            active = null;
          }
          break;
        }
        default:
          throw Error("Unknown worker operation");
      }
    }
    worker.postMessage(
      { ...response, type: "response", id: message.id },
      response.bytes instanceof Uint8Array ? [response.bytes.buffer] : [],
    );
  } catch (error) {
    // After a trap or transport fault, invalidate the instance and fail all main-side leases.
    state = "closed";
    if (rasterOwner) core?.bw_raster_close(rasterOwner);
    worker.postMessage({
      type: "fatal",
      id: message?.id,
      error: error instanceof Error ? error.message : String(error),
    });
    worker.close();
  }
};
