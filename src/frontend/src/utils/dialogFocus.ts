export const FOCUSABLE_SELECTOR = [
  'a[href]',
  'button:not([disabled])',
  'input:not([disabled]):not([type="hidden"])',
  'select:not([disabled])',
  'textarea:not([disabled])',
  '[tabindex]:not([tabindex="-1"])',
].join(',');

/**
 * Where Tab should land so focus stays inside a dialog.
 *
 * `focusable` are the dialog's tabbable controls in order and `active` is the focused
 * element. Returns the element to focus, or null when the browser's own move stays inside
 * the dialog. The dialog itself holds focus when it opens, so Shift+Tab from it wraps to
 * the last control.
 */
export function tabTarget<T>(
  focusable: readonly T[],
  active: T | null,
  dialog: T,
  shiftKey: boolean,
): T | null {
  if (focusable.length === 0) {
    return dialog;
  }
  const first = focusable[0];
  const last = focusable[focusable.length - 1];
  if (shiftKey) {
    return active === first || active === dialog ? last : null;
  }
  return active === last ? first : null;
}

/** Other dialogs, and floating panels marked `data-focus-scope`, may hold focus above a dialog. */
const OTHER_FOCUS_SCOPE = '[role="dialog"], [data-focus-scope]';

/**
 * Whether focus that landed on `target` has escaped `dialog`. Focus inside another dialog
 * stacked on top, or in a floating panel marked `data-focus-scope`, is not an escape.
 */
export function focusEscaped(target: EventTarget | null, dialog: HTMLElement): boolean {
  if (!(target instanceof HTMLElement) || dialog.contains(target)) {
    return false;
  }
  return target.closest(OTHER_FOCUS_SCOPE) === null;
}
