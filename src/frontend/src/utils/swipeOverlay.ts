export const MODAL_BACKDROP_ALPHA = 0.6;
export const SWIPE_EASE = 'cubic-bezier(0.32, 0.72, 0, 1)';
export const SWIPE_BACKDROP_MS = 240;

function isMobileSheet(): boolean {
  return window.matchMedia('(max-width: 639px)').matches;
}

/** The dimmed scrim behind Details/Release modals. */
export function modalOverlayFor(surface: Element | null): HTMLElement | null {
  return surface?.closest<HTMLElement>('.modal-overlay') ?? null;
}

/** Follow the finger while dragging a sheet down. */
export function setModalOverlaySwipeProgress(
  overlay: HTMLElement | null,
  offset: number,
  viewportHeight: number,
): void {
  if (!overlay) {
    return;
  }
  if (isMobileSheet()) {
    // Hide only the backdrop immediately on drag start; the sheet itself must stay
    // opaque while it pulls down over the static page underneath.
    overlay.style.transition = 'none';
    overlay.style.backgroundColor = 'transparent';
    return;
  }
  const progress = Math.min(1, Math.max(0, offset / Math.max(1, viewportHeight)));
  const alpha = MODAL_BACKDROP_ALPHA * (1 - progress * 1.1);
  overlay.style.transition = 'none';
  overlay.style.backgroundColor = `rgba(0, 0, 0, ${Math.max(0, alpha).toFixed(3)})`;
}

/** Spring the scrim back when a drag is canceled or a nested book returns. */
export function restoreModalOverlay(overlay: HTMLElement | null, animate = true): void {
  if (!overlay) {
    return;
  }
  if (isMobileSheet()) {
    if (animate) {
      overlay.style.transition = 'none';
      overlay.getBoundingClientRect();
      overlay.style.transition = `background-color 180ms ${SWIPE_EASE}`;
    } else {
      overlay.style.transition = '';
    }
    overlay.style.backgroundColor = '';
    return;
  }
  if (animate) {
    overlay.style.transition = 'none';
    overlay.getBoundingClientRect();
    overlay.style.transition = `background-color ${SWIPE_BACKDROP_MS}ms ${SWIPE_EASE}`;
  } else {
    overlay.style.transition = '';
  }
  overlay.style.backgroundColor = '';
}

/** Fade the scrim out with the sheet's downward exit. */
export function fadeOutModalOverlay(overlay: HTMLElement | null): void {
  if (!overlay) {
    return;
  }
  if (isMobileSheet()) {
    overlay.style.transition = 'none';
    overlay.style.backgroundColor = 'transparent';
    return;
  }
  overlay.style.transition = 'none';
  overlay.getBoundingClientRect();
  overlay.style.transition = `background-color ${SWIPE_BACKDROP_MS}ms ${SWIPE_EASE}`;
  overlay.style.backgroundColor = 'transparent';
}
