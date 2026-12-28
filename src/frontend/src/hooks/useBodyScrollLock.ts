import { useEffect } from 'react';

type OverflowStyle = { overflow: string };

let activeLocks = 0;
let overflowBeforeLock = '';
let savedHtmlOverflow: string | null = null;

// Modals can overlap (e.g. a confirmation opened from the releases modal), so count
// the open locks and restore the original overflow only when the last one is released.
// Each lock saving and restoring its own value would leave the page at `hidden`.
//
// On iOS Safari the document scrolls on the root `<html>` element, so `body {
// overflow: hidden }` alone still lets the page scroll behind fixed overlays. Lock
// both, without pinning the body (pinning changes fixed-overlay positioning on iOS).
export function lockBodyScroll(style: OverflowStyle): () => void {
  const hasDocument = typeof document !== 'undefined';

  if (activeLocks === 0) {
    overflowBeforeLock = style.overflow;
    if (hasDocument) {
      savedHtmlOverflow = document.documentElement.style.overflow;
      document.documentElement.style.overflow = 'hidden';
    }
  }
  activeLocks += 1;
  style.overflow = 'hidden';

  let released = false;
  return () => {
    if (released) {
      return;
    }
    released = true;
    activeLocks -= 1;
    if (activeLocks === 0) {
      style.overflow = overflowBeforeLock;
      if (hasDocument && savedHtmlOverflow !== null) {
        document.documentElement.style.overflow = savedHtmlOverflow;
        savedHtmlOverflow = null;
      }
    }
  };
}

export function useBodyScrollLock(isLocked: boolean): void {
  useEffect(() => {
    if (!isLocked) {
      return undefined;
    }

    return lockBodyScroll(document.body.style);
  }, [isLocked]);
}
