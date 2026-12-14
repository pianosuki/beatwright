// Browser client for the worker that owns the preview evaluator.
const MAX_BYTES = 8 * 1024 * 1024;
const MAX_PENDING = 16;
const MAX_PENDING_BYTES = 16 * 1024 * 1024;
const MAX_RASTER_COMMAND_BYTES = 1024 * 1024;
const MAX_RASTER_ALPHA_BYTES = 256 * 1024;
const MAX_RASTER_ALPHA_SOURCES = 16;
const PREPARATION_PHASES = Object.freeze([
  "decode",
  "derived_validation",
  "author_validation",
  "clocks_and_indexes",
  "selection",
]);
const CREATE = Symbol("create owned evaluator");
const TRANSPORT_PROFILE = "beatwright.owned_transport_credits_v1";
let reserveTransportCredits;
const typedPrototype = Object.getPrototypeOf(Uint8Array.prototype);
const typedLength = Object.getOwnPropertyDescriptor(
  typedPrototype,
  "byteLength",
).get;
const typedBuffer = Object.getOwnPropertyDescriptor(
  typedPrototype,
  "buffer",
).get;
const typedOffset = Object.getOwnPropertyDescriptor(
  typedPrototype,
  "byteOffset",
).get;
const bufferLength = Object.getOwnPropertyDescriptor(
  ArrayBuffer.prototype,
  "byteLength",
).get;

function freezeDiagnostics(value) {
  return value
    ? Object.freeze({
        ...value,
        preparationCheckpoints: Object.freeze({
          ...value.preparationCheckpoints,
        }),
      })
    : null;
}

export class EvaluatorError extends Error {
  constructor(code, message, diagnostics = null, diagnosticTruncated = false) {
    super(message);
    this.name = "EvaluatorError";
    this.code = code;
    this.diagnostics = freezeDiagnostics(diagnostics);
    this.diagnosticTruncated = diagnosticTruncated;
  }
}

// Byte credits count in-flight message bytes only.
export class TransportCreditPool {
  #inboundBytes;
  #outboundBytes;
  #pendingInboundBytes = 0;
  #pendingOutboundBytes = 0;

  static {
    /**
     * @param {TransportCreditPool} pool
     * @param {number} inboundBytes
     * @param {number} outboundBytes
     */
    reserveTransportCredits = (pool, inboundBytes, outboundBytes) =>
      pool.#reserve(inboundBytes, outboundBytes);
  }

  constructor({
    inboundBytes = MAX_PENDING_BYTES,
    outboundBytes = MAX_PENDING_BYTES,
  } = {}) {
    if (
      !Number.isSafeInteger(inboundBytes) ||
      inboundBytes < 1 ||
      !Number.isSafeInteger(outboundBytes) ||
      outboundBytes < 1
    )
      throw new TypeError(
        "Transport byte limits require positive safe integers",
      );
    this.#inboundBytes = inboundBytes;
    this.#outboundBytes = outboundBytes;
  }

  get identity() {
    return Object.freeze({ profile: TRANSPORT_PROFILE, version: 1 });
  }

  snapshot() {
    return Object.freeze({
      profile: TRANSPORT_PROFILE,
      version: 1,
      limits: Object.freeze({
        inboundBytes: this.#inboundBytes,
        outboundBytes: this.#outboundBytes,
      }),
      pendingInboundBytes: this.#pendingInboundBytes,
      pendingOutboundBytes: this.#pendingOutboundBytes,
    });
  }

