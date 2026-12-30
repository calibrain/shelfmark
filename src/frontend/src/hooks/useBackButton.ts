import { useLatestCallback } from './useLatestCallback';
import { useDependencyEffect } from './useMountEffect';

interface BackEntry {
  id: symbol;
  priority: number;
  order: number;
  handler: () => void;
}

const HISTORY_STATE_KEY = '__shelfmarkOverlayBack';
const entries: BackEntry[] = [];
let nextOrder = 0;
let sentinelActive = false;
let sentinelUrl: string | null = null;
let popstateBound = false;
let pendingDrops = 0;
let pendingDropRestoreUrls: string[] = [];
let pendingDropResetTimer: number | null = null;
interface SavedOverlayScroll {
  x: number;
  y: number;
  containers: { el: HTMLElement; top: number; left: number }[];
}
let savedOverlayScroll: SavedOverlayScroll | null = null;

const captureOverlayScroll = (): void => {
  if (typeof window === 'undefined' || typeof document === 'undefined') {
    return;
  }
  savedOverlayScroll = {
    x: window.scrollX,
    y: window.scrollY,
    containers: Array.from(
      document.querySelectorAll<HTMLElement>('[data-app-scroll-container]'),
    ).map((el) => ({ el, top: el.scrollTop, left: el.scrollLeft })),
  };
};

const restoreOverlayScroll = (): void => {
  if (!savedOverlayScroll || typeof window === 'undefined') {
    return;
  }
  const snapshot = savedOverlayScroll;
  const apply = (): void => {
    window.scrollTo(snapshot.x, snapshot.y);
    for (const { el, top, left } of snapshot.containers) {
      if (el.isConnected) {
        el.scrollTop = top;
        el.scrollLeft = left;
      }
    }
  };
  apply();
  // Chrome/Safari apply their own history scroll restoration just after popstate.
  // Re-assert the overlay-origin position on the next frame and once more after it settles.
  window.requestAnimationFrame(apply);
  window.setTimeout(apply, 80);
};

/** Topmost overlay: higher priority first, then the most recently opened. */
const getTopEntry = (): BackEntry | undefined => {
  let top: BackEntry | undefined;
  for (const entry of entries) {
    if (!top || entry.priority > top.priority) {
      top = entry;
      continue;
    }
    if (entry.priority === top.priority && entry.order > top.order) {
      top = entry;
    }
  }
  return top;
};

const isRecord = (value: unknown): value is Record<string, unknown> =>
  Boolean(value) && typeof value === 'object' && !Array.isArray(value);

export function recordOverlayBackUrl(url: string): void {
  if (sentinelActive) {
    sentinelUrl = url;
  }
}

const pushSentinel = (): void => {
  if (sentinelActive || typeof window === 'undefined' || pendingDrops > 0) {
    return;
  }
  const current: unknown = window.history.state;
  if (isRecord(current) && current[HISTORY_STATE_KEY] === true) {
    sentinelActive = true;
    sentinelUrl = window.location.href;
    return;
  }
  const base = isRecord(current) ? current : {};
  const state: Record<string, unknown> = { ...base, [HISTORY_STATE_KEY]: true };
  try {
    window.history.pushState(state, '', window.location.href);
    sentinelActive = true;
    sentinelUrl = window.location.href;
  } catch {
    // History may be unavailable or rate-limited; overlays still close from their own controls.
  }
};

const armPendingDropReset = (): void => {
  if (pendingDropResetTimer !== null) {
    window.clearTimeout(pendingDropResetTimer);
  }
  pendingDropResetTimer = window.setTimeout(() => {
    pendingDropResetTimer = null;
    pendingDrops = 0;
    pendingDropRestoreUrls = [];
  }, 600);
};

