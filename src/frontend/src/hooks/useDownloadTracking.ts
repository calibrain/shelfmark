import { useState, useCallback } from 'react';

import { STATUS_LABELS } from '../components/activity/activityStyles';
import type { StatusData, ButtonStateInfo } from '../types';
import { activeStatusText } from '../utils/downloadStatusText';
import { addFailedRelease, failedDownloadButtonState } from '../utils/failedDownloadButton';

const BOOK_RELEASE_MAP_STORAGE_KEY = 'shelfmark-book-release-map-v1';

const loadBookReleaseMap = (): Record<string, string[]> => {
  try {
    if (typeof window === 'undefined') {
      return {};
    }
    const raw = window.localStorage.getItem(BOOK_RELEASE_MAP_STORAGE_KEY);
    if (!raw) {
      return {};
    }
    const parsed: unknown = JSON.parse(raw);
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
      return {};
    }
    const map: Record<string, string[]> = {};
    for (const [bookId, releaseIds] of Object.entries(parsed)) {
      if (!Array.isArray(releaseIds)) {
        continue;
      }
      const validIds = releaseIds.filter(
        (id): id is string => typeof id === 'string' && id.length > 0,
      );
      if (validIds.length > 0) {
        map[bookId] = validIds;
      }
    }
    return map;
  } catch {
    return {};
  }
};

const saveBookReleaseMap = (map: Record<string, string[]>): void => {
  try {
    if (typeof window === 'undefined') {
      return;
    }
    if (Object.keys(map).length === 0) {
      window.localStorage.removeItem(BOOK_RELEASE_MAP_STORAGE_KEY);
      return;
    }
    window.localStorage.setItem(BOOK_RELEASE_MAP_STORAGE_KEY, JSON.stringify(map));
  } catch {
    // Storage can be unavailable in private mode; tracking still works for this session.
  }
};

interface UseDownloadTrackingReturn {
  bookToReleaseMap: Record<string, string[]>;
  sessionCompletedBookIds: Set<string>;
  trackRelease: (bookId: string, releaseId: string) => void;
  markBookCompleted: (bookId: string) => void;
  clearTracking: () => void;
  getButtonState: (bookId: string) => ButtonStateInfo;
  getUniversalButtonState: (bookId: string) => ButtonStateInfo;
}

/**
 * Download button state for books and releases, from the queue status and this session's picks.
 *
 * In universal mode a book's button follows the releases downloaded for it, so the hook keeps
 * which releases belong to which book and which books finished during this session.
 */