  #reserve(inboundBytes, outboundBytes) {
    if (
      !Number.isSafeInteger(inboundBytes) ||
      inboundBytes < 0 ||
      !Number.isSafeInteger(outboundBytes) ||
      outboundBytes < 0
    )
      throw new TypeError(
        "Transport reservations require nonnegative safe integers",
      );
    if (
      inboundBytes > this.#inboundBytes - this.#pendingInboundBytes ||
      outboundBytes > this.#outboundBytes - this.#pendingOutboundBytes
    )
      throw new EvaluatorError(
        "resource_limit",
        "Shared transport byte credits are full",
      );
    this.#pendingInboundBytes += inboundBytes;
    this.#pendingOutboundBytes += outboundBytes;
    let released = false;
    return {
      growInbound: (additional) => {
        if (!Number.isSafeInteger(additional) || additional < 0)
          throw new TypeError(
            "Transport growth requires nonnegative safe integer bytes",
          );
        if (
          released ||
          additional > this.#inboundBytes - this.#pendingInboundBytes
        )
          throw new EvaluatorError(
            "resource_limit",
            "Shared transport byte credits are full",
          );
        this.#pendingInboundBytes += additional;
        inboundBytes += additional;
      },
      release: () => {
        if (released) return;
        released = true;
        this.#pendingInboundBytes -= inboundBytes;
        this.#pendingOutboundBytes -= outboundBytes;
      },
    };
  }
}

function byteParts(value) {
  if (value instanceof ArrayBuffer)
    return { buffer: value, offset: 0, length: bufferLength.call(value) };
  if (!(value instanceof Uint8Array))
    throw new TypeError("Input requires Uint8Array or ArrayBuffer bytes");
  const buffer = typedBuffer.call(value);
  try {
    bufferLength.call(buffer);
  } catch {
    throw new TypeError("Input bytes must not use shared backing storage");
  }
  return {
    buffer,
    offset: typedOffset.call(value),
    length: typedLength.call(value),
  };
}
function bytesCopy(value) {
  const { buffer, offset, length } = byteParts(value);
  if (length > MAX_BYTES)
    throw new EvaluatorError("resource_limit", "Input exceeds 8 MiB");
  return new Uint8Array(buffer, offset, length).slice();
}

export class OwnedEvaluator {
  #worker;
  #closed = false;
  #next = 1;
  #pending = new Map();
  #pendingBytes = 0;
  #pendingReplyBytes = 0;
  #transportCredits;
  #handles = new WeakMap();
  #identity;
  #diagnostics;

  constructor(key, worker, diagnostics, transportCredits) {
    if (key !== CREATE) throw new TypeError("Use OwnedEvaluator.open");
    this.#worker = worker;
    this.#diagnostics = diagnostics;
    this.#transportCredits = transportCredits;
    worker.onmessage = (event) => this.#receive(event.data);
    worker.onerror = () => this.#fatal("Worker execution failed");
    worker.onmessageerror = () =>
      this.#fatal("Worker message could not be decoded");
  }

