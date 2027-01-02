import type { Book, LibraryOwnership } from '../types';
import { isRecord } from './objectHelpers';

export const isLibraryFormatMissing = (
  book: Pick<Book, 'library'> | null | undefined,
  contentType: 'ebook' | 'audiobook',
): boolean => {
  const library = book?.library;
  if (!library) return false;
  const value = library[contentType];
  return value === null;
};

const LIBRARY_FORMATS = ['ebook', 'audiobook'] as const;

const sameLibraryOwnership = (
  first?: LibraryOwnership | null,
  second?: LibraryOwnership | null,
): boolean => {
  if (!first && !second) return true;
  if (!first || !second) return false;
  return LIBRARY_FORMATS.every(
    (format) =>
      Object.hasOwn(first, format) === Object.hasOwn(second, format) &&
      (first[format] ?? null) === (second[format] ?? null),
  );
};

const parseLibraryOwnershipValue = (value: unknown): 'owned' | 'collection' | null | undefined => {
  if (value === null) return null;
  if (value === 'owned' || value === 'collection') return value;
  return undefined;
};

export const parseLibraryOwnershipUpdates = (
  books: Book[],
  rawOwnership: unknown,
): Map<string, LibraryOwnership | null> => {
  const updates = new Map<string, LibraryOwnership | null>();
  if (!Array.isArray(rawOwnership)) return updates;
  rawOwnership.forEach((raw, index) => {
    const book = books[index];
    if (!book) return;
    if (raw === null) {
      updates.set(book.id, null);
      return;
    }
    if (!isRecord(raw)) return;
    const ownership: LibraryOwnership = {};
    for (const format of LIBRARY_FORMATS) {
      if (!(format in raw)) continue;
      const value = parseLibraryOwnershipValue(raw[format]);
      if (value === undefined) continue;
      ownership[format] = value;
    }
    updates.set(book.id, ownership);
  });
  return updates;
};

export const applyLibraryRemovalTracking = (
  book: Book | null,
  update: LibraryOwnership | null | undefined,
  keys: Set<string>,
): Set<string> | null => {
  if (!book?.library || update === undefined) return null;
  const nextLibrary = update ?? undefined;
  if (!nextLibrary) return null;

  let next: Set<string> | null = null;
  for (const format of LIBRARY_FORMATS) {
    const key = `${book.id}:${format}`;
    const before = book.library[format];
    const after = nextLibrary[format];
    if (before != null && after === null) {
      if (!keys.has(key)) {
        next ??= new Set(keys);
        next.add(key);
      }
    } else if (after != null && keys.has(key)) {
      next ??= new Set(keys);
      next.delete(key);
    }
  }
  return next;
};

export const applyLibraryOwnershipUpdate = (
  book: Book | null,
  updates: Map<string, LibraryOwnership | null>,
): Book | null => {
  if (!book || !updates.has(book.id)) return book;
  const library = updates.get(book.id) ?? undefined;
  if (sameLibraryOwnership(book.library, library)) return book;
  return { ...book, library };
};

export const applyLibraryOwnershipUpdates = (
  books: Book[],
  updates: Map<string, LibraryOwnership | null>,
): Book[] => {
  let changed = false;
  const next = books.map((book) => {
    const updated = applyLibraryOwnershipUpdate(book, updates);
    if (updated !== book) changed = true;
    return updated ?? book;
  });
  return changed ? next : books;
};
