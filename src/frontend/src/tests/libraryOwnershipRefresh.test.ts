import { describe, expect, it } from 'vitest';

import type { Book, LibraryOwnership } from '../types';
import {
  applyLibraryOwnershipUpdate,
  applyLibraryOwnershipUpdates,
  applyLibraryRemovalTracking,
  isLibraryFormatMissing,
  parseLibraryOwnershipUpdates,
} from '../utils/libraryOwnershipRefresh';

const book = (id: string, library?: LibraryOwnership): Book => ({
  id,
  title: `Book ${id}`,
  author: 'Author',
  library,
});

describe('libraryOwnershipRefresh', () => {
  it('applies matching ownership updates and removes a deleted match', () => {
    const books = [
      book('a', { ebook: 'owned', audiobook: null }),
      book('b', { audiobook: 'collection' }),
      book('c'),
    ];
    const updates = new Map<string, LibraryOwnership | null>([
      ['a', { ebook: null, audiobook: null }],
      ['b', null],
    ]);

    const next = applyLibraryOwnershipUpdates(books, updates);

    expect(next[0]?.library).toEqual({ ebook: null, audiobook: null });
    expect(next[1]?.library).toBeUndefined();
    expect(next[2]).toBe(books[2]);
  });

  it('keeps the same array and book references when nothing changed', () => {
    const books = [book('a', { audiobook: 'owned' })];
    const updates = new Map<string, LibraryOwnership | null>([
      ['a', { audiobook: 'owned', ebook: null }],
    ]);

    expect(applyLibraryOwnershipUpdates(books, updates)).not.toBe(books);

    const same = new Map<string, LibraryOwnership | null>([['a', { audiobook: 'owned' }]]);
    expect(applyLibraryOwnershipUpdates(books, same)).toBe(books);
  });

  it('records a format that stopped being tracked instead of treating it as missing', () => {
    const original = book('a', { audiobook: null, ebook: 'owned' });
    const next = applyLibraryOwnershipUpdate(original, new Map([['a', { ebook: 'owned' }]]));

    expect(next?.library).toEqual({ ebook: 'owned' });
    expect(isLibraryFormatMissing(next, 'audiobook')).toBe(false);
  });

  it('treats only an explicit null format as missing from the library', () => {
    expect(isLibraryFormatMissing(undefined, 'audiobook')).toBe(false);
    expect(isLibraryFormatMissing(book('a'), 'audiobook')).toBe(false);
    expect(isLibraryFormatMissing(book('a', { audiobook: 'owned' }), 'audiobook')).toBe(false);
    expect(isLibraryFormatMissing(book('a', { ebook: 'owned' }), 'audiobook')).toBe(false);
    expect(isLibraryFormatMissing(book('a', { audiobook: null }), 'audiobook')).toBe(true);
  });

  it('preserves unknown values as unknown instead of treating them as missing', () => {
    const updates = parseLibraryOwnershipUpdates(
      [book('a', { ebook: null }), book('b'), book('c')],
      [{ ebook: null, audiobook: 'pending' }, { ebook: 'owned', audiobook: 'collection' }, 'bad'],
    );

    expect(updates.get('a')).toEqual({ ebook: null });
    expect(updates.get('b')).toEqual({ ebook: 'owned', audiobook: 'collection' });
    expect(updates.has('c')).toBe(false);
    expect(isLibraryFormatMissing({ library: updates.get('a') ?? undefined }, 'audiobook')).toBe(
      false,
    );
  });

  it('tracks a format removed from the library and clears the marker when it returns', () => {
    const owned = book('a', { audiobook: 'owned', ebook: null });
    const removed = applyLibraryRemovalTracking(owned, { audiobook: null, ebook: null }, new Set());
    expect(removed?.has('a:audiobook')).toBe(true);

    const restored = applyLibraryRemovalTracking(
      owned,
      { audiobook: 'collection', ebook: null },
      removed ?? new Set(),
    );
    expect(restored?.has('a:audiobook')).toBe(false);

    expect(
      applyLibraryRemovalTracking(book('b', { audiobook: null }), { audiobook: null }, new Set()),
    ).toBeNull();
  });

  it('leaves books without an update untouched', () => {
    const original = book('a', { ebook: 'owned' });

    expect(applyLibraryOwnershipUpdate(original, new Map([['other', null]]))).toBe(original);
  });
});
