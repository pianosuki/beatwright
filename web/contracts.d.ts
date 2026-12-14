export interface ProjectMedia {
  audio_path: string | null;
}

export interface Project {
  name: string;
  canvas: { width: number; height: number };
  tempo_map: {
    start_ms: number | string;
    quarter_ms: number | string;
    numerator: number;
    denominator: number;
  }[];
  media: ProjectMedia;
}

export interface CompiledTimeline {
  kind?: "connected_paths";
  fps?: number;
  canvas: [number, number];
  duration_ms: number;
  manifest_sha256: string;
  audio_sha256: string | null;
}

export interface SharedEngine {
  profile: string;
  protocol: string;
  wasm_sha256: string;
  native_sha256: string;
  numerical_profile: string;
  clock_profile: string;
  consumer_sha256: Record<string, string>;
}

export interface SceneDescriptor {
  id: string;
  scene_url: string;
  digest: string;
}

export interface PlaybackState {
  manifest: string;
  manifest_sha256: string;
  duration_ms: number;
  canvas: [number, number];
  fps: number;
  audio_sha256: string | null;
}

export interface PreviewBuild {
  id: string | null;
  kind?: "timeline" | "playback";
  building: boolean;
  current: boolean;
}

export interface PreviewState {
  revision?: string | null;
  project: Project | null;
  timeline?: CompiledTimeline | null;
  playback?: PlaybackState | null;
  scenes: SceneDescriptor[];
  errors: Record<
    string,
    { scene_file?: string; line?: number; message: string }
  >;
  build: PreviewBuild;
  shared_engine?: SharedEngine | null;
}

export interface GridMetrics {
  cssWidth: number;
  cssHeight: number;
  dpr: number;
}

export interface PreviewProvider {
  canvas: HTMLCanvasElement;
  frameError: Error | null;
  raster?: unknown;
  lastFrame: unknown;
  sample(time: number): Promise<unknown>;
  paint(): void;
  render(
    time: number,
    options?: {
      seek?: boolean;
      onError?: (error: Error) => void;
      onRecovery?: () => void;
    },
  ): void;
  intervals(): { end_ms: number }[];
  close(): void;
}

interface ProviderBase {
  buildId: string;
  time: number;
  canvas: HTMLCanvasElement;
  signal: AbortSignal;
}

export interface SharedSceneOptions extends ProviderBase {
  kind: "shared";
  descriptors: SceneDescriptor[];
  sharedEngine?: SharedEngine | null;
  readGrid: () => GridMetrics;
  replaceCanvas: (
    canvas: HTMLCanvasElement,
    previous: HTMLCanvasElement,
  ) => void;
}

export interface TimelineSceneOptions extends ProviderBase {
  kind: "timeline";
  timeline: CompiledTimeline;
}

export interface PlaybackOptions extends ProviderBase {
  kind: "playback";
  playback: PlaybackState;
}

export type ProviderOptions =
  SharedSceneOptions | TimelineSceneOptions | PlaybackOptions;
