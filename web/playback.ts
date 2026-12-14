import type { PlaybackOptions, PreviewProvider } from "./contracts.js";

type PlaybackRow = [
  number,
  number,
  number,
  number,
  number,
  number,
  number,
  number,
  number,
  number,
  number,
  number,
  number,
  number,
];

interface PlaybackPage {
  start: number;
  fps: number;
  frames: PlaybackRow[][];
  assets: number[];
}

interface PlaybackManifest {
  schema: string;
  timeline_sha256: string;
  canvas: [number, number];
  duration_ms: number;
  fps: number;
  page_seconds: number;
  assets: { digest: string; width: number; height: number }[];
  pages: {
    file: string;
    sha256: string;
    bytes: number;
    start_ms: number;
    end_ms: number;
    frames: number;
  }[];
}

const PAGE_MAGIC = "BWPB";
const PAGE_VERSION = 1;
const PAGE_HEADER = 20;
const DRAWABLE_BYTES = 42;
const INSTANCE_FLOATS = 11;
const FLOAT_BYTES = Float32Array.BYTES_PER_ELEMENT;

function pageIndex(manifest: PlaybackManifest, time: number): number {
  const size = manifest.page_seconds * 1000;
  return Math.min(
    manifest.pages.length - 1,
    Math.max(0, Math.floor(time / size)),
  );
}

export function parsePage(buffer: ArrayBuffer): PlaybackPage {
  const view = new DataView(buffer);
  const magic = String.fromCharCode(
    view.getUint8(0),
    view.getUint8(1),
    view.getUint8(2),
    view.getUint8(3),
  );
  if (magic !== PAGE_MAGIC || view.getUint16(4, true) !== PAGE_VERSION)
    throw new Error("Invalid playback page");
  const start = view.getUint32(6, true);
  const fps = view.getUint16(10, true);
  const frameCount = view.getUint16(12, true);
  const assetCount = view.getUint16(18, true);
  let offset = PAGE_HEADER;
  const assets: number[] = [];
  for (let index = 0; index < assetCount; index++) {
    assets.push(view.getUint16(offset, true));
    offset += 2;
  }
  const frames: PlaybackRow[][] = [];
  for (let frame = 0; frame < frameCount; frame++) {
    const count = view.getUint16(offset, true);
    offset += 2;
    const rows: PlaybackRow[] = [];
    for (let row = 0; row < count; row++) {
      rows.push([
        view.getUint16(offset, true),
        view.getFloat32(offset + 2, true),
        view.getFloat32(offset + 6, true),
        view.getFloat32(offset + 10, true),
        view.getFloat32(offset + 14, true),
        view.getFloat32(offset + 18, true),
        view.getFloat32(offset + 22, true),
        view.getFloat32(offset + 26, true),
        view.getFloat32(offset + 30, true),
        view.getFloat32(offset + 34, true),
        view.getUint8(offset + 38) / 255,
        view.getUint8(offset + 39) / 255,
        view.getUint8(offset + 40) / 255,
        view.getUint8(offset + 41) / 255,
      ]);
      offset += DRAWABLE_BYTES;
    }
    frames.push(rows);
  }
  return { start, fps, frames, assets };
}

export class PlaybackProvider implements PreviewProvider {
  canvas: HTMLCanvasElement;
  frameError: Error | null = null;
  lastFrame: { timeMs: number } | null = null;
  private gl: WebGL2RenderingContext;
  private instanceBuffer: WebGLBuffer;
  private instances = new Float32Array(0);
  private manifest: PlaybackManifest;
  private controller = new AbortController();
  private pages = new Map<number, PlaybackPage>();
  private loadingPages = new Map<number, Promise<PlaybackPage>>();
  private ensuring = new Map<number, Promise<void>>();
  private textures = new Map<string, WebGLTexture>();
  private loadingTextures = new Map<string, Promise<WebGLTexture>>();
  private readonly ready = new Set<number>();
  private activePage: { index: number; page: PlaybackPage } | null = null;
  private time = 0;
  private closed = false;

