import { describe, expect, it } from 'vitest';

import { lockBodyScroll } from '../hooks/useBodyScrollLock';

describe('lockBodyScroll', () => {
  it('restores the original overflow after a single lock', () => {
    const style = { overflow: 'auto' };
    const release = lockBodyScroll(style);
    expect(style.overflow).toBe('hidden');
    release();
    expect(style.overflow).toBe('auto');
  });

  it('keeps the page locked until the last stacked modal closes', () => {
    const style = { overflow: '' };
    const releaseFirst = lockBodyScroll(style);
    const releaseSecond = lockBodyScroll(style);

    releaseFirst();
    expect(style.overflow).toBe('hidden');

    releaseSecond();
    expect(style.overflow).toBe('');
  });

  it('ignores a second release of the same lock', () => {
    const style = { overflow: '' };
    const releaseFirst = lockBodyScroll(style);
    const releaseSecond = lockBodyScroll(style);

    releaseFirst();
    releaseFirst();
    expect(style.overflow).toBe('hidden');

    releaseSecond();
    expect(style.overflow).toBe('');
  });
});
