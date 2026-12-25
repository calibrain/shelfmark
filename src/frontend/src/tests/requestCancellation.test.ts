import { describe, it, expect, vi, afterEach, beforeEach } from 'vitest';

import { getReleases, getReleaseSources, isTimeoutError } from '../services/api';

const searchWith = (signal: AbortSignal) =>
  getReleases(
    'openlibrary',
    'OL1W',
    'prowlarr',
    undefined,
    undefined,
    undefined,
    undefined,
    undefined,
    undefined,
    undefined,
    signal,
  );

describe('request cancellation', () => {
  beforeEach(() => {
    // A server that never answers: the request only ends when its signal aborts.
    vi.stubGlobal(
      'fetch',
      vi.fn(
        (_url: string, init: RequestInit) =>
          new Promise((_resolve, reject) => {
            const fail = () => reject(new DOMException('Aborted', 'AbortError'));
            if (init.signal?.aborted) {
              fail();
            } else {
              init.signal?.addEventListener('abort', fail);
            }
          }),
      ),
    );
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it('cancels a running search without calling it a timeout', async () => {
    const caller = new AbortController();
    const search = searchWith(caller.signal).catch((error: unknown) => error);

    caller.abort();
    const error = await search;

    expect(error).toMatchObject({ name: 'AbortError' });
    expect(isTimeoutError(error)).toBe(false);
  });

  it('does not run a search that was cancelled beforehand', async () => {
    await expect(searchWith(AbortSignal.abort())).rejects.toMatchObject({ name: 'AbortError' });
  });

  it('still reports its own timeout as one', async () => {
    vi.useFakeTimers();
    const request = getReleaseSources().catch((error: unknown) => error);

    await vi.advanceTimersByTimeAsync(30_000);

    expect(isTimeoutError(await request)).toBe(true);
  });
});
