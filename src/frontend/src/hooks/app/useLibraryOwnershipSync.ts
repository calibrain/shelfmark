import { useCallback, useRef, useState } from 'react';
import type { Dispatch, SetStateAction } from 'react';

import { refreshLibraryOwnership } from '../../services/api';
import type { Book } from '../../types';
import {
  applyLibraryOwnershipUpdate,
  applyLibraryOwnershipUpdates,
  applyLibraryRemovalTracking,
} from '../../utils/libraryOwnershipRefresh';
import { useDependencyEffect } from '../useMountEffect';

const OWNERSHIP_POLL_MS = 20000;
// Audiobookshelf's watcher can take a few seconds after Shelfmark marks a download complete;
// check at these delays so the new badge appears without a manual page refresh.
const DOWNLOAD_REFRESH_DELAYS_MS = [0, 2500, 6000, 12000, 20000, 30000];

interface UseLibraryOwnershipSyncOptions {
  books: Book[];
  enabled: boolean;
  setBooks: Dispatch<SetStateAction<Book[]>>;
  setSelectedBook: Dispatch<SetStateAction<Book | null>>;
  setReleaseBook: Dispatch<SetStateAction<Book | null>>;
}

interface UseLibraryOwnershipSyncReturn {
  requestRefresh: () => void;
  removedLibraryKeys: Set<string>;
}

const canRefresh = (book: Book): boolean =>
  Boolean(book.provider && book.provider_id && book.title && book.library !== undefined);

/**
 * Keeps the library-ownership badges on current results, Info and Releases current while
 * the page stays open. Polls at a low rate and bursts after a download completes.
 */
export const useLibraryOwnershipSync = ({
  books,
  enabled,
  setBooks,
  setSelectedBook,
  setReleaseBook,
}: UseLibraryOwnershipSyncOptions): UseLibraryOwnershipSyncReturn => {
  const booksRef = useRef(books);
  const enabledRef = useRef(enabled);
  const requestSeqRef = useRef(0);
  const inFlightRef = useRef(false);
  const timersRef = useRef<number[]>([]);
  const [removedLibraryKeys, setRemovedLibraryKeys] = useState<Set<string>>(new Set());

  useDependencyEffect(() => {
    booksRef.current = books;
    enabledRef.current = enabled;
  }, [books, enabled]);

  const refresh = useCallback(async () => {
    if (!enabledRef.current || document.hidden || inFlightRef.current) return;
    const snapshot = booksRef.current.filter(canRefresh);
    if (snapshot.length === 0) return;

    const requestSeq = ++requestSeqRef.current;
    inFlightRef.current = true;
    try {
      const updates = await refreshLibraryOwnership(snapshot);
      if (requestSeq !== requestSeqRef.current) return;
      setRemovedLibraryKeys((current) => {
        let next = current;
        for (const book of snapshot) {
          const update = updates.get(book.id);
          if (update === undefined) continue;
          const updated = applyLibraryRemovalTracking(book, update, next);
          if (updated) next = updated;
        }
        return next;
      });
      setBooks((previous) => applyLibraryOwnershipUpdates(previous, updates));
      setSelectedBook((previous) => applyLibraryOwnershipUpdate(previous, updates));
      setReleaseBook((previous) => applyLibraryOwnershipUpdate(previous, updates));
    } catch (error) {
      console.debug('Library ownership refresh failed', error);
    } finally {
      if (requestSeq === requestSeqRef.current) {
        inFlightRef.current = false;
      }
    }
  }, [setBooks, setReleaseBook, setSelectedBook]);

  const requestRefresh = useCallback(() => {
    timersRef.current.forEach((timer) => window.clearTimeout(timer));
    timersRef.current = [];
    if (!enabledRef.current) return;
    timersRef.current = DOWNLOAD_REFRESH_DELAYS_MS.map((delay) =>
      window.setTimeout(() => {
        void refresh();
      }, delay),
    );
  }, [refresh]);

  useDependencyEffect(() => {
    if (!enabled) return undefined;
    const interval = window.setInterval(() => {
      void refresh();
    }, OWNERSHIP_POLL_MS);
    const handleVisibilityChange = () => {
      if (!document.hidden) void refresh();
    };
    document.addEventListener('visibilitychange', handleVisibilityChange);
    return () => {
      window.clearInterval(interval);
      document.removeEventListener('visibilitychange', handleVisibilityChange);
      timersRef.current.forEach((timer) => window.clearTimeout(timer));
      timersRef.current = [];
      requestSeqRef.current += 1;
      inFlightRef.current = false;
    };
  }, [enabled, refresh]);

  return { requestRefresh, removedLibraryKeys };
};
