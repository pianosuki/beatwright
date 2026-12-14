/** Transport bar shared by the preview and lyric editor. */

export const DIVISORS = [1, 2, 3, 4, 6, 8, 12, 16] as const;
export const SPEEDS = ["0.25", "0.5", "0.75", "1", "1.5", "2"] as const;

export interface TransportOptions {
  loop?: boolean;
  hint?: string;
}

export function renderTransport(
  host: HTMLElement,
  options: TransportOptions = {},
): void {
  host.classList.add("transport");
  host.innerHTML = `
    <button id="play" class="play" type="button" aria-label="Play or pause">▶</button>
    <div class="timecode">
      <output id="time">0:00.000</output><span id="duration"></span>
      <output id="time-announcer" class="sr-only" aria-live="polite"></output>
    </div>
    <label>Grid
      <select id="snap">${DIVISORS.map(
        (divisor) =>
          `<option value="${divisor}"${divisor === 2 ? " selected" : ""}>1/${divisor}</option>`,
      ).join("")}</select>
    </label>
    <label>Speed
      <select id="speed">${SPEEDS.map(
        (speed) =>
          `<option value="${speed}"${speed === "1" ? " selected" : ""}>${speed}x</option>`,
      ).join("")}</select>
    </label>
    ${options.loop ? '<button id="loop" class="ghost" type="button" aria-pressed="false">Loop</button>' : ""}
    <label class="volume">Volume
      <input id="volume" type="range" min="0" max="100" value="50" />
    </label>
  `;
  if (options.hint) {
    const hint = document.createElement("span");
    hint.className = "hint";
    hint.textContent = options.hint;
    host.append(hint);
  }
  for (const select of host.querySelectorAll("select")) enhanceSelect(select);
  // Replace select menus outside dialogs. Dialog fields keep native form behaviour.
  for (const select of document.querySelectorAll("select")) {
    if (select.closest("dialog")) continue;
    enhanceSelect(select as HTMLSelectElement);
  }
  document.addEventListener("pointerdown", (event) => {
    if (!(event.target instanceof Element)) return;
    if (!event.target.closest(".select-control, .select-menu")) closeMenus();
  });
}

const enhanced = new WeakMap<HTMLSelectElement, () => void>();
let menuSequence = 0;

function closeMenus(): void {
  for (const menu of document.querySelectorAll<HTMLElement>(".select-menu"))
    menu.hidden = true;
  for (const button of document.querySelectorAll<HTMLElement>(
    ".select-button[aria-expanded='true']",
  ))
    button.setAttribute("aria-expanded", "false");
}

/** The visible label text, without the hidden select and its replacement. */
function labelText(select: HTMLSelectElement): string {
  const label = select.labels?.[0];
  if (!label) return select.getAttribute("aria-label") ?? "";
  const clone = label.cloneNode(true) as HTMLElement;
  for (const node of clone.querySelectorAll("select, .select-control"))
    node.remove();
  return (clone.textContent ?? "").trim();
}

/**
 * Replace the native popup with a menu the page controls. The hidden select
 * still provides `value`, `selectedIndex` and `options`.
 *
 * While the menu is closed, Space controls playback and the arrows seek.
 * Enter or a click opens the menu. The open list handles the arrows,
 * Home/End, Enter, Escape and Tab.
 */
export function enhanceSelect(select: HTMLSelectElement): void {
  if (enhanced.has(select)) return;
  const control = document.createElement("div");
  control.className = "select-control";
  const button = document.createElement("button");
  button.type = "button";
  button.className = "select-button";
  button.id = `select-button-${++menuSequence}`;
  button.setAttribute("aria-haspopup", "listbox");
  button.setAttribute("aria-expanded", "false");
  const name = labelText(select);
  const menu = document.createElement("div");
  menu.className = "select-menu";
  menu.id = `select-menu-${menuSequence}`;
  menu.setAttribute("role", "listbox");
  if (name) menu.setAttribute("aria-label", name);
  button.setAttribute("aria-controls", menu.id);
  menu.hidden = true;
  const items = [...select.options].map((option, index) => {
    const item = document.createElement("button");
    item.type = "button";
    item.className = "select-option";
    item.setAttribute("role", "option");
    item.tabIndex = -1;
    item.textContent = option.textContent;
    item.addEventListener("click", () => {
      select.selectedIndex = index;
      select.dispatchEvent(new Event("change", { bubbles: true }));
      closeMenus();
      button.focus();
    });
    menu.append(item);
    return item;
  });
  const sync = () => {
    const selected = select.selectedOptions[0]?.textContent ?? "";
    button.textContent = selected;
    if (name) button.setAttribute("aria-label", `${name} ${selected}`);
    items.forEach((item, index) =>
      item.setAttribute(
        "aria-selected",
        String(index === select.selectedIndex),
      ),
    );
  };
  const open = () => {
    closeMenus();
    menu.hidden = false;
    button.setAttribute("aria-expanded", "true");
    const rect = button.getBoundingClientRect();
    menu.style.minWidth = `${rect.width}px`;
    const height = menu.offsetHeight;
    const below = rect.bottom + 4;
    menu.style.left = `${rect.left}px`;
    menu.style.top = `${
      below + height > window.innerHeight
        ? Math.max(4, rect.top - height - 4)
        : below
    }px`;
    (items[select.selectedIndex] ?? items[0])?.focus();
  };
  const close = (restoreFocus: boolean) => {
    if (menu.hidden) return;
    closeMenus();
    if (restoreFocus) button.focus();
  };
  button.addEventListener("click", () => {
    if (menu.hidden) open();
    else close(false);
  });
  button.addEventListener("keydown", (event) => {
    // Enter opens the menu. Space and the arrows stay with playback.
    if (event.key === "Enter") {
      event.preventDefault();
      if (menu.hidden) open();
      else close(true);
    }
  });
  menu.addEventListener("keydown", (event) => {
    const current = items.indexOf(document.activeElement as HTMLButtonElement);
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      event.stopPropagation();
      const step = event.key === "ArrowDown" ? 1 : -1;
      const next = Math.min(
        items.length - 1,
        Math.max(0, (current < 0 ? select.selectedIndex : current) + step),
      );
      items[next]?.focus();
    } else if (event.key === "Home" || event.key === "End") {
      event.preventDefault();
      event.stopPropagation();
      items[event.key === "Home" ? 0 : items.length - 1]?.focus();
    } else if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      event.stopPropagation();
      if (current >= 0) items[current].click();
    } else if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      close(true);
    } else if (event.key === "Tab") {
      close(false);
    }
  });
  menu.addEventListener("focusout", (event) => {
    const next = event.relatedTarget;
    if (!(next instanceof Node) || (!menu.contains(next) && next !== button))
      close(false);
  });
  select.addEventListener("change", sync);
  select.hidden = true;
  select.after(control);
  control.append(button);
  document.body.append(menu);
  enhanced.set(select, sync);
  sync();
}

/** Re-read the selects after page code sets them directly. */
export function syncTransportSelects(): void {
  for (const select of document.querySelectorAll("select"))
    enhanced.get(select)?.();
}
