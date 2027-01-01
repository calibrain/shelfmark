import { afterEach, describe, expect, it, vi } from 'vitest';

import { searchMetadata } from '../services/api';

const jsonResponse = (body: unknown): Response =>
  new Response(JSON.stringify(body), {
    status: 200,
    headers: { 'Content-Type': 'application/json' },
  });

const book = (id: number, title: string) => ({
  provider: 'hardcover',
  provider_id: String(id),
  title,
  authors: ['George R. R. Martin'],
  series_name: 'A Song of Ice and Fire',
  series_count: 6,
});

describe('searchMetadata extras', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('maps series extras separately from the primary books', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(() =>
        Promise.resolve(
          jsonResponse({
            books: [book(1, 'A Game of Thrones')],
            extras: [book(2, 'The World of Ice and Fire')],
            editions: [book(3, 'A Game of Thrones, Part.1: The Lords of Winterfell')],
            provider: 'hardcover',
            query: '',
            page: 1,
            total_found: 1,
            has_more: false,
          }),
        ),
      ),
    );

    const result = await searchMetadata(
      '',
      40,
      'series_order',
      { series: 'id:981' },
      1,
      'ebook',
      'hardcover',
    );

    expect(result.books.map((item) => item.title)).toEqual(['A Game of Thrones']);
    expect(result.extras?.map((item) => item.title)).toEqual(['The World of Ice and Fire']);
    expect(result.editions?.map((item) => item.title)).toEqual([
      'A Game of Thrones, Part.1: The Lords of Winterfell',
    ]);
    expect(result.totalFound).toBe(1);
  });

  it('returns an empty extras list when none are supplied', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(() =>
        Promise.resolve(
          jsonResponse({
            books: [book(1, 'A Game of Thrones')],
            provider: 'hardcover',
            query: '',
            page: 1,
            total_found: 1,
            has_more: false,
          }),
        ),
      ),
    );

    const result = await searchMetadata('', 40, 'series_order', { series: 'id:981' });

    expect(result.extras).toEqual([]);
    expect(result.editions).toEqual([]);
  });
});