export function useDownloadTracking(currentStatus: StatusData): UseDownloadTrackingReturn {
  // Track mapping of metadata book IDs to release source IDs for universal mode.
  // Persist it so a page refresh keeps showing active/completed download states for
  // books whose download was started from this browser.
  const [bookToReleaseMap, setBookToReleaseMap] =
    useState<Record<string, string[]>>(loadBookReleaseMap);
  // Session-only tracking of completed book IDs (survives clearCompleted, resets on refresh)
  const [sessionCompletedBookIds, setSessionCompletedBookIds] = useState(new Set<string>());

  const trackRelease = useCallback((bookId: string, releaseId: string) => {
    setBookToReleaseMap((prev) => {
      const releaseIds = prev[bookId] || [];
      if (releaseIds.includes(releaseId)) {
        return prev;
      }
      const next = { ...prev, [bookId]: [...releaseIds, releaseId] };
      saveBookReleaseMap(next);
      return next;
    });
  }, []);

  const markBookCompleted = useCallback((bookId: string) => {
    setSessionCompletedBookIds((prev) => new Set([...prev, bookId]));
  }, []);

  const clearTracking = useCallback(() => {
    setBookToReleaseMap({});
    saveBookReleaseMap({});
    setSessionCompletedBookIds(new Set());
  }, []);

  // Get button state for a book in direct mode
  const getButtonState = useCallback(
    (bookId: string): ButtonStateInfo => {
      if (currentStatus.error && currentStatus.error[bookId]) {
        return failedDownloadButtonState(currentStatus.error[bookId]);
      }
      if (currentStatus.complete && currentStatus.complete[bookId]) {
        return { text: 'Downloaded', state: 'complete' };
      }
      if (currentStatus.downloading && currentStatus.downloading[bookId]) {
        const book = currentStatus.downloading[bookId];
        return {
          text: activeStatusText(book.status_message, STATUS_LABELS.downloading),
          state: 'downloading',
          progress: book.progress,
        };
      }
      if (currentStatus.locating && currentStatus.locating[bookId]) {
        const book = currentStatus.locating[bookId];
        return {
          text: activeStatusText(book.status_message, STATUS_LABELS.locating),
          state: 'locating',
        };
      }
      if (currentStatus.resolving && currentStatus.resolving[bookId]) {
        const book = currentStatus.resolving[bookId];
        return {
          text: activeStatusText(book.status_message, STATUS_LABELS.resolving),
          state: 'resolving',
        };
      }
      if (currentStatus.queued && currentStatus.queued[bookId]) {
        const book = currentStatus.queued[bookId];
        return {
          text: activeStatusText(book.status_message, STATUS_LABELS.queued),
          state: 'queued',
        };
      }
      return { text: 'Download', state: 'download' };
    },
    [currentStatus],
  );

  /**
   * The button for a metadata book in universal mode, from every release tracked for it. An
   * active download wins, then a finished one, then a failure that can be retried, then any
   * other failure.
   */
  const getUniversalButtonState = useCallback(
    (bookId: string): ButtonStateInfo => {
      const releaseIds = bookToReleaseMap[bookId] || [];

      // No releases downloaded yet - check session state
      if (releaseIds.length === 0) {
        if (sessionCompletedBookIds.has(bookId)) {
          return { text: 'Downloaded', state: 'complete' };
        }
        return { text: 'Get', state: 'download' };
      }

      // Check each release ID and find the most relevant state
      let bestState: ButtonStateInfo = { text: 'Get', state: 'download' };
      let foundActiveState = false;

      for (const releaseId of releaseIds) {
        if (currentStatus.downloading && currentStatus.downloading[releaseId]) {
          const downloadingBook = currentStatus.downloading[releaseId];
          return {
            text: activeStatusText(downloadingBook.status_message, STATUS_LABELS.downloading),
            state: 'downloading',
            progress: downloadingBook.progress,
          };
        }

        if (currentStatus.locating && currentStatus.locating[releaseId]) {
          const locatingBook = currentStatus.locating[releaseId];
          return {
            text: activeStatusText(locatingBook.status_message, STATUS_LABELS.locating),
            state: 'locating',
          };
        }

        if (currentStatus.resolving && currentStatus.resolving[releaseId]) {
          const resolvingBook = currentStatus.resolving[releaseId];
          return {
            text: activeStatusText(resolvingBook.status_message, STATUS_LABELS.resolving),
            state: 'resolving',
          };
        }

        if (currentStatus.queued && currentStatus.queued[releaseId]) {
          const queuedBook = currentStatus.queued[releaseId];
          return {
            text: activeStatusText(queuedBook.status_message, STATUS_LABELS.queued),
            state: 'queued',
          };
        }

        if (!foundActiveState) {
          if (currentStatus.complete && currentStatus.complete[releaseId]) {
            bestState = { text: 'Downloaded', state: 'complete' };
            foundActiveState = true;
          } else if (currentStatus.error && currentStatus.error[releaseId]) {
            bestState = addFailedRelease(bestState, currentStatus.error[releaseId]);
          }
        }
      }

      // Check session tracking if no state found
      if (bestState.state === 'download' && sessionCompletedBookIds.has(bookId)) {
        return { text: 'Downloaded', state: 'complete' };
      }

      return bestState;
    },
    [currentStatus, bookToReleaseMap, sessionCompletedBookIds],
  );

  return {
    bookToReleaseMap,
    sessionCompletedBookIds,
    trackRelease,
    markBookCompleted,
    clearTracking,
    getButtonState,
    getUniversalButtonState,
  };
}