const dropUnusedSentinel = (): void => {
  if (entries.length > 0 || !sentinelActive) {
    return;
  }
  sentinelActive = false;
  pendingDrops += 1;
  pendingDropRestoreUrls.push(window.location.href);
  armPendingDropReset();
  try {
    window.history.back();
  } catch {
    pendingDrops = Math.max(0, pendingDrops - 1);
    pendingDropRestoreUrls.pop();
    // Ignore history failures; the next Back simply leaves the page.
  }
};

export function consumeOverlayBackSentinelForNavigation(): void {
  // Explicit navigation such as Home/logo must not run dropUnusedSentinel's
  // history.back(), which would navigate to the previous search page.
  if (!sentinelActive || typeof window === 'undefined') {
    return;
  }
  sentinelActive = false;
  sentinelUrl = null;
  savedOverlayScroll = null;
  const current: unknown = window.history.state;
  if (!isRecord(current) || !(HISTORY_STATE_KEY in current)) {
    return;
  }
  const next: Record<string, unknown> = { ...current };
  delete next[HISTORY_STATE_KEY];
  try {
    window.history.replaceState(
      Object.keys(next).length > 0 ? next : null,
      '',
      window.location.href,
    );
  } catch {
    // The route is still reset by app state even if history state cannot be rewritten.
  }
}

const handlePopState = (): void => {
  // A pop we triggered to remove an unused sentinel must never close a newly opened
  // overlay if the user re-opened something before that popstate arrived.
  if (pendingDrops > 0) {
    pendingDrops -= 1;
    const restoreUrl = pendingDropRestoreUrls.shift();
    if (restoreUrl) {
      try {
        window.history.replaceState(window.history.state, '', restoreUrl);
      } catch {
        // Ignore history failures; the overlay is already closed in app state.
      }
    }
    restoreOverlayScroll();
    if (pendingDrops === 0) {
      if (pendingDropResetTimer !== null) {
        window.clearTimeout(pendingDropResetTimer);
        pendingDropResetTimer = null;
      }
      if (entries.length > 0) {
        pushSentinel();
      }
    }
    return;
  }
  if (!sentinelActive) {
    // Ordinary app navigation.
    return;
  }
  sentinelActive = false;
  const preservedUrl = sentinelUrl;
  sentinelUrl = null;
  if (preservedUrl && preservedUrl !== window.location.href) {
    try {
      window.history.replaceState(window.history.state, '', preservedUrl);
    } catch {
      // Leave the URL as the browser restored it if history state cannot be rewritten.
    }
  }
  const top = getTopEntry();
  top?.handler();
  // Browser history restoration would jump the results page to an older scroll offset
  // while the overlay stays mounted; keep the position the overlay was opened from.
  restoreOverlayScroll();
  // Re-arm immediately if any overlay remains registered, so a rapid second Back cannot
  // escape the app before React's effect cleanup runs.
  if (entries.length > 0) {
    pushSentinel();
  }
};

const bindPopState = (): void => {
  if (popstateBound || typeof window === 'undefined') {
    return;
  }
  window.addEventListener('popstate', handlePopState);
  popstateBound = true;
};

/**
 * Makes the browser/device Back button close an open overlay instead of leaving the app.
 *
 * One sentinel history entry covers every open overlay. Priority matches visual stacking
 * (higher wins), then the most recently opened overlay. Closing the last overlay from the
 * UI removes the sentinel so the next Back resumes normal browser navigation.
 */
export function useBackButtonHandler(
  enabled: boolean,
  priority: number,
  handler: () => void,
): void {
  const latestHandler = useLatestCallback(handler);

  useDependencyEffect(() => {
    if (!enabled) {
      return undefined;
    }
    bindPopState();
    const entry: BackEntry = {
      id: Symbol('overlay-back'),
      priority,
      order: ++nextOrder,
      handler: () => latestHandler(),
    };
    entries.push(entry);
    captureOverlayScroll();
    if (entries.length === 1) {
      pushSentinel();
    }

    return () => {
      const index = entries.indexOf(entry);
      if (index >= 0) {
        entries.splice(index, 1);
      }
      dropUnusedSentinel();
    };
  }, [enabled, priority, latestHandler]);
}
