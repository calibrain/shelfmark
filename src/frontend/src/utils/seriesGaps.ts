import type {
  SeriesGapFormat,
  SeriesGapRequestItem,
  SeriesGapRequestResult,
  SeriesGapSeries,
  SeriesGapStatus,
  SeriesGapVolume,
} from '../services/api';
import type { Book } from '../types';

export type SeriesGapSelection = Record<string, SeriesGapRequestItem>;

export const selectionKey = (item: SeriesGapRequestItem): string =>
  `${item.series_id}:${item.content_type}:${item.provider_id}`;

export const volumeItem = (
  series: SeriesGapSeries,
  volume: SeriesGapVolume,
  format: SeriesGapFormat,
): SeriesGapRequestItem | null => {
  if (!series.hardcover) {
    return null;
  }
  return { series_id: series.hardcover.id, provider_id: volume.provider_id, content_type: format };
};

const SERIES_GAP_FORMATS: SeriesGapFormat[] = ['ebook', 'audiobook'];

const isCollected = (series: SeriesGapSeries, format: SeriesGapFormat): boolean =>
  series.formats[format]?.collected === true;

/** Every missing (volume, format) pair for one format, in series order. */
export const missingItemsForFormat = (
  series: SeriesGapSeries,
  format: SeriesGapFormat,
): SeriesGapRequestItem[] => {
  const items: SeriesGapRequestItem[] = [];
  series.volumes.forEach((volume) => {
    if (volume.statuses[format] !== 'missing') {
      return;
    }
    const item = volumeItem(series, volume, format);
    if (item) {
      items.push(item);
    }
  });
  return items;
};

/**
 * Every missing (volume, format) pair in the formats the series is collected in. A format
 * the library holds nothing of for the series is picked on its own (see
 * `missingItemsForFormat`), so "select all" does not queue a whole series by surprise.
 */
export const missingItems = (series: SeriesGapSeries): SeriesGapRequestItem[] => {
  const collected = SERIES_GAP_FORMATS.filter((format) => isCollected(series, format));
  return series.volumes.flatMap((volume) =>
    collected.flatMap((format) => {
      const item =
        volume.statuses[format] === 'missing' ? volumeItem(series, volume, format) : null;
      return item ? [item] : [];
    }),
  );
};

/** A volume missing in any format is a gap, collected or not. */
export const seriesHasGaps = (series: SeriesGapSeries): boolean =>
  Object.values(series.formats).some((summary) => summary.missing > 0);

export const withItems = (
  selection: SeriesGapSelection,
  items: SeriesGapRequestItem[],
  selected: boolean,
): SeriesGapSelection => {
  const next = { ...selection };
  items.forEach((item) => {
    const key = selectionKey(item);
    if (selected) {
      next[key] = item;
    } else {
      delete next[key];
    }
  });
  return next;
};

export const toggleItem = (
  selection: SeriesGapSelection,
  item: SeriesGapRequestItem,
): SeriesGapSelection => withItems(selection, [item], !(selectionKey(item) in selection));

/** A series as the results list names it: a Hardcover id and a name to show. */
export interface BrowsedSeries {
  id: number;
  name: string;
}

/**
 * The one series the listed books belong to, or null when they span several (or none), so
 * "request this series" is only offered on a real series view. Books without a series are
 * ignored; the id has to be a Hardcover series number.
 */
export const browsedSeries = (
  books: ReadonlyArray<Pick<Book, 'series_id' | 'series_name'>>,
): BrowsedSeries | null => {
  const ids = new Set<string>();
  let name: string | null = null;
  books.forEach((book) => {
    if (!book.series_id) {
      return;
    }
    ids.add(book.series_id);
    name = name ?? book.series_name ?? null;
  });
  if (ids.size !== 1) {
    return null;
  }
  const id = Number([...ids][0]);
  if (!Number.isInteger(id) || id < 1) {
    return null;
  }
  return { id, name: name ?? `Series ${id}` };
};

/**
 * What each status is called. In the series-gap report a volume is "Missing" from a collection
 * the library holds. When requesting a series nothing is collected, and the word must not
 * suggest the sources lack the book (they are only searched once it is requested), so it says
 * what is known: no library has it.
 */
export const statusLabels = (singleSeries: boolean): Record<SeriesGapStatus, string> =>
  singleSeries
    ? {
        owned: 'In library',
        collection: 'In a collection',
        requested: 'Requested',
        missing: 'Not in library',
      }
    : {
        owned: 'Owned',
        collection: 'In a collection',
        requested: 'Requested',
        missing: 'Missing',
      };

const MIN_BOOKS_FOR_LEADING_SERIES = 2;

/**
 * The series most of the listed books belong to, for a search that is not a series view
 * (general, title, combined...): its results usually carry their series, and a search for a
 * series by name mostly returns that series. At least two listed books must share it, so a
 * search that happens to list unrelated books offers nothing; a tie goes to the series
 * listed first. Books without a series, or with an id that is not a Hardcover number, count
 * for nothing.
 */
export const leadingSeries = (
  books: ReadonlyArray<Pick<Book, 'series_id' | 'series_name'>>,
): BrowsedSeries | null => {
  const counts = new Map<number, { name: string | null; count: number }>();
  books.forEach((book) => {
    const id = Number(book.series_id);
    if (!book.series_id || !Number.isInteger(id) || id < 1) {
      return;
    }
    const entry = counts.get(id) ?? { name: null, count: 0 };
    entry.count += 1;
    entry.name = entry.name ?? book.series_name ?? null;
    counts.set(id, entry);
  });
  let leading: { id: number; name: string | null; count: number } | null = null;
  counts.forEach((entry, id) => {
    if (entry.count >= MIN_BOOKS_FOR_LEADING_SERIES && (!leading || entry.count > leading.count)) {
      leading = { id, ...entry };
    }
  });
  const found = leading as { id: number; name: string | null } | null;
  return found ? { id: found.id, name: found.name ?? `Series ${found.id}` } : null;
};

export const formatPosition = (position: number | null): string => {
  if (position === null || Number.isNaN(position)) {
    return '?';
  }
  return Number.isInteger(position) ? String(position) : position.toFixed(1).replace(/0$/, '');
};

const plural = (count: number, noun: string): string => `${count} ${noun}${count === 1 ? '' : 's'}`;

/** One line for a toast: what was requested, what was skipped and what failed. */
export const summarizeRequestResult = (result: SeriesGapRequestResult): string => {
  const parts = [`Requested ${plural(result.created, 'volume')}`];
  const alreadyRequested = result.items.filter((item) => item.result === 'requested').length;
  const owned = result.items.filter((item) => item.result === 'owned').length;
  if (alreadyRequested > 0) {
    parts.push(`${alreadyRequested} already requested`);
  }
  if (owned > 0) {
    parts.push(`${owned} already in the library`);
  }
  if (result.errors > 0) {
    parts.push(plural(result.errors, 'error'));
  }
  return parts.join(', ');
};
