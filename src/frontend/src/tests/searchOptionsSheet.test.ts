import { describe, it, expect } from 'vitest';

import { resolveSheetClose } from '../utils/searchOptionsSheet';

describe('resolveSheetClose', () => {
  it('animates the exit by default', () => {
    expect(resolveSheetClose({ isClosing: false, reducedMotion: false })).toBe('animate');
  });

  it('ignores a second close request while already closing', () => {
    expect(resolveSheetClose({ isClosing: true, reducedMotion: false })).toBe('ignore');
    expect(resolveSheetClose({ isClosing: true, reducedMotion: true })).toBe('ignore');
  });

  it('ignores close requests while a nested floating panel is open', () => {
    expect(
      resolveSheetClose({ isClosing: false, reducedMotion: false, floatingPanelOpen: true }),
    ).toBe('ignore');
    expect(
      resolveSheetClose({ isClosing: false, reducedMotion: true, floatingPanelOpen: true }),
    ).toBe('ignore');
  });

  it('closes immediately under prefers-reduced-motion', () => {
    expect(resolveSheetClose({ isClosing: false, reducedMotion: true })).toBe('close-now');
  });
});
