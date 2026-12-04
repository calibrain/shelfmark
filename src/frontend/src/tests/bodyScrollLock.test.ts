import { beforeEach, describe, expect, it, vi } from 'vitest';

const cleanups: Array<() => void> = [];

vi.mock('react', () => ({
  useEffect: (effect: () => undefined | (() => void)) => {
    const cleanup = effect();
    if (typeof cleanup === 'function') {
      cleanups.push(cleanup);
    }
  },
}));

const style = { overflow: '' };

Object.defineProperty(globalThis, 'document', {
  configurable: true,
  value: { body: { style } },
});

const { useBodyScrollLock } = await import('../hooks/useBodyScrollLock');

describe('useBodyScrollLock', () => {
  beforeEach(() => {
    while (cleanups.length > 0) {
      cleanups.pop()?.();
    }
    style.overflow = '';
  });

  it('keeps body scroll locked across stacked modals and restores overflow once all close', () => {
    useBodyScrollLock(true);
    expect(style.overflow).toBe('hidden');

    useBodyScrollLock(true);
    expect(style.overflow).toBe('hidden');

    // Outer modal closes while inner modal is still open
    cleanups[0]?.();
    expect(style.overflow).toBe('hidden');

    // Inner modal closes last
    cleanups[1]?.();
    expect(style.overflow).toBe('');
  });

  it('restores a pre-existing overflow value and ignores repeated cleanup calls', () => {
    style.overflow = 'clip';

    useBodyScrollLock(true);
    useBodyScrollLock(true);

    cleanups[0]?.();
    cleanups[0]?.();
    expect(style.overflow).toBe('hidden');

    cleanups[1]?.();
    expect(style.overflow).toBe('clip');
  });

  it('does not touch body overflow when unlocked', () => {
    style.overflow = 'auto';
    useBodyScrollLock(false);
    expect(style.overflow).toBe('auto');
    expect(cleanups).toHaveLength(0);
  });
});
