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

/** Only the pointer that started the current press may release or cancel it. */
export const isTrackedPointer = (
  pointerId: number,
  activePointerId: number | null,
): boolean => activePointerId !== null && pointerId === activePointerId;

interface PointerEventLike {
  pointerType: string;
  pointerId: number;
  target: unknown;
}

const readPointerEvent = (event: unknown): PointerEventLike | null => {
  if (typeof event !== 'object' || event === null) {
    return null;
  }
  if (!('pointerType' in event) || !('pointerId' in event)) {
    return null;
  }
  const { pointerType, pointerId } = event;
  if (typeof pointerType !== 'string' || typeof pointerId !== 'number') {
    return null;
  }
  return { pointerType, pointerId, target: 'target' in event ? event.target : null };
};

/** Injectable environment so the listener sequencing can be unit-tested without a DOM. */
export interface PressFeedbackDeps {
  addDocumentListener?: (
    type: 'pointerdown' | 'pointerup' | 'pointercancel',
    listener: (event: unknown) => void,
    capture: boolean,
  ) => void;
  addScrollListener?: (listener: () => void) => void;
  schedule?: (handler: () => void, timeoutMs: number) => number;
  cancel?: (handle: number) => void;
  now?: () => number;
}

export function initPressFeedback(deps: PressFeedbackDeps = {}): void {
  const addDocumentListener: NonNullable<PressFeedbackDeps['addDocumentListener']> =
    deps.addDocumentListener ??
    ((type, listener, capture) => {
      document.addEventListener(
        type,
        (event) => {
          listener(event);
        },
        capture,
      );
    });
  const addScrollListener: NonNullable<PressFeedbackDeps['addScrollListener']> =
    deps.addScrollListener ??
    ((listener) => {
      window.addEventListener('scroll', listener, true);
    });
  const schedule: NonNullable<PressFeedbackDeps['schedule']> =
    deps.schedule ?? ((handler, timeoutMs) => window.setTimeout(handler, timeoutMs));
  const cancel: NonNullable<PressFeedbackDeps['cancel']> =
    deps.cancel ??
    ((handle) => {
      window.clearTimeout(handle);
    });
  const now: NonNullable<PressFeedbackDeps['now']> = deps.now ?? (() => performance.now());

  let pressed: PressableTarget | null = null;
  let pressStartedAt = 0;
  let activePointerId: number | null = null;
  let releaseTimer: number | undefined;

  const clear = () => {
    if (releaseTimer !== undefined) {
      cancel(releaseTimer);
      releaseTimer = undefined;
    }
    if (pressed) {
      pressed.classList.remove(PRESS_CLASS);
      pressed = null;
    }
    activePointerId = null;
  };

  addDocumentListener(
    'pointerdown',
    (raw) => {
      const event = readPointerEvent(raw);
      if (!event || !shouldTrackPress(event.pointerType)) {
        return;
      }
      const target = findPressTarget(event.target);
      if (!target || isDisabledPressTarget(target)) {
        return;
      }
      // Another finger still holding its control keeps ownership of the feedback;
      // a new press may start once that pointer has released (even while the
      // minimum-hold timer is still pending).
      if (pressed && activePointerId !== null) {
        return;
      }
      clear();
      target.classList.add(PRESS_CLASS);
      pressed = target;
      activePointerId = event.pointerId;
      pressStartedAt = now();
    },
    true,
  );

  addDocumentListener(
    'pointerup',
    (raw) => {
      const event = readPointerEvent(raw);
      if (!event || !shouldTrackPress(event.pointerType) || !pressed) {
        return;
      }
      // A second finger lifting elsewhere must not shorten the held press.
      if (!isTrackedPointer(event.pointerId, activePointerId)) {
        return;
      }
      activePointerId = null;
      const holdMs = getPressHoldMs(now() - pressStartedAt);
      if (holdMs === null) {
        clear();
        return;
      }
      releaseTimer = schedule(clear, holdMs);
    },
    true,
  );

  addDocumentListener(
    'pointercancel',
    (raw) => {
      const event = readPointerEvent(raw);
      if (!event || !isTrackedPointer(event.pointerId, activePointerId)) {
        return;
      }
      clear();
    },
    true,
  );

  // Finger dragged into a scroll: cancel the press like a native button would.
  addScrollListener(clear);
}
