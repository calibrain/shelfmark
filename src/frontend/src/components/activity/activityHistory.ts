import type { ActivityHistoryItem } from '../../services/api';
import type { ActivityItem } from './activityTypes.js';

export interface HistoryWindow {
  rows: ActivityHistoryItem[];
  hasMore: boolean;
  offset: number;
}

export const appendUniqueHistoryRows = (
  current: ActivityHistoryItem[],
  incoming: ActivityHistoryItem[],
): ActivityHistoryItem[] => {
  const seen = new Set(current.map((row) => row.id));
  const next = [...current];
  for (const row of incoming) {
    if (!row || seen.has(row.id)) {
      continue;
    }
    seen.add(row.id);
    next.push(row);
  }
  return next;
};

export const collectHistoryWindow = async (
  limit: number,
  fetchPage: (limit: number, offset: number) => Promise<ActivityHistoryItem[] | null | undefined>,
  isCancelled: () => boolean,
  maxPageLimit: number,
): Promise<HistoryWindow | null> => {
  const target = Math.max(0, limit);
  const collected: ActivityHistoryItem[] = [];
  const seen = new Set<string>();
  let offset = 0;
  let hasMore = false;

  const fetchNextPage = async (): Promise<boolean> => {
    if (collected.length >= target) {
      return true;
    }
    const pageLimit = Math.min(maxPageLimit, target - collected.length);
    const rawPage = await fetchPage(pageLimit, offset);
    if (isCancelled()) {
      return false;
    }
    const normalized = Array.isArray(rawPage) ? rawPage : [];
    const rawCount = normalized.length;
    offset += rawCount;
    for (const row of normalized) {
      if (!row || seen.has(row.id)) {
        continue;
      }
      seen.add(row.id);
      collected.push(row);
    }
    if (rawCount < pageLimit) {
      hasMore = false;
      return true;
    }
    if (collected.length >= target) {
      hasMore = true;
      return true;
    }
    return fetchNextPage();
  };

  const completed = await fetchNextPage();
  return completed ? { rows: collected, hasMore, offset } : null;
};

export const dedupeHistoryItems = (items: ActivityItem[]): ActivityItem[] => {
  const requestIdsWithDownloadRows = new Set<number>();

  items.forEach((item) => {
    if (item.kind === 'download' && typeof item.requestId === 'number') {
      requestIdsWithDownloadRows.add(item.requestId);
    }
  });

  if (!requestIdsWithDownloadRows.size) {
    return items;
  }

  return items.filter((item) => {
    if (item.kind !== 'request' || typeof item.requestId !== 'number') {
      return true;
    }
    if (!requestIdsWithDownloadRows.has(item.requestId)) {
      return true;
    }

    const requestStatus = item.requestRecord?.status;
    return requestStatus !== 'fulfilled' && item.visualStatus !== 'fulfilled';
  });
};
