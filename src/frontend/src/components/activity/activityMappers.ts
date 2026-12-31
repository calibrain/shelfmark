import type { Book, RequestRecord, StatusData } from '../../types';
import { getDownloadsCount } from '../../types';
import { STATUS_LABELS, isActiveDownloadStatus } from './activityStyles.js';
import { buildTimingText, parseBackendTimestamp } from './activityTiming';
import type { ActivityItem, FormatPill, ActivityVisualStatus } from './activityTypes';

export type DownloadStatusKey = Extract<
  keyof StatusData,
  'queued' | 'resolving' | 'locating' | 'downloading' | 'complete' | 'error' | 'cancelled'
>;

const toText = (value: unknown, fallback: string): string => {
  if (typeof value === 'string' && value.trim()) {
    return value.trim();
  }
  return fallback;
};

const toOptionalText = (value: unknown): string | undefined => {
  if (typeof value === 'string' && value.trim()) {
    return value.trim();
  }
  return undefined;
};

const toNumber = (value: unknown, fallback = 0): number => {
  if (typeof value === 'number' && Number.isFinite(value)) {
    return value;
  }
  return fallback;
};

const toEpochMillis = (value: unknown): number => {
  const parsed = toNumber(value, 0);
  if (parsed <= 0) {
    return 0;
  }
  // Queue `added_time` values are epoch seconds; request/history timestamps are ms.
  // Normalize to ms so sorting is consistent across merged activity items.
  if (parsed >= 1_000_000_000 && parsed < 1_000_000_000_000) {
    return parsed * 1000;
  }
  return parsed;
};

const toSourceLabel = (value: unknown): string | undefined => {
  const text = toOptionalText(value);
  if (!text) {
    return undefined;
  }
  return text
    .split('_')
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join(' ');
};

const joinMetaParts = (parts: Array<string | undefined>): string => {
  return parts.filter((part): part is string => Boolean(part && part.trim())).join(' · ');
};

const statusKeyToVisualStatus = (statusKey: DownloadStatusKey): ActivityVisualStatus => {
  if (statusKey === 'queued') return 'queued';
  if (statusKey === 'resolving') return 'resolving';
  if (statusKey === 'locating') return 'locating';
  if (statusKey === 'downloading') return 'downloading';
  if (statusKey === 'complete') return 'complete';
  if (statusKey === 'error') return 'error';
  return 'cancelled';
};

const getDownloadProgress = (
  status: ActivityVisualStatus,
  bookProgress: unknown,
): number | undefined => {
  if (status === 'queued') return 5;
  if (status === 'resolving') return 20;
  if (status === 'locating') return 90;
  if (status === 'downloading') {
    const progress =
      typeof bookProgress === 'number' ? Math.max(0, Math.min(100, bookProgress)) : 0;
    return Math.max(0, Math.min(100, 20 + progress * 0.8));
  }
  return undefined;
};

// Fork: audio file formats, to colour a pill when the content type is not given.
const AUDIO_FILE_FORMATS = new Set([
  'mp3',
  'm4b',
  'm4a',
  'aac',
  'flac',
  'ogg',
  'opus',
  'wav',
  'aax',
]);

const formatKind = (
  contentType: string | undefined,
  fileFormat: string | undefined,
): FormatPill['kind'] | undefined => {
  const type = contentType?.toLowerCase();
  if (type?.includes('audio')) return 'audiobook';
  if (type) return 'ebook';
  const format = fileFormat?.toLowerCase();
  if (!format) return undefined;
  return AUDIO_FILE_FORMATS.has(format) ? 'audiobook' : 'ebook';
};

const buildFormatPill = (
  contentType: string | undefined,
  fileFormat: string | undefined,
): FormatPill | undefined => {
  const kind = formatKind(contentType, fileFormat);
  if (!kind) return undefined;
  const label = fileFormat?.toUpperCase() || (kind === 'audiobook' ? 'Audiobook' : 'Ebook');
  return { label, kind };
};

const coverIdentityFromPreview = (
  preview: string | undefined,
): { provider: string; providerId: string } | undefined => {
  if (!preview) {
    return undefined;
  }
  const marker = '/api/covers/';
  const markerIndex = preview.indexOf(marker);
  if (markerIndex === -1) {
    return undefined;
  }
  const cacheId = preview.slice(markerIndex + marker.length).split('?', 1)[0];
  const separator = cacheId.indexOf('_');
  if (separator <= 0 || separator === cacheId.length - 1) {
    return undefined;
  }
  return {
    provider: cacheId.slice(0, separator),
    providerId: cacheId.slice(separator + 1),
  };
};

