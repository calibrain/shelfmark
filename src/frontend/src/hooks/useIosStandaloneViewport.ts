import { useMountEffect } from './useMountEffect';

const EDITABLE_SELECTOR = 'input, textarea, select, [contenteditable="true"]';
const SCROLLABLE_SELECTOR =
  '[data-app-scroll-container], [class*="overflow-y-auto"], [class*="overflow-auto"], [class*="overflow-y-scroll"]';
const STUCK_GAP_PX = 4;
const HEAL_DELAY_MS = 160;

function isStandaloneWebApp(): boolean {
  return (
    document.documentElement.classList.contains('ios-standalone') ||
    window.matchMedia('(display-mode: standalone), (display-mode: fullscreen)').matches
  );
}

function currentViewportHeight(): number {
  const visualHeight = window.visualViewport?.height;
  const innerHeight = window.innerHeight;
  return visualHeight === undefined ? innerHeight : Math.min(innerHeight, Math.round(visualHeight));
}

function measuredHeight(): number {
  return Math.max(
    window.innerHeight,
    currentViewportHeight(),
    document.documentElement.clientHeight,
  );
}

/**
 * iOS Home Screen web apps can keep the layout viewport short after the software
 * keyboard closes (for example after searching and navigating back). Toggling the
 * display of the full-height root forces WebKit to re-measure and restore the viewport.
 */
export function useIosStandaloneViewport(): void {
  useMountEffect(() => {
    if (typeof window === 'undefined' || !isStandaloneWebApp()) {
      return undefined;
    }

    let tallestHeight = measuredHeight();
    let lastWidth = window.innerWidth;
    let timer: number | undefined;

    const isEditing = (): boolean => {
      const active = document.activeElement;
      return active instanceof HTMLElement && active.matches(EDITABLE_SELECTOR);
    };

    const trackHeight = (): void => {
      const height = measuredHeight();
      if (height > tallestHeight) {
        tallestHeight = height;
      }
    };

    const resetForWidthChange = (): boolean => {
      if (window.innerWidth === lastWidth) {
        return false;
      }
      // Rotation changes the viewport width and legitimately changes the height; do not
      // mistake landscape height for a stuck portrait viewport.
      lastWidth = window.innerWidth;
      tallestHeight = measuredHeight();
      if (timer !== undefined) {
        window.clearTimeout(timer);
        timer = undefined;
      }
      return true;
    };

    const heal = (): void => {
      if (resetForWidthChange()) {
        return;
      }
      trackHeight();
      const height = currentViewportHeight();
      if (tallestHeight - height <= STUCK_GAP_PX || isEditing()) {
        return;
      }
      const root = document.getElementById('root');
      if (!root) {
        return;
      }
      const scrollPositions: Array<{ element: HTMLElement; top: number }> = [];
      root.querySelectorAll(SCROLLABLE_SELECTOR).forEach((element) => {
        if (element instanceof HTMLElement && element.scrollTop > 0) {
          scrollPositions.push({ element, top: element.scrollTop });
        }
      });
      const pageScroll = window.scrollY;
      root.style.display = 'none';
      // Synchronous reflow: flip the full-height root off and on without painting.
      root.getBoundingClientRect();
      root.style.display = '';
      scrollPositions.forEach(({ element, top }) => {
        element.scrollTop = top;
      });
      window.scrollTo(0, pageScroll);
    };

    const scheduleHeal = (): void => {
      if (resetForWidthChange()) {
        return;
      }
      if (timer !== undefined) {
        window.clearTimeout(timer);
      }
      timer = window.setTimeout(() => {
        timer = undefined;
        heal();
      }, HEAL_DELAY_MS);
    };

    const handleResize = (): void => {
      if (resetForWidthChange()) {
        return;
      }
      trackHeight();
      scheduleHeal();
    };

    const handleFocusOut = (event: FocusEvent): void => {
      const target = event.target;
      if (target instanceof HTMLElement && target.matches(EDITABLE_SELECTOR)) {
        scheduleHeal();
      }
    };

    window.addEventListener('resize', handleResize);
    window.visualViewport?.addEventListener('resize', handleResize);
    document.addEventListener('focusout', handleFocusOut, true);

    // Let an installed app finish its initial full-height growth before listening
    // for a stuck keyboard-shrunk viewport.
    const initialHeightTimer = window.setTimeout(trackHeight, 1200);

    return () => {
      if (timer !== undefined) {
        window.clearTimeout(timer);
      }
      window.clearTimeout(initialHeightTimer);
      window.removeEventListener('resize', handleResize);
      window.visualViewport?.removeEventListener('resize', handleResize);
      document.removeEventListener('focusout', handleFocusOut, true);
    };
  });
}
