import type { Book, LibraryOwnership } from '../types';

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
