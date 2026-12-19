import { useEffect } from 'react';

type OverflowStyle = { overflow: string };

let activeLocks = 0;
let overflowBeforeLock = '';

// Modals can overlap (e.g. a confirmation opened from the releases modal), so count
// the open locks and restore the original overflow only when the last one is released.
// Each lock saving and restoring its own value would leave the page at `hidden`.
export function lockBodyScroll(style: OverflowStyle): () => void {
  if (activeLocks === 0) {
    overflowBeforeLock = style.overflow;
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
