/** Tempo-map arithmetic and time formatting shared by the preview and the lyric editor. */

export interface TempoRow {
  start_ms: number | string;
  quarter_ms: number | string;
  numerator: number;
  denominator: number;
}

export interface GridSegment {
  start: number;
  beat: number;
  quarter: number;
  beatsPerBar: number;
  numerator: number;
  denominator: number;
}

export type TickKind =
  | "bar"
  | "beat"
  | "half"
  | "quarter"
  | "eighth"
  | "sixteenth"
  | "triplet"
  | "triplet-sub";

export interface Tick {
  position: number;
  kind: TickKind;
}

export interface TickWindow {
  from: number;
  to: number;
  divisor: number;
  stride: number;
  limit: number;
  /** The first segment may place ticks before its own start. */
  allowNegative: boolean;
}

function ratio(value: number | string): number {
  const [numerator, denominator = 1] = String(value).split("/").map(Number);
  return (numerator ?? 0) / (denominator ?? 1);
}

export function segments(rows: readonly TempoRow[] | undefined): GridSegment[] {
  return (rows ?? [])
    .map((row) => {
      const quarter = ratio(row.quarter_ms);
      return {
        start: ratio(row.start_ms),
        beat: (quarter * 4) / ratio(row.denominator),
        quarter,
        beatsPerBar: Number(row.numerator),
        numerator: Number(row.numerator),
        denominator: Number(row.denominator),
      };
    })
    .filter(
      (row) =>
        Number.isFinite(row.start) &&
        Number.isFinite(row.beat) &&
        row.beat > 0 &&
        Number.isFinite(row.beatsPerBar) &&
        row.beatsPerBar >= 1,
    );
}

function tickKind(
  index: number,
  divisor: number,
  beatsPerBar: number,
): TickKind {
  if (index % (beatsPerBar * divisor) === 0) return "bar";
  if (index % divisor === 0) return "beat";
  if (divisor % 3 === 0)
    return divisor === 12 && index % 2 === 1 ? "triplet-sub" : "triplet";
  if (index % (divisor / 2) === 0) return "half";
  if (index % (divisor / 4) === 0) return "quarter";
  if (index % (divisor / 8) === 0) return "eighth";
  return "sixteenth";
}

export function ticks(
  row: GridSegment,
  next: number | undefined,
  window: TickWindow,
): Tick[] {
  const step = row.beat / window.divisor;
  const end = Math.min(window.to, next ?? Number.POSITIVE_INFINITY);
  const first =
    Math.ceil((window.from - row.start) / step / window.stride) * window.stride;
  const start = window.allowNegative ? first : Math.max(0, first);
  const out: Tick[] = [];
  for (let index = start; out.length < window.limit; index += window.stride) {
    const position = row.start + index * step;
    if (position >= end) break;
    out.push({
      position,
      kind: tickKind(index, window.divisor, row.beatsPerBar),
    });
  }
  return out;
}

/** The next grid position strictly after (or before) `time`, in milliseconds. */
function nextTick(
  time: number,
  direction: number,
  divisor: number,
  rows: readonly GridSegment[],
): number {
  const index = Math.max(
    0,
    rows.findLastIndex((item) =>
      direction > 0 ? item.start <= time : item.start < time,
    ),
  );
  const row = rows[index];
  if (!row) return time + direction * 100;
  const step = row.beat / divisor;
  const position = (time - row.start) / step;
  const next =
    direction > 0
      ? Math.floor(position + 1e-8) + 1
      : Math.ceil(position - 1e-8) - 1;
  const target = row.start + next * step;
  const ceiling = rows[index + 1]?.start ?? Number.POSITIVE_INFINITY;
  return Math.max(0, direction > 0 ? Math.min(target, ceiling) : target);
}

export function step(
  time: number,
  count: number,
  divisor: number,
  rows: readonly GridSegment[],
): number {
  const direction = Math.sign(count);
  let target = time;
  for (let remaining = Math.abs(count); remaining > 0; remaining--) {
    // The playhead can store 234 ms for a tick at 234.375 ms. Skip any
    // candidate that would put it back on the same displayed millisecond.
    const current = Math.round(target);
    do {
      const next = nextTick(target, direction, divisor, rows);
      if (next === target) return target;
      target = next;
    } while (Math.round(target) === current);
  }
  return target;
}

export function wheelDelta(event: WheelEvent): number {
  return (
    event.deltaY * (event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? 80 : 1)
  );
}

export function wheelSteps(
  residual: number,
  delta: number,
): { steps: number; residual: number } {
  const total = residual + delta;
  const steps = Math.trunc(total / 80);
  return { steps, residual: total - steps * 80 };
}

export function zoomSpan(span: number, delta: number): number {
  return Math.max(1200, Math.min(60000, span * Math.exp(delta * 0.0015)));
}

export function formatTime(value: number): string {
  const ms = Math.round(Math.max(0, value));
  const minutes = Math.floor(ms / 60000);
  const seconds = Math.floor((ms % 60000) / 1000);
  const millis = ms % 1000;
  return `${minutes}:${String(seconds).padStart(2, "0")}.${String(millis).padStart(3, "0")}`;
}

/** `m:ss`, for duration labels. */
export function formatSeconds(value: number): string {
  return formatTime(value).slice(0, -4);
}

/** `m:ss.t`, for tick labels. */
export function formatTenths(value: number): string {
  return formatTime(value).slice(0, -2);
}
