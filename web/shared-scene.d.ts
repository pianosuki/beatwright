import type {
  PreviewProvider,
  SharedSceneOptions,
  TimelineSceneOptions,
} from "./contracts.js";

export const SharedSceneProvider: {
  prepare(options: SharedSceneOptions): Promise<PreviewProvider>;
};

export const TimelineSceneProvider: {
  prepare(options: TimelineSceneOptions): Promise<PreviewProvider>;
};
