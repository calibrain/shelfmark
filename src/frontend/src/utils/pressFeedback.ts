// Press feedback for touch screens.
//
// CSS :active is unreliable on iOS Safari: the system only paints it under specific
// conditions, and a quick tap is over before a frame shows it. Instead, replicate the
// native "button pressed" behaviour used by React/mobile apps (framer-motion whileTap,
// Radix data-state, etc.): drive a class from pointer events and hold it for a minimum
// duration so every tap shows the feedback.
//
// Desktop is untouched: mouse presses already get :active, and hover gets :hover.
// The class is only added on pointerdown on the control itself, so dragging a finger
// across buttons never highlights anything that was not pressed.

const PRESS_CLASS = 'is-pressed';
const PRESS_SELECTOR =
  'button, [role="button"], a[href], summary, .hover-surface, .hover-action, .hover-row';
export const MIN_PRESS_MS = 120;

/** Minimal element surface needed to mark a control as pressed (keeps this testable). */
export interface PressableTarget {
  classList: { add(token: string): void; remove(token: string): void };
  matches(selector: string): boolean;
  closest(selector: string): PressableTarget | null;
}

const hasClosest = (value: unknown): value is Pick<PressableTarget, 'closest'> =>
  typeof value === 'object' &&
  value !== null &&
  'closest' in value &&
  typeof value.closest === 'function';

/** Mouse presses already get `:active` from CSS; only touch/pen need the pressed class. */
export const shouldTrackPress = (pointerType: string): boolean => pointerType !== 'mouse';

/** Resolves the pressable control for an event target, or null when there is none. */
export const findPressTarget = (candidate: unknown): PressableTarget | null =>
  hasClosest(candidate) ? candidate.closest(PRESS_SELECTOR) : null;

/** Disabled controls never show press feedback. */
export const isDisabledPressTarget = (target: PressableTarget): boolean =>
  target.matches(':disabled') || target.closest('[disabled], [aria-disabled="true"]') !== null;

/** How long the press class must stay after release; null means clear immediately. */
export const getPressHoldMs = (elapsedMs: number, minimumMs = MIN_PRESS_MS): number | null =>
  elapsedMs >= minimumMs ? null : Math.max(0, minimumMs - elapsedMs);

export function initPressFeedback(): void {
  let pressed: PressableTarget | null = null;
  let pressStartedAt = 0;
  let releaseTimer: number | undefined;

  const clear = () => {
    if (releaseTimer !== undefined) {
      window.clearTimeout(releaseTimer);
      releaseTimer = undefined;
    }
    if (pressed) {
      pressed.classList.remove(PRESS_CLASS);
      pressed = null;
    }
  };

  document.addEventListener(
    'pointerdown',
    (event) => {
      if (!shouldTrackPress(event.pointerType)) {
        return;
      }
      const target = findPressTarget(event.target);
      if (!target || isDisabledPressTarget(target)) {
        return;
      }
      clear();
      target.classList.add(PRESS_CLASS);
      pressed = target;
      pressStartedAt = performance.now();
    },
    true,
  );

  document.addEventListener(
    'pointerup',
    (event) => {
      if (!shouldTrackPress(event.pointerType) || !pressed) {
        return;
      }
      const holdMs = getPressHoldMs(performance.now() - pressStartedAt);
      if (holdMs === null) {
        clear();
        return;
      }
      releaseTimer = window.setTimeout(clear, holdMs);
    },
    true,
  );

  document.addEventListener('pointercancel', clear, true);
  // Finger dragged into a scroll: cancel the press like a native button would.
  window.addEventListener('scroll', clear, true);
}
