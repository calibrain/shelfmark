import { describe, expect, it } from 'vitest';

import {
  MIN_PRESS_MS,
  PRESS_ACTIVATION_DELAY_MS,
  PRESS_MOVE_TOLERANCE_PX,
  findPressTarget,
  getPressHoldMs,
  initPressFeedback,
  isDisabledPressTarget,
  isTrackedPointer,
  shouldTrackPress,
  type PressableTarget,
} from '../utils/pressFeedback';

const inertTarget: PressableTarget = {
  classList: { add: () => undefined, remove: () => undefined },
  matches: () => false,
  closest: () => null,
};

const makeTarget = (options: {
  disabled?: boolean;
  insideDisabled?: boolean;
  closestPressable?: PressableTarget | null;
}) => {
  const selectors: string[] = [];
  const target: PressableTarget & { selectors: string[] } = {
    selectors,
    classList: { add: () => undefined, remove: () => undefined },
    matches: (selector) => selector === ':disabled' && Boolean(options.disabled),
    closest: (selector) => {
      selectors.push(selector);
      if (selector === '[disabled], [aria-disabled="true"]') {
        return options.insideDisabled ? inertTarget : null;
      }
      return options.closestPressable ?? null;
    },
  };
  return target;
};

describe('shouldTrackPress', () => {
  it('tracks touch and pen presses', () => {
    expect(shouldTrackPress('touch')).toBe(true);
    expect(shouldTrackPress('pen')).toBe(true);
  });

  it('leaves mouse presses to CSS :active', () => {
    expect(shouldTrackPress('mouse')).toBe(false);
  });
});

describe('findPressTarget', () => {
  it('resolves the pressed control through closest()', () => {
    const control = makeTarget({});
    const eventTarget = {
      closest: (selector: string) => {
        expect(selector).toContain('button');
        expect(selector).toContain('[role="button"]');
        expect(selector).toContain('[role="tab"]');
        expect(selector).toContain('[role="option"]');
        expect(selector).toContain('[role="menuitem"]');
        expect(selector).toContain('[role="switch"]');
        expect(selector).toContain('a[href]');
        expect(selector).toContain('summary');
        expect(selector).toContain('.hover-surface');
        expect(selector).toContain('.hover-action');
        expect(selector).toContain('.hover-row');
        return control;
      },
    };
    expect(findPressTarget(eventTarget)).toBe(control);
  });

  it('returns null for targets outside any control', () => {
    expect(findPressTarget({ closest: () => null })).toBeNull();
  });

  it('returns null for values that cannot contain elements', () => {
    expect(findPressTarget(null)).toBeNull();
    expect(findPressTarget(undefined)).toBeNull();
    expect(findPressTarget('button')).toBeNull();
    expect(findPressTarget({})).toBeNull();
  });
});

describe('isDisabledPressTarget', () => {
  it('returns true for a disabled control', () => {
    expect(isDisabledPressTarget(makeTarget({ disabled: true }))).toBe(true);
  });

  it('returns true for a control inside a disabled ancestor', () => {
    expect(isDisabledPressTarget(makeTarget({ insideDisabled: true }))).toBe(true);
  });

  it('returns false for an enabled control', () => {
    expect(isDisabledPressTarget(makeTarget({}))).toBe(false);
  });
});

describe('getPressHoldMs', () => {
  it('clears immediately once the press lasted the minimum', () => {
    expect(getPressHoldMs(MIN_PRESS_MS)).toBeNull();
    expect(getPressHoldMs(MIN_PRESS_MS + 50)).toBeNull();
  });

  it('holds a quick tap for the rest of the minimum duration', () => {
    expect(getPressHoldMs(0)).toBe(MIN_PRESS_MS);
    expect(getPressHoldMs(20)).toBe(MIN_PRESS_MS - 20);
    expect(getPressHoldMs(100)).toBe(20);
  });

  it('supports a custom minimum', () => {
    expect(getPressHoldMs(30, 80)).toBe(50);
    expect(getPressHoldMs(90, 80)).toBeNull();
  });
});

describe('isTrackedPointer', () => {
  it('matches only the active pointer id', () => {
    expect(isTrackedPointer(1, 1)).toBe(true);
    expect(isTrackedPointer(2, 1)).toBe(false);
  });

  it('never matches when no pointer is active', () => {
    expect(isTrackedPointer(1, null)).toBe(false);
  });
});

const makePointerEvent = (
  pointerType: string,
  pointerId: number,
  target: unknown,
  clientX = 0,
  clientY = 0,
) => ({
  pointerType,
  pointerId,
  target,
  clientX,
  clientY,
});