  static async open({
    wasmUrl,
    expectedSha256,
    workerUrl = new URL("./owned-worker.mjs", import.meta.url),
    diagnostics = false,
    transportCredits = new TransportCreditPool(),
  }) {
    if (
      !globalThis.isSecureContext ||
      !globalThis.crossOriginIsolated ||
      typeof SharedArrayBuffer !== "function" ||
      typeof AbortSignal.any !== "function"
    ) {
      throw new EvaluatorError(
        "capability",
        "Owned evaluator requires a secure cross-origin-isolated page and SharedArrayBuffer",
      );
    }
    if (!/^[0-9a-f]{64}$/.test(expectedSha256))
      throw new TypeError("Expected Wasm SHA-256 is required");
    if (!(transportCredits instanceof TransportCreditPool))
      throw new TypeError("transportCredits requires TransportCreditPool");
    const url = new URL(wasmUrl, globalThis.location.href);
    const workerLocation = new URL(workerUrl, globalThis.location.href);
    if (
      url.origin !== globalThis.location.origin ||
      workerLocation.origin !== url.origin
    ) {
      throw new EvaluatorError(
        "capability",
        "Worker and Wasm must use this page's origin",
      );
    }
    const worker = new Worker(workerLocation, {
      type: "module",
      name: "Beatwright owned evaluator",
    });
    const client = new OwnedEvaluator(
      CREATE,
      worker,
      diagnostics === true,
      transportCredits,
    );
    try {
      const response = await client.#request("init", {
        wasmUrl: url.href,
        expectedSha256,
        diagnostics: diagnostics === true,
      });
      if (response.identity?.maxReplyBytes !== MAX_BYTES)
        throw new EvaluatorError(
          "transport",
          "Worker reply byte limit differs from client reservation",
        );
      client.#identity = Object.freeze({
        ...response.identity,
        transportCreditsProfile: TRANSPORT_PROFILE,
        imports: Object.freeze(
          response.identity.imports.map((item) => Object.freeze(item)),
        ),
        exports: Object.freeze(
          response.identity.exports.map((item) => Object.freeze(item)),
        ),
      });
      return client;
    } catch (error) {
      client.close();
      throw error;
    }
  }

  get identity() {
    return this.#identity;
  }
  get pendingCount() {
    return this.#pending.size;
  }
  get pendingBytes() {
    return this.#pendingBytes;
  }
  get pendingReplyBytes() {
    return this.#pendingReplyBytes;
  }
  get transportCredits() {
    return this.#transportCredits;
  }

  #admit(size = 0) {
    if (this.#closed) throw new EvaluatorError("closed", "Evaluator is closed");
    if (
      this.#pending.size >= MAX_PENDING ||
      this.#pendingBytes + size > MAX_PENDING_BYTES
    ) {
      throw new EvaluatorError(
        "resource_limit",
        "Worker request queue is full",
      );
    }
    if (this.#next >= Number.MAX_SAFE_INTEGER) {
      this.#fatal("Worker request identity exhausted");
      throw new EvaluatorError("closed", "Worker request identity exhausted");
    }
  }

  #lookup(handle, kind = null) {
    this.#admit();
    const record =
      handle && typeof handle === "object" ? this.#handles.get(handle) : null;
    if (!record || !record.alive || (kind !== null && record.kind !== kind)) {
      throw new EvaluatorError(
        "invalid_handle",
        "Handle is stale, foreign, forged or the wrong kind",
      );
    }
    return record;
  }

  #owned(response, kind) {
    if (this.#closed) throw new EvaluatorError("closed", "Evaluator is closed");
    if (response.kind !== kind || typeof response.handle !== "string") {
      this.#fatal("Invalid owned handle response");
      throw new EvaluatorError("transport", "Invalid owned handle response");
    }
    const handle = Object.freeze({ kind });
    this.#handles.set(handle, {
      id: response.handle,
      kind,
      alive: true,
      diagnostics: freezeDiagnostics(response.diagnostics),
    });
    return handle;
  }

  async load(bytes, options = {}) {
    this.#admit();
    const cancellation = this.#cancellation("load", options);
    const size = byteParts(bytes).length;
    if (size > MAX_BYTES)
      throw new EvaluatorError("resource_limit", "Input exceeds 8 MiB");
    return this.#owned(
      await this.#cancellable(
        "load",
        () => ({ bytes: bytesCopy(bytes) }),
        size,
        cancellation,
      ),
      "plan",
    );
  }

  async select(plan, outputs, options = {}) {
    const record = this.#lookup(plan, "plan");
    const cancellation = this.#cancellation("select", options);
    if (!Array.isArray(outputs)) {
      throw new TypeError(
        "Outputs require an array of at most 10000 signal IDs",
      );
    }
    const count = outputs.length;
    if (!Number.isSafeInteger(count) || count < 0 || count > 10000)
      throw new TypeError("Output count exceeds 10000");
    return this.#owned(
      await this.#cancellable(
        "select",
        (reserveMore) => {
          const snapshot = [];
          const encoder = new TextEncoder();
          let size = 128;
          for (let index = 0; index < count; index++) {
            const id = outputs[index];
            if (typeof id !== "string")
              throw new TypeError("Output IDs require strings");
            // A string's UTF-8 encoding is bounded by its UTF-16 length here.
            if (id.length > 4096)
              throw new EvaluatorError(
                "resource_limit",
                "Output ID is too long",
              );
            const additional =
              encoder.encode(JSON.stringify(id)).byteLength + 1;
            size += additional;
            if (size > MAX_BYTES)
              throw new EvaluatorError(
                "resource_limit",
                "Output selection exceeds control-byte limit",
              );
            reserveMore(additional);
            snapshot[index] = id;
          }
          return { plan: record.id, outputs: snapshot };
        },
        128,
        cancellation,
      ),
      "selection",
    );
  }

  async evaluate(selection, bytes, options = {}) {
    const record = this.#lookup(selection, "selection");
    const cancellation = this.#cancellation("evaluate", options);
    const size = byteParts(bytes).length;
    if (size > MAX_BYTES)
      throw new EvaluatorError("resource_limit", "Input exceeds 8 MiB");
    return this.#owned(
      await this.#cancellable(
        "evaluate",
        () => ({ selection: record.id, bytes: bytesCopy(bytes) }),
        size,
        cancellation,
      ),
      "result",
    );
  }

  async sample(selection, bytes, options = {}) {
    const record = this.#lookup(selection, "selection");
    const prepared = this.#cancellation("sample", options);
    const size = byteParts(bytes).length;
    if (size > MAX_BYTES)
      throw new EvaluatorError("resource_limit", "Input exceeds 8 MiB");
    const response = await this.#request(
      "sample",
      () => ({
        selection: record.id,
        bytes: bytesCopy(bytes),
        replyReservationBytes: MAX_BYTES,
        ...prepared.fields,
      }),
      size,
      prepared.cancellation,
      MAX_BYTES,
    );
    if (!(response.bytes instanceof Uint8Array)) {
      this.#fatal("Invalid sample bytes");
      throw new EvaluatorError("transport", "Invalid sample bytes");
    }
    return response.bytes;
  }

  async rasterFrame(bytes, replyBytes, options = {}) {
    const size = byteParts(bytes).length;
    const { alphaSources = [] } = options;
    if (
      size < 1 ||
      size > MAX_RASTER_COMMAND_BYTES ||
      !Number.isSafeInteger(replyBytes) ||
      replyBytes < 4 ||
      replyBytes > MAX_BYTES ||
      !Array.isArray(alphaSources) ||
      alphaSources.length > MAX_RASTER_ALPHA_SOURCES
    )
      throw new EvaluatorError(
        "resource_limit",
        "Raster transport exceeds its byte limit",
      );
    const prepared = this.#cancellation("raster-frame", options);
    let alphaBytes = 0;
    const sources = [];
    for (const source of alphaSources) {
      const { sha256, width, height, bytes: plane } = source;
      const length = byteParts(plane).length;
      alphaBytes += length;
      if (
        typeof sha256 !== "string" ||
        !/^[0-9a-f]{64}$/.test(sha256) ||
        !Number.isSafeInteger(width) ||
        !Number.isSafeInteger(height) ||
        width < 1 ||
        height < 1 ||
        length !== width * height ||
        alphaBytes > MAX_RASTER_ALPHA_BYTES
      )
        throw new EvaluatorError("resource_limit", "Invalid Alpha8 transport");
      sources.push({ sha256, width, height, bytes: plane });
    }
    const response = await this.#request(
      "raster-frame",
      () => ({
        bytes: bytesCopy(bytes),
        alphaSources: sources.map((source) => ({
          ...source,
          bytes: bytesCopy(source.bytes),
        })),
        replyReservationBytes: replyBytes,
        ...prepared.fields,
      }),
      size + alphaBytes,
      prepared.cancellation,
      replyBytes,
    );
    if (
      !(response.bytes instanceof Uint8Array) ||
      response.bytes.length !== replyBytes
    ) {
      this.#fatal("Invalid raster frame bytes");
      throw new EvaluatorError("transport", "Invalid raster frame bytes");
    }
    return { bytes: response.bytes, geometry: response.geometry };
  }

  #cancellation(op, { signal = null, probe = null } = {}) {
    if (signal && !(signal instanceof AbortSignal))
      throw new TypeError("signal requires AbortSignal");
    // A private dependent signal cannot have its listener suppressed by the caller.
    const dependent = signal ? AbortSignal.any([signal]) : null;
    if (dependent?.aborted)
      throw new EvaluatorError(
        "cancelled",
        "Operation cancelled before admission",
      );
    const query = probe?.pauseBeforeQuery;
    const phase = probe?.pauseAtPhase;
    const occurrence = probe?.occurrence ?? 1;
    const onCheckpoint = probe?.onCheckpoint;
    const validQuery =
      op === "evaluate" &&
      Number.isInteger(query) &&
      query >= 0 &&
      query <= 4095 &&
      phase === undefined;
    const validPhase =
      query === undefined &&
      PREPARATION_PHASES.includes(phase) &&
      (op === "load"
        ? phase !== "selection"
        : op === "select" && phase === "selection") &&
      Number.isSafeInteger(occurrence) &&
      occurrence >= 1 &&
      occurrence <= 1000000;
    if (
      probe &&
      (!this.#diagnostics ||
        !(validQuery || validPhase) ||
        typeof onCheckpoint !== "function")
    )
      throw new TypeError(
        "Probe requires diagnostic mode, an operation checkpoint and synchronous callback",
      );
    const token = new Int32Array(new SharedArrayBuffer(16));
    return {
      fields: {
        token: token.buffer,
        pauseBeforeQuery: query ?? null,
        pauseAtPhase: phase ?? null,
        phaseOccurrence: occurrence,
      },
      cancellation: { signal: dependent, token, onCheckpoint },
    };
  }

  #cancellable(op, payloadFactory, inboundBytes, prepared) {
    return this.#request(
      op,
      (reserveMore) => ({ ...payloadFactory(reserveMore), ...prepared.fields }),
      inboundBytes,
      prepared.cancellation,
    );
  }

  async read(result) {
    const record = this.#lookup(result, "result");
    const response = await this.#request(
      "read",
      { handle: record.id, replyReservationBytes: MAX_BYTES },
      0,
      {},
      MAX_BYTES,
    );
    if (!(response.bytes instanceof Uint8Array)) {
      this.#fatal("Invalid result bytes");
      throw new EvaluatorError("transport", "Invalid result bytes");
    }
    return response.bytes;
  }

  diagnostics(handle) {
    return this.#lookup(handle).diagnostics;
  }

  async drop(handle) {
    const record = this.#lookup(handle);
    this.#admit();
    const promise = this.#request(
      "drop",
      { handle: record.id, kind: record.kind },
      0,
      {
        onSent: () => {
          record.alive = false;
        },
      },
    );
    // Revocation begins at enqueue. Previously enqueued work retains its order.
    await promise;
  }

  async stats() {
    return (await this.#request("stats", {})).stats;
  }

  #request(op, payloadSource, size = 0, cancellation = {}, replyBytes = 0) {
    this.#admit(size);
    const release = reserveTransportCredits(
      this.#transportCredits,
      size,
      replyBytes,
    );
    const id = this.#next++;
    const { signal, token, onCheckpoint, onSent } = cancellation;
    return new Promise((resolve, reject) => {
      const abort = () => Atomics.store(token, 0, 1);
      const cleanup = () => signal?.removeEventListener("abort", abort);
      const entry = {
        resolve,
        reject,
        cleanup,
        release: () => release.release(),
        size,
        replyBytes,
        op,
        token,
        onCheckpoint,
      };
      this.#pending.set(id, entry);
      this.#pendingBytes += size;
      this.#pendingReplyBytes += replyBytes;
      try {
        const reserveMore = (additional) => {
          if (this.#closed)
            throw new EvaluatorError("closed", "Evaluator is closed");
          if (this.#pendingBytes + additional > MAX_PENDING_BYTES)
            throw new EvaluatorError(
              "resource_limit",
              "Worker request queue is full",
            );
          release.growInbound(additional);
          entry.size += additional;
          this.#pendingBytes += additional;
        };
        const payload =
          typeof payloadSource === "function"
            ? payloadSource(reserveMore)
            : payloadSource;
        if (this.#closed)
          throw new EvaluatorError("closed", "Evaluator is closed");
        if (signal) {
          signal.addEventListener("abort", abort, { once: true });
          if (signal.aborted) abort();
        }
        this.#worker.postMessage({ id, op, ...payload }, [
          ...(payload.bytes ? [payload.bytes.buffer] : []),
          ...(payload.alphaSources?.map(({ bytes }) => bytes.buffer) ?? []),
        ]);
        onSent?.();
      } catch (error) {
        this.#finish(id, entry);
        reject(
          error instanceof EvaluatorError || error instanceof TypeError
            ? error
            : new EvaluatorError(
                "transport",
                `Worker post failed: ${error.message}`,
              ),
        );
      }
    });
  }

  #finish(id, entry) {
    if (!this.#pending.delete(id)) return;
    this.#pendingBytes -= entry.size;
    this.#pendingReplyBytes -= entry.replyBytes;
    entry.release();
    entry.cleanup();
  }

  #receive(message) {
    if (message?.type === "fatal") {
      this.#fatal(message.error || "Worker transport failed");
      return;
    }
    const entry = this.#pending.get(message?.id);
    if (!entry) {
      this.#fatal("Unknown worker response");
      return;
    }
    if (message.type === "checkpoint") {
      if (!this.#diagnostics || !entry.token || !entry.onCheckpoint) {
        this.#fatal("Unexpected diagnostic checkpoint");
        return;
      }
      try {
        const returned = entry.onCheckpoint(
          message.phase === undefined
            ? message.queryIndex
            : Object.freeze({
                phase: message.phase,
                occurrence: message.occurrence,
              }),
        );
        if (returned && typeof returned.then === "function") {
          Promise.resolve(returned).catch(() => {});
          throw new TypeError(
            "Diagnostic checkpoint callback must be synchronous",
          );
        }
      } catch (error) {
        entry.probeError = error;
        Atomics.store(entry.token, 0, 1);
      } finally {
        Atomics.store(entry.token, 2, 1);
        Atomics.notify(entry.token, 2);
      }
      return;
    }
    if (message.type !== "response") {
      this.#fatal("Malformed worker response");
      return;
    }
    if (message.bytes !== undefined) {
      const buffer =
        message.bytes instanceof Uint8Array
          ? typedBuffer.call(message.bytes)
          : null;
      if (
        !(
          entry.op === "read" ||
          entry.op === "sample" ||
          entry.op === "raster-frame"
        ) ||
        buffer === null ||
        !(buffer instanceof ArrayBuffer) ||
        typedOffset.call(message.bytes) !== 0 ||
        typedLength.call(message.bytes) !== bufferLength.call(buffer) ||
        typedLength.call(message.bytes) > entry.replyBytes
      ) {
        this.#fatal(
          "Worker response exceeds reserved reply bytes or has invalid bytes",
        );
        return;
      }
    }
    this.#finish(message.id, entry);
    if (entry.probeError) {
      entry.reject(entry.probeError);
      return;
    }
    if (message.status === "ok") entry.resolve(message);
    else
      entry.reject(
        new EvaluatorError(
          message.status === "cancelled" ? "cancelled" : "kernel",
          message.error || "Operation cancelled",
          message.diagnostics,
          message.diagnostic_truncated === true,
        ),
      );
  }

  #fatal(message) {
    if (this.#closed) return;
    this.#closed = true;
    this.#worker.terminate();
    for (const entry of this.#pending.values()) {
      entry.cleanup();
      entry.release();
      entry.reject(new EvaluatorError("closed", message));
    }
    this.#pending.clear();
    this.#pendingBytes = 0;
    this.#pendingReplyBytes = 0;
  }

  close() {
    this.#fatal("Evaluator closed; all worker handles are invalid");
  }
}
