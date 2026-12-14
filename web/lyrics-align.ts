import type { GridSegment } from "./grid.js";
import {
  element,
  importDialog,
  importKind,
  importTrack,
} from "./lyrics-dom.js";

interface AlignmentContext {
  revision: number;
  divisor: number;
  tempo: GridSegment | undefined;
  tempoSections: number;
  blocked: string;
}

interface DownloadStatus {
  ready: boolean;
  download_bytes: number;
  runtime_ready: boolean;
  sources: { name: string; url: string }[];
}

interface JobStatus {
  state: "running" | "ready" | "error" | "cancelled";
  message: string;
  words?: number;
  flags?: number;
  lines?: number;
}

interface Run {
  revision: number;
  job: string;
  poll: AbortController;
  phase: "working" | "ready" | "applying" | "cancelling" | "cancel-failed";
  closeAfterCancel?: boolean;
}

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

async function request<T>(
  path: string,
  failure: string,
  init?: RequestInit,
): Promise<T> {
  const response = await fetch(`/api/alignment${path}`, {
    ...init,
    cache: "no-store",
  });
  if (response.ok) return (await response.json()) as T;
  const body = (await response.json().catch(() => null)) as {
    detail?: string;
    message?: string;
  } | null;
  throw new Error(
    body?.detail || body?.message || `${failure} (HTTP ${response.status})`,
  );
}

function post<T>(
  path: string,
  body: Record<string, unknown>,
  failure: string,
): Promise<T> {
  return request(path, failure, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    keepalive: path === "/cancel",
  });
}

function needsInstall(status: DownloadStatus): boolean {
  return !status.ready || !status.runtime_ready || status.download_bytes > 0;
}

function modelSize(bytes: number): string {
  const format = new Intl.NumberFormat(undefined, { maximumFractionDigits: 1 });
  if (bytes >= 1e9) return `${format.format(bytes / 1e9)} GB`;
  if (bytes >= 1e6) return `${format.format(bytes / 1e6)} MB`;
  if (bytes >= 1e3) return `${format.format(bytes / 1e3)} kB`;
  return `${bytes} B`;
}

function draftSummary(draft: JobStatus): string {
  const counts: string[] = [];
  for (const [count, noun] of [
    [draft.lines, "line"],
    [draft.words, "word"],
    [draft.flags, "flag"],
  ] as const) {
    if (count !== undefined)
      counts.push(`${count} ${noun}${count === 1 ? "" : "s"}`);
  }
  return counts.length
    ? `Draft ready · ${counts.join(" · ")}`
    : draft.message || "Draft ready.";
}