const createPressableControl = (disabled = false) => {
  const classes = new Set<string>();
  const control: PressableTarget = {
    classList: {
      add: (token) => {
        classes.add(token);
      },
      remove: (token) => {
        classes.delete(token);
      },
    },
    matches: (selector) => disabled && selector === ':disabled',
    closest: (selector) => (selector === '[disabled], [aria-disabled="true"]' ? null : control),
  };
  return { control, classes };
};

const createPressHarness = () => {
  let time = 0;
  let nextHandle = 1;
  const timers = new Map<number, { at: number; run: () => void }>();
  const listeners = new Map<string, ((event: unknown) => void)[]>();
  let scrollListener: (() => void) | undefined;

  initPressFeedback({
    addDocumentListener: (type, listener) => {
      const list = listeners.get(type) ?? [];
      list.push(listener);
      listeners.set(type, list);
    },
    addScrollListener: (listener) => {
      scrollListener = listener;
    },
    schedule: (handler, timeoutMs) => {
      const handle = nextHandle++;
      timers.set(handle, { at: time + timeoutMs, run: handler });
      return handle;
    },
    cancel: (handle) => {
      timers.delete(handle);
    },
    now: () => time,
  });

  const dispatch = (type: string, event: unknown) => {
    for (const listener of listeners.get(type) ?? []) {
      listener(event);
    }
  };
  const advance = (ms: number) => {
    time += ms;
    for (const [handle, timer] of timers.entries()) {
      if (timer.at <= time) {
        timers.delete(handle);
        timer.run();
      }
    }
  };
  const scroll = () => scrollListener?.();

  return { dispatch, advance, scroll, timers };
};

