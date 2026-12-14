import { element, saveStatus } from "./lyrics-dom.js";
import type { State, Track } from "./lyrics-types.js";

type Write = (
  path: string,
  method: "POST" | "PATCH" | "DELETE",
  body: Record<string, unknown>,
  options: { expectedRevision: number },
) => Promise<boolean>;

const eye =
  '<svg aria-hidden="true" viewBox="0 0 20 20"><path d="M1.5 10Q10 -2 18.5 10Q10 22 1.5 10Z"/><circle cx="10" cy="10" r="2.8"/></svg>';
const eyeOff =
  '<svg aria-hidden="true" viewBox="0 0 20 20"><path d="M2 2l16 16M4 6q-1.5 1-2.5 4Q7 18 14 15M7 4.5q6-2 11.5 5.5L16 13"/></svg>';

export function bindTracks(
  getState: () => State,
  write: Write,
  importInto: (id: string) => void,
  selectTrack: (id: string) => void,
) {
  const panel = element("tracks", HTMLElement);
  const toggle = element("tracks-toggle", HTMLButtonElement);
  const list = element("tracks-list", HTMLElement);
  const add = element("track-add", HTMLButtonElement);
  const actions = element("track-actions", HTMLElement);
  const dialog = element("tracks-dialog", HTMLDialogElement);
  const title = element("tracks-title", HTMLElement);
  const edit = element("track-edit", HTMLFormElement);
  const name = element("track-name", HTMLInputElement);
  const role = element("track-role", HTMLSelectElement);
  const language = element("track-language", HTMLInputElement);
  const save = element("track-save", HTMLButtonElement);
  const removal = element("track-removal", HTMLElement);
  const warning = element("track-warning", HTMLElement);
  const keep = element("track-keep", HTMLButtonElement);
  const remove = element("track-delete", HTMLButtonElement);
  const status = element("tracks-status", HTMLElement);
  let target: Track | null = null;
  let revision = 0;
  let busy = false;
  let signature = "";
  let returnTo: HTMLElement | null = null;
  let rows = new Map<string, HTMLElement>();

  const preference = "beatwright.lyrics.tracks-collapsed";
  function collapse(value: boolean) {
    panel.classList.toggle("collapsed", value);
    list.hidden = add.hidden = value;
    toggle.ariaExpanded = String(!value);
    toggle.ariaLabel = toggle.title = value
      ? "Expand tracks"
      : "Collapse tracks";
    closeMenu();
  }
  try {
    collapse(localStorage.getItem(preference) === "true");
  } catch {
    collapse(false);
  }
  toggle.addEventListener("click", () => {
    collapse(!list.hidden);
    try {
      localStorage.setItem(preference, String(list.hidden));
    } catch {
      /* Storage may be disabled for local pages. */
    }
  });

  function closeMenu() {
    if (actions.matches(":popover-open")) actions.hidePopover();
  }
  const items = [...actions.querySelectorAll("button")];
  let menuAnchorTop = 0;
  function showMenu(track: Track, button: HTMLButtonElement) {
    if (actions.matches(":popover-open") && returnTo === button) {
      closeMenu();
      return;
    }
    closeMenu();
    target = track;
    returnTo = button;
    const { tracks } = getState().project;
    for (const item of items) {
      item.disabled =
        (item.dataset.action === "up" && tracks[0]?.id === track.id) ||
        (item.dataset.action === "down" && tracks.at(-1)?.id === track.id);
    }
    button.ariaExpanded = "true";
    const box = button.getBoundingClientRect();
    menuAnchorTop = box.top;
    actions.showPopover({ source: button });
    actions.style.left =
      Math.max(
        6,
        Math.min(
          box.right - actions.offsetWidth,
          innerWidth - actions.offsetWidth - 6,
        ),
      ) + "px";
    actions.style.top =
      Math.max(
        6,
        box.bottom + actions.offsetHeight + 10 < innerHeight
          ? box.bottom + 3
          : box.top - actions.offsetHeight - 3,
      ) + "px";
    items[0].focus({ preventScroll: true });
  }
  actions.addEventListener("beforetoggle", (e) => {
    if (e.newState === "closed" && returnTo) returnTo.ariaExpanded = "false";
  });
  actions.addEventListener("keydown", (e) => {
    e.stopPropagation();
    const options = items.filter((item) => !item.disabled);
    const index = options.findIndex((item) => item === document.activeElement);
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      options[
        (index + (e.key === "ArrowUp" ? -1 : 1) + options.length) %
          options.length
      ].focus();
    } else if (e.key === "Escape") {
      e.preventDefault();
      closeMenu();
      returnTo?.focus();
    }
  });
  actions.addEventListener("focusout", (e) => {
    if (
      e.relatedTarget instanceof Node &&
      e.relatedTarget !== returnTo &&
      !actions.contains(e.relatedTarget)
    )
      closeMenu();
  });
  window.addEventListener("resize", closeMenu);
  // Scrolling the button into view can dispatch a delayed event after the click.
  document.addEventListener(
    "scroll",
    () => {
      if (
        actions.matches(":popover-open") &&
        returnTo?.getBoundingClientRect().top !== menuAnchorTop
      )
        closeMenu();
    },
    true,
  );

  function showDialog(track: Track | null, deleting = false) {
    target = track;
    revision = getState().project.revision;
    status.textContent = "";
    edit.hidden = deleting;
    removal.hidden = !deleting;
    if (track && deleting) {
      title.textContent = "Delete track?";
      const lines = getState().lyrics.phrases.filter(
        (p) => p.track_id === track.id,
      );
      const words = lines.reduce((sum, p) => sum + p.words.length, 0);
      warning.textContent = lines.length
        ? `“${track.name}” and its lyrics will be deleted (${lines.length} line${lines.length === 1 ? "" : "s"} · ${words} word${words === 1 ? "" : "s"}). You can undo this.`
        : `“${track.name}” is empty. You can undo this deletion.`;
    } else {
      title.textContent = track ? "Edit track" : "Add track";
      name.value = track?.name ?? "";
      role.value = track?.role ?? "lead";
      language.value = track?.language ?? "";
      save.textContent = track ? "Save" : "Add track";
    }
    dialog.showModal();
    if (deleting) keep.focus();
    else {
      name.focus();
      name.select();
    }
  }

  function path(track: Track) {
    return "/api/tracks/" + encodeURIComponent(track.id);
  }
  async function change(
    url: string,
    method: "POST" | "PATCH" | "DELETE",
    body: Record<string, unknown>,
  ) {
    if (busy) return;
    const modal = dialog.open;
    const expectedRevision = modal ? revision : getState().project.revision;
    busy = panel.inert = edit.inert = removal.inert = true;
    status.textContent = "";
    const ok = await write(url, method, body, { expectedRevision });
    busy = panel.inert = edit.inert = removal.inert = false;
    if (modal) {
      if (ok) dialog.close();
      else {
        status.textContent =
          saveStatus.textContent || "Could not update the track.";
        if (!edit.hidden) name.focus();
      }
    }
  }
  for (const item of items)
    item.addEventListener("click", () => {
      if (!target) return;
      const action = item.dataset.action;
      closeMenu();
      if (action === "up" || action === "down") {
        void change(path(target) + "/move", "POST", { direction: action });
      } else showDialog(target, action === "delete");
    });
  add.addEventListener("click", () => {
    returnTo = add;
    showDialog(null);
  });
  keep.addEventListener("click", () => dialog.close());
  element("track-edit-cancel", HTMLButtonElement).addEventListener(
    "click",
    () => dialog.close(),
  );
  dialog.addEventListener("cancel", (e) => {
    if (busy) e.preventDefault();
  });
  dialog.addEventListener("close", () => {
    if (returnTo?.isConnected) returnTo.focus({ preventScroll: true });
    else
      (
        (target &&
          rows.get(target.id)?.querySelector<HTMLButtonElement>(".more")) ||
        add
      ).focus();
  });
  remove.addEventListener("click", () => {
    if (target) void change(path(target), "DELETE", { remove_phrases: true });
  });
  edit.addEventListener("submit", (e) => {
    e.preventDefault();
    const fields = {
      name: name.value.trim(),
      role: role.value,
      language: language.value.trim() || null,
    };
    if (target) void change(path(target), "PATCH", { changes: fields });
    else void change("/api/tracks", "POST", fields);
  });

  function bindGrip(
    grip: HTMLElement,
    row: HTMLElement,
    track: Track,
    original: number,
  ) {
    grip.addEventListener("pointerdown", (event) => {
      if (event.button !== 0 || !event.isPrimary || busy) return;
      event.preventDefault();
      const pointer = event.pointerId;
      const base = getState().project.revision;
      const others = [...rows.values()].filter((item) => item !== row);
      let targetIndex = original;
      let y = event.clientY;
      let x = event.clientX;
      let frame = 0;
      let marker: HTMLElement | undefined;
      const controller = new AbortController();
      const options = { signal: controller.signal };
      function preview() {
        frame = 0;
        marker?.classList.remove("drop-before", "drop-after");
        const bounds = list.getBoundingClientRect();
        if (x < bounds.left - 20 || x > bounds.right + 20) {
          targetIndex = original;
          return;
        }
        const old = list.scrollTop;
        if (y < bounds.top + 20) list.scrollTop -= 6;
        if (y > bounds.bottom - 20) list.scrollTop += 6;
        if (old !== list.scrollTop) frame = requestAnimationFrame(preview);
        targetIndex = others.filter((item) => {
          const rect = item.getBoundingClientRect();
          return y > rect.top + rect.height / 2;
        }).length;
        if (targetIndex === original) return;
        marker = others[targetIndex] ?? others.at(-1);
        marker?.classList.add(
          targetIndex === others.length ? "drop-after" : "drop-before",
        );
      }
      function finish(commit = false) {
        controller.abort();
        cancelAnimationFrame(frame);
        row.classList.remove("reordering");
        marker?.classList.remove("drop-before", "drop-after");
        if (grip.hasPointerCapture(pointer))
          grip.releasePointerCapture(pointer);
        if (
          commit &&
          original !== targetIndex &&
          base === getState().project.revision
        ) {
          void change(path(track) + "/move", "POST", { index: targetIndex });
        }
      }
      grip.setPointerCapture(pointer);
      row.classList.add("reordering");
      grip.addEventListener(
        "pointermove",
        (e) => {
          if (e.pointerId !== pointer) return;
          x = e.clientX;
          y = e.clientY;
          if (!frame) frame = requestAnimationFrame(preview);
        },
        options,
      );
      grip.addEventListener(
        "pointerup",
        (e) => {
          if (e.pointerId !== pointer) return;
          cancelAnimationFrame(frame);
          x = e.clientX;
          y = e.clientY;
          preview();
          finish(true);
        },
        options,
      );
      grip.addEventListener("lostpointercapture", () => finish(), options);
      document.addEventListener(
        "keydown",
        (e) => {
          if (e.key === "Escape") {
            e.preventDefault();
            finish();
          }
        },
        { ...options, capture: true },
      );
      window.addEventListener("blur", () => finish(), options);
    });
  }

  function render() {
    const state = getState();
    add.disabled = false;
    const counts = new Map<string, number>();
    for (const phrase of state.lyrics.phrases)
      counts.set(phrase.track_id, (counts.get(phrase.track_id) ?? 0) + 1);
    const tracks = state.project.tracks;
    // Keep keyboard focus and an open menu across unrelated cue edits.
    const key = JSON.stringify([tracks, [...counts]]);
    if (key === signature) return;
    signature = key;
    closeMenu();
    list.replaceChildren();
    rows = new Map();
    for (const [index, track] of tracks.entries()) {
      const count = counts.get(track.id) ?? 0;
      const row = document.createElement("div");
      row.className = "track-row";
      row.dataset.track = track.id;
      row.classList.toggle("hidden-track", !track.visible);
      rows.set(track.id, row);
      if (tracks.length > 1) {
        const grip = document.createElement("span");
        grip.className = "track-grip";
        grip.title = "Drag to reorder " + track.name;
        grip.setAttribute("aria-hidden", "true");
        row.append(grip);
        bindGrip(grip, row, track, index);
      }
      function button(label: string, className: string, handler: () => void) {
        const b = document.createElement("button");
        b.type = "button";
        b.className = "flat " + className;
        b.ariaLabel = b.title = label;
        b.addEventListener("click", handler);
        row.append(b);
        return b;
      }
      const show = () =>
        void change(path(track), "PATCH", {
          changes: { visible: !track.visible },
        });
      const visibility = button(
        (track.visible ? "Hide " : "Show ") + track.name,
        "visibility",
        show,
      );
      visibility.innerHTML = track.visible ? eye : eyeOff;
      const label = count
        ? `Select ${track.name} at the playhead`
        : `Import lyrics into ${track.name}`;
      const identity = button(label, "track-identity", () =>
        count ? selectTrack(track.id) : importInto(track.id),
      );
      identity.removeAttribute("aria-label");
      identity.disabled = !track.visible && count > 0;
      const text = document.createElement("strong");
      text.textContent = track.name;
      const meta = document.createElement("span");
      meta.textContent = [
        track.name.toLowerCase() === track.role
          ? ""
          : track.role.slice(0, 1).toUpperCase() + track.role.slice(1),
        track.language,
        !count ? "Import lyrics…" : count + " line" + (count === 1 ? "" : "s"),
      ]
        .filter(Boolean)
        .join(" · ");
      identity.append(text, meta);
      const more = button("Actions for " + track.name, "more", () =>
        showMenu(track, more),
      );
      more.popoverTargetElement = actions;
      more.addEventListener("click", (e) => e.preventDefault());
      more.ariaExpanded = "false";
      more.setAttribute("aria-controls", actions.id);
      more.textContent = "•••";
      list.append(row);
    }
    if (!tracks.length) {
      const empty = document.createElement("p");
      empty.className = "empty";
      empty.textContent = "No tracks yet.";
      list.append(empty);
    }
  }

  function highlight(id?: string) {
    for (const [track, row] of rows)
      row.classList.toggle("selected", track === id);
  }
  return { render, highlight };
}
