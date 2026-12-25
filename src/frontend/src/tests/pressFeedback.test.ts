import { describe, expect, it } from 'vitest';

import {
  MIN_PRESS_MS,
  findPressTarget,
  getPressHoldMs,
  isDisabledPressTarget,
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