  private constructor(
    manifest: PlaybackManifest,
    canvas: HTMLCanvasElement,
    signal: AbortSignal,
  ) {
    this.manifest = manifest;
    this.canvas = canvas;
    this.canvas.width = manifest.canvas[0];
    this.canvas.height = manifest.canvas[1];
    this.canvas.style.display = "block";
    this.canvas.hidden = false;
    this.canvas.addEventListener("contextlost", (event) => {
      event.preventDefault();
      this.frameError = new Error("Playback canvas context lost");
    });
    signal.addEventListener("abort", () => this.close(), { once: true });
    const gl = this.canvas.getContext("webgl2", {
      alpha: false,
      antialias: false,
      powerPreference: "high-performance",
    });
    if (!gl) throw new Error("WebGL2 is unavailable for playback");
    this.gl = gl;
    const program = this.createProgram();
    const buffer = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
    gl.bufferData(
      gl.ARRAY_BUFFER,
      new Float32Array([-0.5, -0.5, 0.5, -0.5, -0.5, 0.5, 0.5, 0.5]),
      gl.STATIC_DRAW,
    );
    const position = gl.getAttribLocation(program, "a_pos");
    gl.enableVertexAttribArray(position);
    gl.vertexAttribPointer(position, 2, gl.FLOAT, false, 0, 0);

    const instances = gl.createBuffer();
    if (!instances) throw new Error("WebGL instance buffer unavailable");
    this.instanceBuffer = instances;
    gl.bindBuffer(gl.ARRAY_BUFFER, instances);
    const layout = [
      { name: "a_basis", size: 4, offset: 0 },
      { name: "a_translate", size: 2, offset: 4 },
      { name: "a_opacity", size: 1, offset: 6 },
      { name: "a_color", size: 4, offset: 7 },
    ];
    for (const { name, size, offset } of layout) {
      const location = gl.getAttribLocation(program, name);
      gl.enableVertexAttribArray(location);
      gl.vertexAttribPointer(
        location,
        size,
        gl.FLOAT,
        false,
        INSTANCE_FLOATS * FLOAT_BYTES,
        offset * FLOAT_BYTES,
      );
      gl.vertexAttribDivisor(location, 1);
    }
    gl.useProgram(program);
    gl.uniform1i(gl.getUniformLocation(program, "u_tex"), 0);
    gl.enable(gl.BLEND);
    gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA);
    gl.clearColor(0, 0, 0, 1);
    gl.viewport(0, 0, this.canvas.width, this.canvas.height);
  }

  static async prepare(options: PlaybackOptions): Promise<PlaybackProvider> {
    if (options.kind !== "playback") throw new Error("No playback track");
    const response = await fetch(options.playback.manifest, {
      cache: "no-store",
      signal: options.signal,
    });
    if (!response.ok)
      throw new Error(`playback manifest: HTTP ${response.status}`);
    const manifest = (await response.json()) as PlaybackManifest;
    if (manifest.schema !== "beatwright.playback.v1")
      throw new Error("Unsupported playback track");
    const provider = new PlaybackProvider(
      manifest,
      options.canvas,
      options.signal,
    );
    try {
      await provider.ensure(options.time);
    } catch (error) {
      provider.close();
      throw error;
    }
    return provider;
  }

  private createProgram(): WebGLProgram {
    const gl = this.gl;
    const vertex = gl.createShader(gl.VERTEX_SHADER);
    if (!vertex) throw new Error("WebGL vertex shader unavailable");
    gl.shaderSource(
      vertex,
      `#version 300 es
       in vec2 a_pos;
       in vec4 a_basis;
       in vec2 a_translate;
       in float a_opacity;
       in vec4 a_color;
       out vec2 v_uv;
       flat out mediump float v_opacity;
       flat out mediump vec4 v_color;
       void main() {
         mat3 map = mat3(vec3(a_basis.xy, 0.0), vec3(a_basis.zw, 0.0),
                         vec3(a_translate, 1.0));
         v_uv = a_pos + 0.5;
         v_opacity = a_opacity;
         v_color = a_color;
         gl_Position = vec4((map * vec3(a_pos, 1.0)).xy, 0.0, 1.0);
       }`,
    );
    gl.compileShader(vertex);
    if (!gl.getShaderParameter(vertex, gl.COMPILE_STATUS))
      throw new Error(gl.getShaderInfoLog(vertex) ?? "Vertex shader failed");
    const fragment = gl.createShader(gl.FRAGMENT_SHADER);
    if (!fragment) throw new Error("WebGL fragment shader unavailable");
    gl.shaderSource(
      fragment,
      `#version 300 es
       precision mediump float;
       uniform sampler2D u_tex;
       in vec2 v_uv;
       flat in float v_opacity;
       flat in vec4 v_color;
       out vec4 color;
       void main() {
         vec4 t = texture(u_tex, v_uv);
         color = vec4(t.rgb * v_color.rgb, t.a * v_color.a * v_opacity);
       }`,
    );
    gl.compileShader(fragment);
    if (!gl.getShaderParameter(fragment, gl.COMPILE_STATUS))
      throw new Error(
        gl.getShaderInfoLog(fragment) ?? "Fragment shader failed",
      );
    const program = gl.createProgram();
    if (!program) throw new Error("WebGL program unavailable");
    gl.attachShader(program, vertex);
    gl.attachShader(program, fragment);
    gl.linkProgram(program);
    if (!gl.getProgramParameter(program, gl.LINK_STATUS))
      throw new Error(gl.getProgramInfoLog(program) ?? "Program link failed");
    return program;
  }

  private async loadPage(index: number): Promise<PlaybackPage> {
    const loaded = this.pages.get(index);
    if (loaded && this.ready.has(index)) return loaded;
    const pending = this.loadingPages.get(index);
    if (pending) return pending;
    const descriptor = this.manifest.pages[index];
    if (!descriptor) throw new Error("Playback page is outside the track");
    const task = (async () => {
      let page = loaded;
      if (!page) {
        const response = await fetch(`/api/playback/${descriptor.file}`, {
          cache: "no-store",
          signal: this.controller.signal,
        });
        if (!response.ok)
          throw new Error(`playback page: HTTP ${response.status}`);
        page = parsePage(await response.arrayBuffer());
        if (this.closed) throw new Error("Playback closed");
        this.pages.set(index, page);
      }
      await this.assets(page);
      if (this.closed) throw new Error("Playback closed");
      this.ready.add(index);
      return page;
    })();
    this.loadingPages.set(index, task);
    try {
      return await task;
    } finally {
      this.loadingPages.delete(index);
      this.keepWindow();
    }
  }

  private async images(digests: string[]): Promise<Blob[]> {
    const options = {
      cache: "no-store",
      signal: this.controller.signal,
    } as const;
    if (digests.length === 1) {
      const response = await fetch(`/api/assets/${digests[0]}`, options);
      if (!response.ok)
        throw new Error(`playback asset: HTTP ${response.status}`);
      return [await response.blob()];
    }
    const response = await fetch(
      `/api/playback/images/${digests.join(",")}`,
      options,
    );
    if (response.status === 413) {
      const half = Math.floor(digests.length / 2);
      return [
        ...(await this.images(digests.slice(0, half))),
        ...(await this.images(digests.slice(half))),
      ];
    }
    if (!response.ok)
      throw new Error(`playback images: HTTP ${response.status}`);
    const sizes = (response.headers.get("X-Image-Sizes") ?? "")
      .split(",")
      .map(Number);
    const body = await response.blob();
    if (
      sizes.length !== digests.length ||
      sizes.some((n) => !Number.isSafeInteger(n) || n <= 0) ||
      sizes.reduce((n, m) => n + m, 0) !== body.size
    )
      throw new Error("Invalid playback image sizes");
    let offset = 0;
    return sizes.map((size) => {
      const start = offset;
      offset += size;
      return body.slice(start, offset, "image/png");
    });
  }

  private async texture(
    digest: string,
    image: Promise<Blob>,
  ): Promise<WebGLTexture> {
    const task = (async () => {
      const bitmap = await createImageBitmap(await image, {
        colorSpaceConversion: "none",
        premultiplyAlpha: "none",
      });
      const texture = this.closed ? null : this.gl.createTexture();
      try {
        if (!texture)
          throw new Error(
            this.closed ? "Playback closed" : "WebGL texture unavailable",
          );
        this.gl.bindTexture(this.gl.TEXTURE_2D, texture);
        this.gl.texImage2D(
          this.gl.TEXTURE_2D,
          0,
          this.gl.RGBA,
          this.gl.RGBA,
          this.gl.UNSIGNED_BYTE,
          bitmap,
        );
      } catch (error) {
        if (texture) this.gl.deleteTexture(texture);
        throw error;
      } finally {
        bitmap.close();
      }
      this.gl.texParameteri(
        this.gl.TEXTURE_2D,
        this.gl.TEXTURE_MIN_FILTER,
        this.gl.LINEAR,
      );
      this.gl.texParameteri(
        this.gl.TEXTURE_2D,
        this.gl.TEXTURE_MAG_FILTER,
        this.gl.LINEAR,
      );
      this.gl.texParameteri(
        this.gl.TEXTURE_2D,
        this.gl.TEXTURE_WRAP_S,
        this.gl.CLAMP_TO_EDGE,
      );
      this.gl.texParameteri(
        this.gl.TEXTURE_2D,
        this.gl.TEXTURE_WRAP_T,
        this.gl.CLAMP_TO_EDGE,
      );
      if (this.closed) {
        this.gl.deleteTexture(texture);
        throw new Error("Playback closed");
      }
      this.textures.set(digest, texture);
      return texture;
    })();
    this.loadingTextures.set(digest, task);
    try {
      return await task;
    } finally {
      this.loadingTextures.delete(digest);
    }
  }

  private async assets(page: PlaybackPage): Promise<void> {
    const needed = new Set<string>();
    for (const global of page.assets) {
      const asset = this.manifest.assets[global];
      if (!asset) throw new Error("Playback asset is outside the track");
      needed.add(asset.digest);
    }
    const digests = [...needed];
    // Reuse pending uploads across pages and limit each batch to five requests.
    for (let start = 0; start < digests.length; start += 80) {
      if (this.closed) throw new Error("Playback closed");
      const pending: Promise<WebGLTexture>[] = [];
      const missing: string[] = [];
      for (const digest of digests.slice(start, start + 80)) {
        if (this.textures.has(digest)) continue;
        const loading = this.loadingTextures.get(digest);
        if (loading) pending.push(loading);
        else missing.push(digest);
      }
      for (let i = 0; i < missing.length; i += 16) {
        const group = missing.slice(i, i + 16);
        const images = this.images(group);
        group.forEach((digest, index) =>
          pending.push(
            this.texture(
              digest,
              images.then((items) => items[index]),
            ),
          ),
        );
      }
      await Promise.all(pending);
    }
  }

  private async ensure(time: number): Promise<void> {
    this.time = time;
    const index = pageIndex(this.manifest, time);
    const page = await this.loadPage(index);
    // After loading the page, draw the latest seek time only if it belongs here.
    if (!this.closed && pageIndex(this.manifest, this.time) === index)
      this.showPage(index, page, this.time);
  }

  private showPage(index: number, page: PlaybackPage, time: number): void {
    this.drawPage(page, time);
    if (this.activePage?.index === index) return;
    this.activePage = { index, page };
    this.keepWindow();
    if (this.manifest.pages[index + 1])
      void this.loadPage(index + 1).catch(() => {});
  }

  private keepWindow(): void {
    if (this.closed || !this.activePage) return;
    const current = this.activePage.index;
    const requested = pageIndex(this.manifest, this.time);
    const digests = new Set<string>();
    for (const [index, page] of this.pages) {
      // A seek or prefetch may still be preparing this page's textures.
      if (
        Math.abs(index - current) > 1 &&
        index !== requested &&
        !this.loadingPages.has(index)
      ) {
        this.pages.delete(index);
        this.ready.delete(index);
        continue;
      }
      for (const global of page.assets) {
        const asset = this.manifest.assets[global];
        if (asset) digests.add(asset.digest);
      }
    }
    for (const [digest, texture] of this.textures) {
      if (digests.has(digest)) continue;
      this.gl.deleteTexture(texture);
      this.textures.delete(digest);
    }
  }

  private drawPage(page: PlaybackPage, time: number): void {
    if (this.closed) return;
    const frame = Math.min(
      page.frames.length - 1,
      Math.max(0, Math.round(((time - page.start) * page.fps) / 1000)),
    );
    const rows = page.frames[frame] ?? [];
    const gl = this.gl;
    gl.clear(gl.COLOR_BUFFER_BIT);
    const scaleX = 2 / this.canvas.width;
    const scaleY = 2 / this.canvas.height;
    gl.bindBuffer(gl.ARRAY_BUFFER, this.instanceBuffer);
    const needed = rows.length * INSTANCE_FLOATS;
    if (needed > this.instances.length) {
      this.instances = new Float32Array(
        Math.max(needed, this.instances.length * 2),
      );
      gl.bufferData(
        gl.ARRAY_BUFFER,
        this.instances.byteLength,
        gl.DYNAMIC_DRAW,
      );
    }
    let batchTexture: WebGLTexture | null = null;
    let count = 0;
    for (const row of rows) {
      const global = page.assets[row[0]];
      const asset = this.manifest.assets[global];
      const texture = asset ? this.textures.get(asset.digest) : undefined;
      if (!texture) continue;
      // Keep painter's order when a texture recurs later in the frame.
      if (batchTexture && texture !== batchTexture) {
        this.drawBatch(batchTexture, count);
        count = 0;
      }
      batchTexture = texture;
      const offset = count * INSTANCE_FLOATS;
      this.instances[offset] = scaleX * row[1] * row[7];
      this.instances[offset + 1] = -scaleY * row[2] * row[7];
      this.instances[offset + 2] = scaleX * row[3] * row[8];
      this.instances[offset + 3] = -scaleY * row[4] * row[8];
      this.instances[offset + 4] = scaleX * row[5] - 1;
      this.instances[offset + 5] = 1 - scaleY * row[6];
      this.instances[offset + 6] = row[9];
      this.instances[offset + 7] = row[10];
      this.instances[offset + 8] = row[11];
      this.instances[offset + 9] = row[12];
      this.instances[offset + 10] = row[13];
      count++;
    }
    if (batchTexture) this.drawBatch(batchTexture, count);
    this.time = time;
    this.lastFrame = { timeMs: time };
    if (this.canvas.dataset) {
      this.canvas.dataset.frameTimeMs = String(time);
      // Adjacent refreshes can display the same sample on a fast monitor.
      this.canvas.dataset.playbackSampleMs = String(
        page.start + (frame * 1000) / page.fps,
      );
    }
  }

  private drawBatch(texture: WebGLTexture, count: number): void {
    const gl = this.gl;
    gl.bindTexture(gl.TEXTURE_2D, texture);
    gl.bufferSubData(
      gl.ARRAY_BUFFER,
      0,
      this.instances,
      0,
      count * INSTANCE_FLOATS,
    );
    gl.drawArraysInstanced(gl.TRIANGLE_STRIP, 0, 4, count);
  }

  render(
    time: number,
    options: {
      seek: boolean;
      onError: () => void;
      onRecovery: () => void;
    },
  ): void {
    if (this.closed) return;
    this.time = time;
    const index = pageIndex(this.manifest, time);
    const page = this.pages.get(index);
    if (page && this.ready.has(index)) {
      this.showPage(index, page, time);
      return;
    }
    if (!this.ensuring.has(index)) {
      const task = this.ensure(time)
        .then(() => options.onRecovery())
        .catch((error: unknown) => {
          this.frameError =
            error instanceof Error ? error : new Error(String(error));
          options.onError();
        })
        .finally(() => this.ensuring.delete(index));
      this.ensuring.set(index, task);
    }
    // Hold the last painted frame at its original time until the new page is ready.
    const lastPage = this.activePage?.page;
    if (
      lastPage &&
      time >= lastPage.start &&
      time < lastPage.start + (lastPage.frames.length * 1000) / lastPage.fps
    )
      this.drawPage(lastPage, time);
  }

  async sample(time: number): Promise<{ timeMs: number }> {
    await this.ensure(time);
    return { timeMs: time };
  }

  paint(): void {
    const page = this.activePage?.page ?? this.pages.get(0);
    if (page) this.drawPage(page, this.time);
  }

  intervals(): { start_ms: number; end_ms: number }[] {
    return [{ start_ms: 0, end_ms: this.manifest.duration_ms }];
  }

  close(): void {
    if (this.closed) return;
    this.closed = true;
    this.controller.abort();
    this.gl.deleteBuffer(this.instanceBuffer);
    for (const texture of this.textures.values())
      this.gl.deleteTexture(texture);
    this.textures.clear();
    this.activePage = null;
    this.pages.clear();
    this.ready.clear();
    this.ensuring.clear();
    this.gl.getExtension("WEBGL_lose_context")?.loseContext();
  }
}
