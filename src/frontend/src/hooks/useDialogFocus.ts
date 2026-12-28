import { useCallback, useRef, type RefCallback, type RefObject } from 'react';

import { FOCUSABLE_SELECTOR, focusEscaped, tabTarget } from '../utils/dialogFocus';

/** The open dialogs, oldest first. Only the last one is in charge of keeping focus. */
const openDialogs: HTMLElement[] = [];

/** Finds what each open dialog returns focus to when it closes, if that is still on the page. */
const dialogReturnTargets = new Map<HTMLElement, () => HTMLElement | null>();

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
  const cleanupRef = useRef<(() => void) | null>(null);
  const ref = useCallback<RefCallback<HTMLElement>>(
    (dialog) => {
      cleanupRef.current?.();
      cleanupRef.current = null;
      if (!dialog) {
        return undefined;
      }
      const active = document.activeElement;
      const opener = active instanceof HTMLElement && active !== document.body ? active : null;
      // A dialog opened from inside another one returns to its own opener, or to the one
      // the first dialog would return to if that opener has gone, as it has once the first
      // dialog has closed behind this one.
      // With no focused control, such as a button that was disabled while it was pressed,
      // the dialog on top is taken to be the one this was opened from.
      const parent =
        opener === null ? openDialogs.at(-1) : openDialogs.find((open) => open.contains(opener));
      const parentTarget = parent ? dialogReturnTargets.get(parent) : undefined;
      /** The control to give focus back to: the opener, else the opener of the dialog under this one. */
      const returnTarget = () => {
        if (opener?.isConnected) {
          return opener;
        }
        return parentTarget?.() ?? null;
      };
      // The dialog takes focus as a whole, so a focus ring around it would only be noise.
      dialog.style.outline = 'none';
      // Registered first, so the dialog underneath does not pull focus back from this call.
      openDialogs.push(dialog);
      dialogReturnTargets.set(dialog, returnTarget);
      (initialFocusRef?.current ?? dialog).focus();

      /**
       * Wraps Tab and Shift+Tab at the ends of the dialog's visible controls. It listens on
       * the document so Tab is still caught after the focused control is removed, which
       * leaves focus on the page body.
       */
      const handleKeyDown = (event: KeyboardEvent) => {
        if (event.key !== 'Tab' || openDialogs.at(-1) !== dialog) {
          return;
        }
        const current =
          document.activeElement instanceof HTMLElement ? document.activeElement : null;
        const inside = current !== null && dialog.contains(current);
        if (!inside && !focusEscaped(current, dialog)) {
          // A floating panel of this dialog has focus.
          return;
        }
        const focusable = Array.from(
          dialog.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR),
        ).filter(
          (element) =>
            element.getClientRects().length > 0 &&
            getComputedStyle(element).visibility !== 'hidden' &&
            element.closest('[inert]') === null,
        );
        if (!inside) {
          event.preventDefault();
          const entry = event.shiftKey ? focusable.at(-1) : focusable[0];
          (entry ?? dialog).focus();
          return;
        }
        const target = tabTarget(focusable, current, dialog, event.shiftKey);
        if (target) {
          event.preventDefault();
          target.focus();
        }
      };

      /** Puts focus back in the dialog when something outside it takes it, such as a backdrop click. */
      const handleFocusIn = (event: FocusEvent) => {
        if (openDialogs.at(-1) === dialog && focusEscaped(event.target, dialog)) {
          dialog.focus();
        }
      };

      document.addEventListener('keydown', handleKeyDown);
      document.addEventListener('focusin', handleFocusIn);
      const cleanup = () => {
        if (!openDialogs.includes(dialog)) {
          return;
        }
        if (cleanupRef.current === cleanup) {
          cleanupRef.current = null;
        }
        // A dialog that was covered when it closed leaves focus with the one on top.
        const wasTopmost = openDialogs.at(-1) === dialog;
        openDialogs.splice(openDialogs.indexOf(dialog), 1);
        dialogReturnTargets.delete(dialog);
        document.removeEventListener('keydown', handleKeyDown);
        document.removeEventListener('focusin', handleFocusIn);
        if (wasTopmost) {
          returnTarget()?.focus();
        }
      };
      cleanupRef.current = cleanup;
      return cleanup;
    },
    [initialFocusRef],
  );

  return { ref, tabIndex: -1 };
}
