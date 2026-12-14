import type { TempoRow } from "./grid.js";

export interface Section {
  id: string;
  label: string;
  start_ms: number;
  end_ms: number;
}

export interface Track {
  id: string;
  name: string;
  color: string;
  role: string;
  language: string | null;
  visible: boolean;
}

export interface RepeatLink {
  source_phrase_id: string;
  anchor_ms: number;
  overrides: Record<string, string[]>;
}

export interface Word {
  review_flags?: string[];
  id: string;
  text: string;
  onset_ms: number;
  release_ms: number;
  lead_in_ms: number;
  lead_out_ms: number;
  lead_in_beats?: string;
  lead_out_beats?: string;
  fade_in_ms: number;
  fade_out_ms: number;
  review_status: "proposed" | "reviewed";
}

export interface Phrase {
  id: string;
  track_id: string;
  section_id: string | null;
  source_line: number | null;
  source_name: string | null;
  split_mode: "whitespace" | "character";
  words: Word[];
  repeat_link?: RepeatLink;
}

export interface CueWindow {
  entry_ms: number;
  exit_ms: number;
}

export interface TimelineStatus {
  sha256: string;
  revision: number | null;
  stale: boolean;
}

export interface ProjectState {
  auto_timing?: boolean;
  retiming?: boolean;
  id: string;
  name: string;
  revision: number;
  canvas: { width: number; height: number } | null;
  settings: { snap_divisor?: number };
  media: { audio: boolean; background: boolean; audio_key: string | null };
  tempo_map: TempoRow[];
  sections: Section[];
  tracks: Track[];
  timeline: TimelineStatus | null;
  recompile_command: string;
}

export interface Issue {
  kind: string;
  message?: string;
  word_id?: string;
  word_ids?: string[];
  track_id?: string;
  phrase_id?: string;
}

export interface ReimportItem {
  track_id: string;
  phrase_id: string;
  reason?: string;
}

export interface State {
  project: ProjectState;
  lyrics: { phrases: Phrase[]; reimport_pending?: ReimportItem[] };
  cue_windows: Record<string, CueWindow>;
  issues: Issue[];
  history: { undo_count: number; redo_count: number; legacy?: boolean };
}

export type Detail = Record<string, unknown>;

export interface WriteResponse {
  state: State;
  detail: Detail;
}

export interface WordEntry {
  word: Word;
  phrase: Phrase;
  track: Track;
}

export interface StageRecord {
  word: Word;
  phrase: Phrase;
  track: Track;
  width: number;
  position: number;
  node: HTMLElement | null;
}

export interface StageTrack {
  row: HTMLElement;
  ribbon: HTMLElement;
  ribbonTrack: HTMLElement;
  track: Track;
  records: StageRecord[];
  firstTime: number;
  lastRelease: number;
}

export interface CachedWaveform {
  version: number;
  key: string;
  stepMs: number;
  min: Float32Array;
  max: Float32Array;
}
