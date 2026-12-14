/** Playback shortcuts and wheel seeking shared by the preview and lyric editor. */

const TEXT_INPUT_TYPES = new Set([
  "email",
  "number",
  "password",
  "search",
  "tel",
  "text",
  "url",
]);

function inDialog(target: Element | null): boolean {
  return target?.closest("dialog") != null;
}

function inOpenMenu(target: Element | null): boolean {
  return target?.closest(".select-menu:not([hidden])") != null;
}

export function isTextEntry(target: EventTarget | null): boolean {
  if (!(target instanceof Element)) return false;
  if (
    target.closest("textarea, [contenteditable]:not([contenteditable='false'])")
  )
    return true;
  const input = target.closest("input");
  return input instanceof HTMLInputElement && TEXT_INPUT_TYPES.has(input.type);
}

/**
 * Whether the page should act on a shortcut.
 *
 * Text entry and open dialogs keep native behaviour. An open select menu
 * handles its own arrow keys, Home/End, Enter and Escape. Other controls,
 * including closed selects, buttons, checkboxes and ranges, yield to page
 * shortcuts such as Space and the arrows.
 */
export function shouldCaptureKey(event: KeyboardEvent): boolean {
  if (event.defaultPrevented || isTextEntry(event.target)) return false;
  const target = event.target instanceof Element ? event.target : null;
  return !inDialog(target) && !inOpenMenu(target);
}

/** Whether the page should turn a wheel gesture into a seek. */
export function shouldCaptureWheel(event: WheelEvent): boolean {
  if (event.defaultPrevented || isTextEntry(event.target)) return false;
  const target = event.target instanceof Element ? event.target : null;
  return !inDialog(target) && !inOpenMenu(target);
}

/**
 * Seek on scroll without requiring focus on a control. Text fields, dialogs,
 * open menus and panels matching `exclude` keep their own wheel events.
 */
export function bindWheelSeek(
  handler: (event: WheelEvent) => void,
  exclude = "",
): void {
  document.addEventListener(
    "wheel",
    (event) => {
      if (!shouldCaptureWheel(event)) return;
      const target = event.target instanceof Element ? event.target : null;
      if (exclude && target?.closest(exclude)) return;
      handler(event);
    },
    { passive: false },
  );
}
