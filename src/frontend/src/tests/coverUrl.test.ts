import { describe, expect, it } from 'vitest';

import { coverUrlWithWidth } from '../utils/coverUrl';

describe('coverUrlWithWidth', () => {
  it('appends a width to local cover proxy URLs', () => {
    expect(coverUrlWithWidth('/api/covers/hardcover_1?url=abc', 160)).toBe(
      '/api/covers/hardcover_1?url=abc&w=160',
    );
    expect(coverUrlWithWidth('/api/covers/hardcover_1', 240)).toBe('/api/covers/hardcover_1?w=240');
  });

  it('does not alter external or already-sized URLs', () => {
    expect(coverUrlWithWidth('https://example.com/cover.jpg', 160)).toBe(
      'https://example.com/cover.jpg',
    );
    expect(coverUrlWithWidth('/api/covers/x?url=abc&w=320', 160)).toBe(
      '/api/covers/x?url=abc&w=320',
    );
    expect(coverUrlWithWidth(undefined, 160)).toBeUndefined();
    expect(coverUrlWithWidth(null, 160)).toBeUndefined();
  });
});
