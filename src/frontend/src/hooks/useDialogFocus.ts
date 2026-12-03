import type { RefObject } from 'react';

import { FOCUSABLE_SELECTOR, tabTarget } from '../utils/dialogFocus';
import { useMountEffect } from './useMountEffect';

/**
 * Keyboard focus for a modal dialog: moves into it when it mounts, keeps Tab inside it,
 * and returns to the element that opened it when it unmounts.
 *
 * `dialogRef` is the dialog element, which needs `tabIndex={-1}` to take focus. Pass
 * `initialFocusRef` to put focus on a control instead, such as the only text box.
 */
export function useDialogFocus(
  dialogRef: RefObject<HTMLElement | null>,
  initialFocusRef?: RefObject<HTMLElement | null>,
): void {
  useMountEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) {
      return undefined;
    }
    const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    (initialFocusRef?.current ?? dialog).focus();

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Tab') {
        return;
      }
      const focusable = Array.from(dialog.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR));
      const active = document.activeElement instanceof HTMLElement ? document.activeElement : null;
      const target = tabTarget(focusable, active, dialog, event.shiftKey);
      if (target) {
        event.preventDefault();
        target.focus();
      }
    };

    dialog.addEventListener('keydown', handleKeyDown);
    return () => {
      dialog.removeEventListener('keydown', handleKeyDown);
      if (opener?.isConnected) {
        opener.focus();
      }
    };
  });
}
