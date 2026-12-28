export type SheetCloseAction = 'ignore' | 'close-now' | 'animate';

/**
 * Decides what a close request on the phone search-options sheet should do.
 *
 * - Already closing: ignore (double-taps, repeated Escape).
 * - A nested floating panel (Direct-mode filter dropdown) is open: ignore so Escape
 *   closes just the dropdown, matching the desktop popover's dismiss behaviour.
 * - Reduced motion: close immediately instead of waiting for the exit animation.
 * - Otherwise: play the slide-down exit, which calls onClose when it finishes.
 */
export function resolveSheetClose({
  isClosing,
  reducedMotion,
  floatingPanelOpen = false,
}: {
  isClosing: boolean;
  reducedMotion: boolean;
  floatingPanelOpen?: boolean;
}): SheetCloseAction {
  if (isClosing || floatingPanelOpen) {
    return 'ignore';
  }
  return reducedMotion ? 'close-now' : 'animate';
}