export function bindAlignment(
  getContext: () => AlignmentContext,
  apply: (job: string, revision: number) => Promise<void>,
): (visible: boolean) => void {
  const options = element("alignment-options", HTMLElement);
  const language = element("alignment-language", HTMLSelectElement);
  const sustains = element("alignment-sustains", HTMLElement);
  const file = element("alignment-file", HTMLInputElement);
  const sheet = element("alignment-text", HTMLTextAreaElement);
  const grid = element("alignment-grid", HTMLElement);
  const setup = element("alignment-setup", HTMLElement);
  const sources = element("alignment-sources", HTMLUListElement);
  const retry = element("alignment-retry", HTMLButtonElement);
  const consentRow = element("alignment-consent-row", HTMLElement);
  const consent = element("alignment-consent", HTMLInputElement);
  const progress = element("alignment-progress", HTMLProgressElement);
  const status = element("alignment-status", HTMLElement);
  const cancel = element("alignment-cancel", HTMLButtonElement);
  const action = element("alignment-action", HTMLButtonElement);

  let visible = false;
  let setupCheck: AbortController | null = null;
  let downloads: DownloadStatus | null = null;
  let readingFile: File | null = null;
  let fileError = "";
  let active: Run | null = null;

  function message(text: string, error = false): void {
    if (status.textContent !== text) status.textContent = text;
    status.classList.toggle("error", error);
  }

  function render(): void {
    importKind.disabled = visible && active !== null;
    if (!visible) return;
    const project = getContext();
    const tempo = project.tempo;
    const gridInfo = [`Snap grid 1/${project.divisor}`];
    if (tempo) {
      const bpm = Number((60_000 / tempo.quarter).toFixed(2));
      const offset = Number(tempo.start.toFixed(3));
      gridInfo.push(
        `${bpm} BPM`,
        `${tempo.numerator}/${tempo.denominator}`,
        `Beat offset ${offset} ms`,
      );
    }
    if (project.tempoSections > 1)
      gridInfo.push(`${project.tempoSections} tempo sections`);
    if (project.blocked) gridInfo.push(project.blocked);
    grid.textContent = gridInfo.join(" · ");
    sustains.textContent =
      language.value === "pt-BR"
        ? "Saves audio analysis on this computer."
        : "Saves audio analysis and isolated vocals on this computer to time held notes.";
    const tooLong =
      sheet.value.length > 10000 || Array.from(sheet.value).length > 5000;
    const problem = fileError || (tooLong ? "Use up to 5,000 characters." : "");
    if (problem && !active) message(problem, true);

    const phase = active?.phase;
    const install = downloads !== null && needsInstall(downloads);
    const stale = active !== null && active.revision !== project.revision;
    language.disabled =
      sheet.disabled =
      file.disabled =
      consent.disabled =
        active !== null;
    retry.disabled = active !== null;
    consentRow.hidden = !install;
    progress.hidden =
      phase !== "working" && phase !== "cancelling" && phase !== "applying";
    cancel.disabled = phase === "cancelling" || phase === "applying";
    cancel.textContent =
      phase === "ready" ? "Discard draft" : active ? "Cancel job" : "Close";
    importTrack.disabled = phase === "applying";
    action.textContent =
      phase === "ready" || phase === "applying"
        ? importTrack.value === "new"
          ? "Add to new track"
          : "Add to track"
        : "Start auto-timing";
    action.disabled = active
      ? phase !== "ready" || stale || Boolean(project.blocked)
      : Boolean(project.blocked) ||
        readingFile !== null ||
        Boolean(problem) ||
        !sheet.value.trim() ||
        !downloads ||
        (install && !consent.checked);
    if (phase === "ready" && stale)
      message("The project changed. Discard this draft and start again.", true);
  }

  async function checkDownloads(): Promise<void> {
    setupCheck?.abort();
    const check = new AbortController();
    setupCheck = check;
    downloads = null;
    consent.checked = false;
    retry.hidden = true;
    sources.hidden = true;
    sources.replaceChildren();
    setup.textContent = "Checking downloads…";
    setup.classList.remove("error");
    render();
    try {
      const result = await request<DownloadStatus>(
        `/status?${new URLSearchParams({ language: language.value })}`,
        "Could not check downloads",
        { signal: check.signal },
      );
      if (check.signal.aborted) return;
      const info: string[] = [];
      if (result.download_bytes > 0) {
        info.push(`Model downloads total ${modelSize(result.download_bytes)}.`);
      }
      if (!result.runtime_ready) {
        info.push(
          "First setup also installs Python 3.12 and CPU packages with uv (about 1.1 GB on disk).",
        );
      }
      setup.textContent =
        info.join(" ") ||
        (needsInstall(result)
          ? "Alignment setup is required."
          : "Ready. No downloads needed.");
      for (const source of result.sources) {
        if (!URL.canParse(source.url)) continue;
        const url = new URL(source.url);
        if (url.protocol !== "https:" && url.protocol !== "http:") continue;
        const item = document.createElement("li");
        const link = document.createElement("a");
        link.href = url.href;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        link.textContent = source.name;
        item.append(link);
        sources.append(item);
      }
      sources.hidden = !sources.childElementCount;
      downloads = result;
    } catch (error) {
      if (check.signal.aborted) return;
      setup.textContent = errorMessage(error);
      setup.classList.add("error");
      retry.hidden = false;
    }
    render();
  }

  function finish(run: Run, text: string, error = false): void {
    if (active !== run) return;
    active = null;
    if (visible) {
      message(text, error);
      void checkDownloads();
    }
  }

  async function watch(run: Run): Promise<void> {
    try {
      const result = await post<{ job: string }>(
        "/start",
        {
          job: run.job,
          revision: run.revision,
          text: sheet.value,
          language: language.value,
          divisor: getContext().divisor,
          install:
            downloads !== null && needsInstall(downloads) && consent.checked,
        },
        "Could not start auto-timing",
      );
      if (result.job !== run.job) throw new Error("Unexpected timing job.");
    } catch (error) {
      // The worker may have started even if the response never arrived.
      if (run.phase === "working") await discard(run, errorMessage(error));
      return;
    }
    while (run.phase === "working") {
      try {
        const update = await request<JobStatus>(
          `/jobs/${encodeURIComponent(run.job)}`,
          "Could not check job progress",
          { signal: run.poll.signal },
        );
        if (run.poll.signal.aborted) return;
        if (update.state === "ready") {
          run.phase = "ready";
          message(draftSummary(update));
          render();
          return;
        }
        if (update.state === "error" || update.state === "cancelled") {
          finish(
            run,
            update.message ||
              (update.state === "error"
                ? "Auto-timing failed."
                : "Job cancelled."),
            update.state === "error",
          );
          return;
        }
        message(update.message || "Auto-timing lyrics…");
      } catch (error) {
        if (run.poll.signal.aborted) return;
        message(`${errorMessage(error)} Retrying…`, true);
      }
      await new Promise((resolve) => window.setTimeout(resolve, 800));
    }
  }

  async function discard(run: Run, failure?: string): Promise<void> {
    if (run.phase === "cancelling" || run.phase === "applying") return;
    const ready = run.phase === "ready";
    run.phase = "cancelling";
    run.poll.abort();
    message(ready ? "Discarding draft…" : "Cancelling job…");
    render();
    try {
      const result = await post<{ cancelled: boolean }>(
        "/cancel",
        { job: run.job },
        "Could not cancel the job",
      );
      if (!result.cancelled) throw new Error("Could not cancel the job.");
      if (run.closeAfterCancel && visible && importDialog.open) {
        active = null;
        importDialog.close();
      } else {
        finish(
          run,
          failure ?? (ready ? "Draft discarded." : "Job cancelled."),
          Boolean(failure),
        );
      }
    } catch (error) {
      run.phase = "cancel-failed";
      run.closeAfterCancel = false;
      message(`${errorMessage(error)} Try cancelling again.`, true);
      render();
      if (visible) cancel.focus();
    }
  }

  action.addEventListener("click", async () => {
    if (!visible || action.disabled) return;
    if (active?.phase === "ready") {
      const run = active;
      run.phase = "applying";
      message("Adding track…");
      render();
      try {
        await apply(run.job, run.revision);
        active = null;
        importDialog.close();
      } catch (error) {
        run.phase = "ready";
        if (visible) {
          message(errorMessage(error), true);
          render();
          if (!action.disabled) action.focus();
        } else {
          void discard(run);
        }
      }
      return;
    }
    if (active || !downloads) return;
    const run: Run = {
      revision: getContext().revision,
      job: crypto.randomUUID().replaceAll("-", ""),
      phase: "working",
      poll: new AbortController(),
    };
    active = run;
    message("Starting auto-timing…");
    render();
    cancel.focus();
    void watch(run);
  });

  file.addEventListener("change", async () => {
    const selected = file.files?.[0];
    if (!selected) return;
    readingFile = selected;
    fileError = "";
    if (selected.size > 100000) {
      readingFile = null;
      file.value = "";
      fileError = "Choose a smaller text file. The limit is 100,000 bytes.";
      render();
      return;
    }
    message("Reading lyric sheet…");
    render();
    try {
      const text = new TextDecoder("utf-8", { fatal: true }).decode(
        await selected.arrayBuffer(),
      );
      if (readingFile !== selected) return;
      sheet.value = text;
      message("");
    } catch {
      if (readingFile !== selected) return;
      file.value = "";
      fileError = "Choose a UTF-8 text file.";
    }
    readingFile = null;
    render();
  });
  sheet.addEventListener("input", () => {
    file.value = "";
    fileError = "";
    readingFile = null;
    message("");
    render();
  });
  language.addEventListener("change", () => void checkDownloads());
  retry.addEventListener("click", () => void checkDownloads());
  consent.addEventListener("change", render);
  importTrack.addEventListener("change", render);
  cancel.addEventListener("click", () => {
    if (active) void discard(active);
    else importDialog.close();
  });

  function show(next: boolean): void {
    options.hidden = !next;
    if (!next) importTrack.disabled = false;
    if (next !== visible) {
      visible = next;
      if (visible) {
        if (!active) message("");
        void checkDownloads();
      } else {
        setupCheck?.abort();
        readingFile = null;
        fileError = "";
        file.value = "";
        if (active) {
          active.closeAfterCancel = false;
          void discard(active);
        }
      }
    }
    render();
  }

  importDialog.addEventListener("cancel", (event) => {
    if (!active || !visible) return;
    event.preventDefault();
    if (active.phase === "applying") return;
    active.closeAfterCancel = true;
    void discard(active);
  });
  importDialog.addEventListener("close", () => {
    if (!importDialog.open) show(false);
  });
  window.addEventListener("pagehide", () => {
    if (active?.phase === "applying") return;
    if (visible && importDialog.open) importDialog.close();
    if (visible) show(false);
    else if (active) void discard(active);
  });

  return show;
}