describe('initPressFeedback listener sequencing', () => {
  it('adds the class on press and holds a quick tap for the minimum duration', () => {
    const harness = createPressHarness();
    const { control, classes } = createPressableControl();

    harness.dispatch('pointerdown', makePointerEvent('touch', 1, control));
    expect(classes.has('is-pressed')).toBe(false);

    harness.advance(20);
    harness.dispatch('pointerup', makePointerEvent('touch', 1, control));
    expect(classes.has('is-pressed')).toBe(true);
    expect(harness.timers.size).toBe(1);

    harness.advance(MIN_PRESS_MS - 20);
    expect(classes.has('is-pressed')).toBe(false);
  });

  it('clears immediately when the press already lasted the minimum', () => {
    const harness = createPressHarness();
    const { control, classes } = createPressableControl();

    harness.dispatch('pointerdown', makePointerEvent('pen', 4, control));
    harness.advance(MIN_PRESS_MS + 10);
    harness.dispatch('pointerup', makePointerEvent('pen', 4, control));

    expect(classes.has('is-pressed')).toBe(false);
    expect(harness.timers.size).toBe(0);
  });

  it('ignores releases and cancels from a second finger', () => {
    const harness = createPressHarness();
    const { control, classes } = createPressableControl();

    harness.dispatch('pointerdown', makePointerEvent('touch', 1, control));
    // Second finger lands outside any control: must not disturb the held press.
    harness.dispatch('pointerdown', makePointerEvent('touch', 2, { closest: () => null }));
    harness.dispatch('pointerup', makePointerEvent('touch', 2, { closest: () => null }));
    harness.dispatch('pointercancel', makePointerEvent('touch', 2, control));
    harness.advance(PRESS_ACTIVATION_DELAY_MS);

    expect(classes.has('is-pressed')).toBe(true);
    expect(harness.timers.size).toBe(0);

    harness.dispatch('pointercancel', makePointerEvent('touch', 1, control));
    expect(classes.has('is-pressed')).toBe(false);
  });

  it('keeps the held press when a second finger presses another control', () => {
    const harness = createPressHarness();
    const first = createPressableControl();
    const second = createPressableControl();

    harness.dispatch('pointerdown', makePointerEvent('touch', 1, first.control));
    harness.dispatch('pointerdown', makePointerEvent('touch', 2, second.control));
    harness.advance(PRESS_ACTIVATION_DELAY_MS);

    expect(first.classes.has('is-pressed')).toBe(true);
    expect(second.classes.has('is-pressed')).toBe(false);

    harness.dispatch('pointerup', makePointerEvent('touch', 2, second.control));
    expect(first.classes.has('is-pressed')).toBe(true);

    harness.advance(MIN_PRESS_MS + 10);
    harness.dispatch('pointerup', makePointerEvent('touch', 1, first.control));
    expect(first.classes.has('is-pressed')).toBe(false);
  });

  it('allows a new press after the held pointer releases, even while the hold timer runs', () => {
    const harness = createPressHarness();
    const first = createPressableControl();
    const second = createPressableControl();

    harness.dispatch('pointerdown', makePointerEvent('touch', 1, first.control));
    harness.advance(10);
    harness.dispatch('pointerup', makePointerEvent('touch', 1, first.control));
    expect(first.classes.has('is-pressed')).toBe(true);
    expect(harness.timers.size).toBe(1);

    harness.advance(10);
    harness.dispatch('pointerdown', makePointerEvent('touch', 2, second.control));
    expect(first.classes.has('is-pressed')).toBe(false);
    expect(second.classes.has('is-pressed')).toBe(false);
    expect(harness.timers.size).toBe(1);

    harness.advance(PRESS_ACTIVATION_DELAY_MS);
    expect(second.classes.has('is-pressed')).toBe(true);

    // The cancelled first hold timer must not clear the new press.
    harness.advance(MIN_PRESS_MS);
    expect(second.classes.has('is-pressed')).toBe(true);

    harness.dispatch('pointercancel', makePointerEvent('touch', 2, second.control));
    expect(second.classes.has('is-pressed')).toBe(false);
  });

  it('clears on scroll and ignores mouse presses', () => {
    const harness = createPressHarness();
    const { control, classes } = createPressableControl();

    harness.dispatch('pointerdown', makePointerEvent('mouse', 1, control));
    expect(classes.has('is-pressed')).toBe(false);

    harness.dispatch('pointerdown', makePointerEvent('touch', 2, control));
    harness.advance(PRESS_ACTIVATION_DELAY_MS);
    expect(classes.has('is-pressed')).toBe(true);
    harness.scroll();
    expect(classes.has('is-pressed')).toBe(false);
  });

  it('does not mark disabled controls', () => {
    const harness = createPressHarness();
    const { control, classes } = createPressableControl(true);

    harness.dispatch('pointerdown', makePointerEvent('touch', 1, control));
    harness.advance(PRESS_ACTIVATION_DELAY_MS);
    expect(classes.has('is-pressed')).toBe(false);
  });

  it('activates after the stationary delay and ignores jitter within tolerance', () => {
    const harness = createPressHarness();
    const { control, classes } = createPressableControl();

    harness.dispatch('pointerdown', makePointerEvent('touch', 1, control));
    harness.dispatch(
      'pointermove',
      makePointerEvent('touch', 1, control, PRESS_MOVE_TOLERANCE_PX / 2, 0),
    );
    harness.advance(PRESS_ACTIVATION_DELAY_MS - 1);
    expect(classes.has('is-pressed')).toBe(false);
    harness.advance(1);
    expect(classes.has('is-pressed')).toBe(true);
  });

  it('never flashes pressed when a swipe moves past the tolerance before activation', () => {
    const harness = createPressHarness();
    const { control, classes } = createPressableControl();

    harness.dispatch('pointerdown', makePointerEvent('touch', 1, control));
    harness.advance(20);
    harness.dispatch(
      'pointermove',
      makePointerEvent('touch', 1, control, PRESS_MOVE_TOLERANCE_PX + 1, 0),
    );
    harness.advance(PRESS_ACTIVATION_DELAY_MS + MIN_PRESS_MS);
    expect(classes.has('is-pressed')).toBe(false);

    harness.dispatch(
      'pointerup',
      makePointerEvent('touch', 1, control, PRESS_MOVE_TOLERANCE_PX + 1, 0),
    );
    expect(classes.has('is-pressed')).toBe(false);
    expect(harness.timers.size).toBe(0);
  });

  it('clears an already active press when the finger swipes away', () => {
    const harness = createPressHarness();
    const { control, classes } = createPressableControl();

    harness.dispatch('pointerdown', makePointerEvent('touch', 1, control));
    harness.advance(PRESS_ACTIVATION_DELAY_MS);
    expect(classes.has('is-pressed')).toBe(true);
    harness.dispatch('pointermove', makePointerEvent('touch', 1, control, 0, 16));
    expect(classes.has('is-pressed')).toBe(false);
  });

  it('ignores pointer movement from another finger', () => {
    const harness = createPressHarness();
    const { control, classes } = createPressableControl();

    harness.dispatch('pointerdown', makePointerEvent('touch', 1, control));
    harness.advance(PRESS_ACTIVATION_DELAY_MS);
    harness.dispatch('pointermove', makePointerEvent('touch', 2, control, 80, 80));
    expect(classes.has('is-pressed')).toBe(true);
  });

  it('still flashes a quick tap lifted before the activation delay', () => {
    const harness = createPressHarness();
    const { control, classes } = createPressableControl();

    harness.dispatch('pointerdown', makePointerEvent('touch', 1, control));
    harness.advance(30);
    harness.dispatch('pointerup', makePointerEvent('touch', 1, control));
    expect(classes.has('is-pressed')).toBe(true);
    expect(harness.timers.size).toBe(1);
    harness.advance(MIN_PRESS_MS - 30);
    expect(classes.has('is-pressed')).toBe(false);
  });
});
