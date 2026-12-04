import { useCallback, type RefCallback, type RefObject } from 'react';

import { FOCUSABLE_SELECTOR, focusEscaped, tabTarget } from '../utils/dialogFocus';

interface DialogFocusProps {
  ref: RefCallback<HTMLElement>;
  tabIndex: -1;
}

/**
 * Keyboard focus for a modal dialog: moves into it when it appears, keeps Tab inside it,
 * and returns to the element that opened it when it goes away.
 *
 * Spread the result on the dialog element: `<div role="dialog" {...useDialogFocus()}>`.
 * It follows the element itself, so it works for a dialog that renders only once its data
 * has loaded or that sits behind an early `return null`.
 *
 * Focus starts on the dialog. Pass `initialFocusRef` to start on a control instead, such as
 * the only text box; the dialog is used when that ref is empty.
 */
export function useDialogFocus(initialFocusRef?: RefObject<HTMLElement | null>): DialogFocusProps {
  const ref = useCallback<RefCallback<HTMLElement>>(
    (dialog) => {
      if (!dialog) {
        return undefined;
      }
      const active = document.activeElement;
      const opener = active instanceof HTMLElement && active !== document.body ? active : null;
      // The dialog takes focus as a whole, so a focus ring around it would only be noise.
      dialog.style.outline = 'none';
      (initialFocusRef?.current ?? dialog).focus();

      /** Wraps Tab and Shift+Tab at the ends of the dialog's visible controls. */
      const handleKeyDown = (event: KeyboardEvent) => {
        if (event.key !== 'Tab') {
          return;
        }
        const focusable = Array.from(
          dialog.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR),
        ).filter((element) => element.getClientRects().length > 0);
        const current = document.activeElement;
        const target = tabTarget(
          focusable,
          current instanceof HTMLElement ? current : null,
          dialog,
          event.shiftKey,
        );
        if (target) {
          event.preventDefault();
          target.focus();
        }
      };

      // A click on the backdrop moves focus out of the dialog even when the dialog stays open.
      /** Puts focus back in the dialog when something outside it takes it. */
      const handleFocusIn = (event: FocusEvent) => {
        if (focusEscaped(event.target, dialog)) {
          dialog.focus();
        }
      };

      dialog.addEventListener('keydown', handleKeyDown);
      document.addEventListener('focusin', handleFocusIn);
      return () => {
        dialog.removeEventListener('keydown', handleKeyDown);
        document.removeEventListener('focusin', handleFocusIn);
        if (opener?.isConnected) {
          opener.focus();
        }
      };
    },
    [initialFocusRef],
  );

  return { ref, tabIndex: -1 };
}
