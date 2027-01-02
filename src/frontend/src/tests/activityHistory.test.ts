import { describe, it, expect } from 'vitest';

import {
  appendUniqueHistoryRows,
  collectHistoryWindow,
  dedupeHistoryItems,
} from '../components/activity/activityHistory';
import type { ActivityItem } from '../components/activity/activityTypes';
import type { ActivityHistoryItem } from '../services/api';

const makeHistoryRow = (id: string): ActivityHistoryItem => ({
  id,
  user_id: 7,
  item_type: 'download',
  item_key: `download:${id}`,
  dismissed_at: '2026-02-13T12:00:00Z',
  snapshot: null,
  origin: null,
  final_status: 'complete',
  terminal_at: null,
  request_id: null,
  source_id: null,
});

describe('appendUniqueHistoryRows', () => {
  it('deduplicates overlapping pages while preserving order', () => {
    const current = [makeHistoryRow('a'), makeHistoryRow('b')];

    const next = appendUniqueHistoryRows(current, [
      makeHistoryRow('b'),
      makeHistoryRow('c'),
      makeHistoryRow('a'),
      makeHistoryRow('d'),
    ]);

    expect(next.map((row) => row.id)).toEqual(['a', 'b', 'c', 'd']);
  });
});

describe('collectHistoryWindow', () => {
  it('deduplicates overlapping pages and refills the requested window', async () => {
    const pages: Record<number, ActivityHistoryItem[]> = {
      0: [makeHistoryRow('1'), makeHistoryRow('2'), makeHistoryRow('3')],
      3: [makeHistoryRow('3'), makeHistoryRow('4')],
      5: [makeHistoryRow('5')],
    };
    const calls: Array<[number, number]> = [];

    const window = await collectHistoryWindow(
      5,
      async (limit, offset) => {
        calls.push([limit, offset]);
        return (pages[offset] ?? []).slice(0, limit);
      },
      () => false,
      3,
    );

    expect(window).not.toBeNull();
    expect(window?.rows.map((row) => row.id)).toEqual(['1', '2', '3', '4', '5']);
    expect(window?.hasMore).toBe(true);
    expect(window?.offset).toBe(6);
    expect(calls).toEqual([
      [3, 0],
      [2, 3],
      [1, 5],
    ]);
  });

  it('reports no more rows when a page is short', async () => {
    const window = await collectHistoryWindow(
      5,
      async () => [makeHistoryRow('1'), makeHistoryRow('2')],
      () => false,
      5,
    );

    expect(window?.rows.map((row) => row.id)).toEqual(['1', '2']);
    expect(window?.hasMore).toBe(false);
    expect(window?.offset).toBe(2);
  });

  it('returns null when the request is cancelled', async () => {
    const window = await collectHistoryWindow(
      5,
      async () => [makeHistoryRow('1')],
      () => true,
      5,
    );

    expect(window).toBeNull();
  });
});

const makeRequestItem = (overrides: Partial<ActivityItem> = {}): ActivityItem => ({
  id: 'request-42',
  kind: 'request',
  visualStatus: 'fulfilled',
  title: 'Request Title',
  author: 'Request Author',
  metaLine: 'Release request',
  statusLabel: 'Approved',
  timestamp: 1,
  requestId: 42,
  requestLevel: 'release',
  requestRecord: {
    id: 42,
    user_id: 7,
    status: 'fulfilled',
    source_hint: 'prowlarr',
    content_type: 'ebook',
    request_level: 'release',
    policy_mode: 'request_release',
    book_data: { title: 'Request Title', author: 'Request Author' },
    release_data: { source: 'prowlarr', source_id: 'release-42' },
    note: null,
    admin_note: null,
    reviewed_by: null,
    reviewed_at: null,
    created_at: '2026-02-13T12:00:00Z',
    updated_at: '2026-02-13T12:00:00Z',
    username: 'alice',
  },
  ...overrides,
});

const makeDownloadItem = (overrides: Partial<ActivityItem> = {}): ActivityItem => ({
  id: 'download-42',
  kind: 'download',
  visualStatus: 'complete',
  title: 'Request Title',
  author: 'Request Author',
  metaLine: 'EPUB · 2 MB · Prowlarr',
  statusLabel: 'Complete',
  timestamp: 2,
  downloadBookId: 'download-42',
  requestId: 42,
  ...overrides,
});

describe('dedupeHistoryItems', () => {
  it('keeps release-level request history rows when they are not duplicated by a download row', () => {
    const rejectedRequest = makeRequestItem({
      id: 'request-7',
      visualStatus: 'rejected',
      statusLabel: 'Rejected',
      requestId: 7,
      requestRecord: {
        ...(() => {
          const baseRequestRecord = makeRequestItem().requestRecord;
          if (!baseRequestRecord) {
            throw new Error('Expected a request record');
          }
          return baseRequestRecord;
        })(),
        id: 7,
        status: 'rejected',
        release_data: { source: 'prowlarr', source_id: 'release-7' },
      },
    });

    const items = dedupeHistoryItems([rejectedRequest]);

    expect(items).toEqual([rejectedRequest]);
  });

  it('drops fulfilled request history rows when a linked download row is present', () => {
    const requestItem = makeRequestItem();
    const downloadItem = makeDownloadItem();

    const items = dedupeHistoryItems([requestItem, downloadItem]);

    expect(items).toEqual([downloadItem]);
  });

  it('keeps fulfilled request history rows when no linked download row exists', () => {
    const requestItem = makeRequestItem();

    const items = dedupeHistoryItems([requestItem]);

    expect(items).toEqual([requestItem]);
  });
});