/** A download from the status payload as a card item, with its format pill and timing text. */
export const downloadToActivityItem = (book: Book, statusKey: DownloadStatusKey): ActivityItem => {
  const visualStatus = statusKeyToVisualStatus(statusKey);
  const requestId =
    typeof book.request_id === 'number' && Number.isFinite(book.request_id) && book.request_id > 0
      ? Math.trunc(book.request_id)
      : undefined;
  const downloadsCount = getDownloadsCount(book);
  const downloadsText =
    downloadsCount != null ? `${downloadsCount.toLocaleString()} downloads` : undefined;
  const formatPill = buildFormatPill(
    toOptionalText(book.content_type),
    toOptionalText(book.format),
  );
  // Fork: a finished download says how long it took and how long ago it ended.
  const timingText =
    statusKey === 'complete' || statusKey === 'error' || statusKey === 'cancelled'
      ? buildTimingText({
          startedMs: toEpochMillis(book.added_time),
          finishedMs: toEpochMillis(book.finished_at),
          showDuration: statusKey === 'complete',
        })
      : undefined;
  const metaLine = joinMetaParts([
    formatPill ? undefined : toOptionalText(book.format)?.toUpperCase(),
    toOptionalText(book.size),
    toOptionalText(book.source_display_name) || toSourceLabel(book.source),
    downloadsText,
    toOptionalText(book.username),
    timingText,
  ]);
  const progress = getDownloadProgress(visualStatus, book.progress);
  const statusDetail = toOptionalText(book.status_message);
  const downloadRetryAvailable = book.retry_available === true;
  const explicitProvider = toOptionalText(book.provider);
  const explicitProviderId = toOptionalText(book.provider_id);
  const detailsIdentity =
    explicitProvider && explicitProviderId
      ? { provider: explicitProvider, providerId: explicitProviderId }
      : coverIdentityFromPreview(toOptionalText(book.preview));

  return {
    id: book.id,
    kind: 'download',
    visualStatus,
    title: toText(book.title, 'Unknown title'),
    author: toText(book.author, 'Unknown author'),
    preview: toOptionalText(book.preview),
    metaLine,
    formatPill,
    reattached: book.reattached === true ? true : undefined,
    statusLabel: STATUS_LABELS[visualStatus],
    statusDetail,
    progress,
    progressAnimated: isActiveDownloadStatus(visualStatus),
    timestamp: toEpochMillis(book.added_time),
    username: toOptionalText(book.username),
    downloadBookId: book.id,
    detailsProvider: detailsIdentity?.provider,
    detailsProviderId: detailsIdentity?.providerId,
    downloadRetryAvailable,
    downloadPath: toOptionalText(book.download_path),
    sizeRaw: toOptionalText(book.size),
    downloads: downloadsCount ?? undefined,
    requestId,
  };
};

const parseRecordData = (
  value: Record<string, unknown> | null | undefined,
): Record<string, unknown> => value ?? {};

const requestStatusToVisualStatus = (status: RequestRecord['status']): ActivityVisualStatus => {
  if (status === 'pending') return 'pending';
  if (status === 'fulfilled') return 'fulfilled';
  if (status === 'rejected') return 'rejected';
  return 'cancelled';
};

const buildRequestMetaLine = (
  record: RequestRecord,
  _bookData: Record<string, unknown>,
  releaseData: Record<string, unknown>,
  viewerRole: 'user' | 'admin',
): string => {
  // Fork: a request that has been delivered says how long ago. The migration backfills this
  // stamp from SQLite's zone-free UTC created_at, so it is parsed as UTC, not local time.
  const deliveredMs = parseBackendTimestamp(record.delivery_updated_at);
  const delivered =
    record.status === 'fulfilled' && record.delivery_state === 'complete' && deliveredMs > 0
      ? buildTimingText({ finishedMs: deliveredMs, showDuration: false, agoPrefix: 'delivered' })
      : undefined;

  if (record.request_level === 'book') {
    // Fork: the card shows the format as a coloured pill, so the line only names the requester.
    const username = viewerRole === 'admin' ? toOptionalText(record.username) : undefined;
    return joinMetaParts([username, delivered]);
  }

  // Fork: the release format is shown as the card's pill.
  const size = toOptionalText(releaseData.size);
  const source = toSourceLabel(releaseData.source || record.source_hint);
  const username = viewerRole === 'admin' ? toOptionalText(record.username) : undefined;

  const line = joinMetaParts([size, source, username, delivered]);
  return line || joinMetaParts(['Release request', username, delivered]);
};

export const requestToActivityItem = (
  record: RequestRecord,
  viewerRole: 'user' | 'admin',
): ActivityItem => {
  const visualStatus = requestStatusToVisualStatus(record.status);
  const bookData = parseRecordData(record.book_data);
  const releaseData = parseRecordData(record.release_data);

  const timestamp = Number.isFinite(Date.parse(record.created_at))
    ? Date.parse(record.created_at)
    : 0;

  return {
    id: `request-${record.id}`,
    kind: 'request',
    visualStatus,
    title: toText(bookData.title ?? releaseData.title, 'Unknown title'),
    author: toText(bookData.author ?? releaseData.author, 'Unknown author'),
    preview: toOptionalText(bookData.preview) || toOptionalText(releaseData.preview),
    metaLine: buildRequestMetaLine(record, bookData, releaseData, viewerRole),
    formatPill: buildFormatPill(
      toOptionalText(record.content_type || bookData.content_type),
      record.request_level === 'release' ? toOptionalText(releaseData.format) : undefined,
    ),
    statusLabel: STATUS_LABELS[visualStatus],
    adminNote: toOptionalText(record.admin_note),
    timestamp,
    username: toOptionalText(record.username),
    requestId: record.id,
    detailsProvider: toOptionalText(bookData.provider) || toOptionalText(releaseData.provider),
    detailsProviderId:
      toOptionalText(bookData.provider_id) || toOptionalText(releaseData.provider_id),
    requestLevel: record.request_level,
    requestNote: toOptionalText(record.note),
    requestRecord: record,
  };
};

/** The id of the download a fulfilled request item was delivered through, if listed. */
export const linkedDownloadIdForRequest = (
  item: ActivityItem,
  latestDownloadIdByRequestId: Map<number, string>,
): string | null => {
  if (item.kind !== 'request' || item.visualStatus !== 'fulfilled') {
    return null;
  }

  const sourceId = item.requestRecord?.release_data?.source_id;
  if (typeof sourceId === 'string' && sourceId.trim()) {
    return sourceId.trim();
  }

  // Non-admins don't receive the release's source_id (#1418), so their request is
  // matched to the download queued for it instead.
  if (typeof item.requestId !== 'number') {
    return null;
  }
  return latestDownloadIdByRequestId.get(item.requestId) ?? null;
};
