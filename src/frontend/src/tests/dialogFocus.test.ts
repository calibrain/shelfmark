import { describe, expect, it } from 'vitest';

import { tabTarget } from '../utils/dialogFocus';

const dialog = 'dialog';
const controls = ['refresh', 'close', 'request'];

describe('tabTarget', () => {
  it('lets the browser move between controls inside the dialog', () => {
    expect(tabTarget(controls, 'refresh', dialog, false)).toBeNull();
    expect(tabTarget(controls, 'close', dialog, true)).toBeNull();
  });

  it('wraps Tab from the last control to the first', () => {
    expect(tabTarget(controls, 'request', dialog, false)).toBe('refresh');
  });

  it('wraps Shift+Tab from the first control to the last', () => {
    expect(tabTarget(controls, 'refresh', dialog, true)).toBe('request');
  });

  it('wraps Shift+Tab from the dialog itself, where focus starts, to the last control', () => {
    expect(tabTarget(controls, dialog, dialog, true)).toBe('request');
  });

  it('lets Tab leave the dialog itself for its first control', () => {
    expect(tabTarget(controls, dialog, dialog, false)).toBeNull();
  });

  it('keeps focus on the dialog when it has nothing to tab to', () => {
    expect(tabTarget([], dialog, dialog, false)).toBe(dialog);
    expect(tabTarget([], dialog, dialog, true)).toBe(dialog);
  });

  it('pulls focus back in from outside the dialog', () => {
    expect(tabTarget(controls, null, dialog, false)).toBeNull();
  });
});
