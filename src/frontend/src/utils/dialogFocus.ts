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

/** Floating panels marked `data-focus-scope` may hold focus above a dialog. */
const FLOATING_FOCUS_SCOPE = '[data-focus-scope]';

/**
 * Whether focus that landed on `target` has escaped `dialog`. Focus in a floating panel
 * marked `data-focus-scope` is not an escape.
 */
export function focusEscaped(target: EventTarget | null, dialog: HTMLElement): boolean {
  if (!(target instanceof HTMLElement) || dialog.contains(target)) {
    return false;
  }
  return target.closest(FLOATING_FOCUS_SCOPE) === null;
}

/**
 * Whether an open floating dropdown belongs to one of the dialogs matching `rootSelector`.
 * Absolute panels live inside the dialog; portalled panels are matched back to their
 * trigger root by the shared Dropdown id.
 */
export function hasOpenFloatingDropdownWithin(rootSelector: string): boolean {
  const roots = Array.from(document.querySelectorAll<HTMLElement>(rootSelector));
  if (roots.length === 0) {
    return false;
  }
  for (const panel of document.querySelectorAll<HTMLElement>(FLOATING_FOCUS_SCOPE)) {
    if (roots.some((root) => root.contains(panel))) {
      return true;
    }
    const dropdownId = panel.getAttribute('data-dropdown-id');
    if (!dropdownId) {
      continue;
    }
    for (const root of roots) {
      const owners = root.querySelectorAll<HTMLElement>('[data-dropdown-root]');
      if (
        Array.from(owners).some((owner) => owner.getAttribute('data-dropdown-root') === dropdownId)
      ) {
        return true;
      }
    }
  }
  return false;
}
