import { useCallback, useMemo, useRef, useState } from 'react';

import { useBodyScrollLock } from '../../hooks/useBodyScrollLock';
import { useDialogFocus } from '../../hooks/useDialogFocus';
import { useEscapeKey } from '../../hooks/useEscapeKey';
import { useMountEffect } from '../../hooks/useMountEffect';
import type {
  SeriesGapFormat,
  SeriesGapReport,
  SeriesGapRequestItem,
  SeriesGapSeries,
  SeriesGapStatus,
  SeriesGapVolume,
} from '../../services/api';
import {
  getSeriesGapReport,
  getSeriesGapSeries,
  requestSeriesGapVolumes,
} from '../../services/api';
import type { SeriesGapSelection } from '../../utils/seriesGaps';
import {
  formatPosition,
  missingItems,
  missingItemsForFormat,
  selectionKey,
  seriesHasGaps,
  statusLabels,
  summarizeRequestResult,
  toggleItem,
  volumeItem,
  withItems,
} from '../../utils/seriesGaps';

type ToastType = 'success' | 'error' | 'info';

interface SeriesGapModalProps {
  isOpen: boolean;
  /**
   * Show one Hardcover series to request from, instead of the report of the series the
   * libraries collect. Opened from the series view, where the library may hold none of it.
   */
  seriesId?: number;
  seriesName?: string;
  onClose: () => void;
  onShowToast?: (message: string, type: ToastType) => void;
  // Called after at least one request was created, so the activity view can refresh.
  onRequested?: () => void;
}

const TITLE_ID = 'series-gap-modal-title';

const FORMAT_LABELS: Record<SeriesGapFormat, string> = {
  ebook: 'Ebook',
  audiobook: 'Audiobook',
};

const STATUS_CLASSES: Record<SeriesGapStatus, string> = {
  owned: 'text-green-700 dark:text-green-300',
  collection: 'text-green-700 dark:text-green-300',
  requested: 'text-amber-700 dark:text-amber-300',
  missing: 'text-red-700 dark:text-red-300',
};

// Requesting a series: a volume no library holds is the normal case, not a problem.
const SINGLE_SERIES_MISSING_CLASS = 'text-gray-800 dark:text-gray-200';

const getErrorMessage = (error: unknown, fallback: string): string => {
  if (error instanceof Error && error.message) {
    return error.message;
  }
  return fallback;
};

const formatSummary = (series: SeriesGapSeries, format: SeriesGapFormat): string => {
  const summary = series.formats[format];
  if (!summary || !summary.collected) {
    return summary && summary.missing > 0
      ? `${FORMAT_LABELS[format]}: not collected, ${summary.missing} available to request`
      : `${FORMAT_LABELS[format]}: not collected`;
  }
  const parts = [`${summary.owned} owned`];
  if (summary.requested > 0) {
    parts.push(`${summary.requested} requested`);
  }
  parts.push(`${summary.missing} missing`);
  return `${FORMAT_LABELS[format]}: ${parts.join(', ')}`;
};

const seriesSubtitle = (series: SeriesGapSeries, formats: SeriesGapFormat[]): string => {
  const parts: string[] = [];
  if (series.author) {
    parts.push(series.author);
  }
  if (series.hardcover && series.hardcover.name !== series.name) {
    parts.push(`Hardcover: ${series.hardcover.name}`);
  }
  if (series.status === 'ok') {
    formats.forEach((format) => {
      parts.push(formatSummary(series, format));
    });
  }
  return parts.join(' · ');
};

const reportSummary = (report: SeriesGapReport): string => {
  const withGaps = report.series.filter(seriesHasGaps).length;
  const parts = [`${report.series.length} series`, `${withGaps} with gaps`];
  if (report.pending > 0) {
    parts.push(`${report.pending} still loading`);
  }
  return parts.join(', ');
};

const isVisible = (series: SeriesGapSeries, onlyGaps: boolean): boolean =>
  !onlyGaps || series.status !== 'ok' || seriesHasGaps(series);

interface StatusCellProps {
  series: SeriesGapSeries;
  volume: SeriesGapVolume;
  format: SeriesGapFormat;
  selection: SeriesGapSelection;
  onToggle: (item: SeriesGapRequestItem) => void;
  singleSeries: boolean;
}

const StatusCell = ({
  series,
  volume,
  format,
  selection,
  onToggle,
  singleSeries,
}: StatusCellProps) => {
  const labels = statusLabels(singleSeries);
  const missingClass = singleSeries ? SINGLE_SERIES_MISSING_CLASS : STATUS_CLASSES.missing;
  const status = volume.statuses[format];
  if (status === undefined || status === null) {
    return <td className="py-1 pr-3 opacity-40">-</td>;
  }
  const item = status === 'missing' ? volumeItem(series, volume, format) : null;
  if (!item) {
    return <td className={`py-1 pr-3 ${STATUS_CLASSES[status]}`}>{labels[status]}</td>;
  }
  return (
    <td className="py-1 pr-3">
      <label className={`inline-flex cursor-pointer items-center gap-1.5 ${missingClass}`}>
        <input
          type="checkbox"
          className="h-4 w-4 accent-sky-600"
          checked={selectionKey(item) in selection}
          onChange={() => onToggle(item)}
          aria-label={`Request the ${FORMAT_LABELS[format].toLowerCase()} of ${volume.title}`}
        />
        {labels.missing}
      </label>
    </td>
  );
};

interface SeriesSectionProps {
  series: SeriesGapSeries;
  formats: SeriesGapFormat[];
  selection: SeriesGapSelection;
  onToggle: (item: SeriesGapRequestItem) => void;
  onSelectAll: (series: SeriesGapSeries, selected: boolean) => void;
  onSelectFormat: (series: SeriesGapSeries, format: SeriesGapFormat, selected: boolean) => void;
  singleSeries: boolean;
}

const SeriesSection = ({
  series,
  formats,
  selection,
  onToggle,
  onSelectAll,
  onSelectFormat,
  singleSeries,
}: SeriesSectionProps) => {
  const missing = missingItems(series);
  const allSelected =
    missing.length > 0 && missing.every((item) => selectionKey(item) in selection);
  // A format the library holds nothing of for this series is chosen as a whole on its own.
  const uncollectedFormats = formats
    .filter((format) => series.formats[format]?.collected !== true)
    .map((format) => ({ format, items: missingItemsForFormat(series, format) }))
    .filter(({ items }) => items.length > 0);

  return (
    <section className="border-b border-(--border-muted) py-4 last:border-b-0">
      <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
        <div className="min-w-0">
          <h4 className="text-sm font-semibold">{series.name}</h4>
          <p className="text-xs opacity-60">{seriesSubtitle(series, formats)}</p>
        </div>
        {missing.length > 0 && (
          <button
            type="button"
            className="text-xs text-sky-600 hover:underline dark:text-sky-400"
            onClick={() => onSelectAll(series, !allSelected)}
          >
            {allSelected ? 'Clear selection' : `Select all missing (${missing.length})`}
          </button>
        )}
      </div>
      {uncollectedFormats.length > 0 && (
        <div className="mt-1 flex flex-wrap gap-x-4 gap-y-1">
          {uncollectedFormats.map(({ format, items }) => {
            const formatSelected = items.every((item) => selectionKey(item) in selection);
            return (
              <button
                key={format}
                type="button"
                className="text-xs text-sky-600 hover:underline dark:text-sky-400"
                onClick={() => onSelectFormat(series, format, !formatSelected)}
              >
                {formatSelected
                  ? `Clear ${FORMAT_LABELS[format].toLowerCase()} selection`
                  : `Select all ${FORMAT_LABELS[format].toLowerCase()} (${items.length})`}
              </button>
            );
          })}
        </div>
      )}
      {series.message && (
        <p className="mt-1 text-xs text-amber-700 dark:text-amber-300">{series.message}</p>
      )}
      {series.status === 'pending' && (
        <p className="mt-1 text-xs opacity-60">Asking Hardcover...</p>
      )}
      {series.volumes.length > 0 && (
        <table className="mt-2 w-full border-collapse text-sm">
          <thead>
            <tr className="text-left text-xs uppercase opacity-60">
              <th className="py-1 pr-3 font-medium">#</th>
              <th className="py-1 pr-3 font-medium">Title</th>
              <th className="py-1 pr-3 font-medium">Year</th>
              {formats.map((format) => (
                <th key={format} className="py-1 pr-3 font-medium">
                  {FORMAT_LABELS[format]}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {series.volumes.map((volume) => (
              <tr key={volume.provider_id} className="align-top">
                <td className="py-1 pr-3 whitespace-nowrap tabular-nums opacity-70">
                  {formatPosition(volume.position)}
                </td>
                <td className="py-1 pr-3">{volume.title}</td>
                <td className="py-1 pr-3 tabular-nums opacity-70">{volume.year ?? ''}</td>
                {formats.map((format) => (
                  <StatusCell
                    key={format}
                    series={series}
                    volume={volume}
                    format={format}
                    selection={selection}
                    onToggle={onToggle}
                    singleSeries={singleSeries}
                  />
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
};

export const SeriesGapModal = ({
  isOpen,
  seriesId,
  seriesName,
  onClose,
  onShowToast,
  onRequested,
}: SeriesGapModalProps) => {
  const [isClosing, setIsClosing] = useState(false);
  const [sessionVersion, setSessionVersion] = useState(0);

  const handleRequestClose = useCallback(() => {
    setIsClosing(true);
    setTimeout(() => {
      onClose();
      setIsClosing(false);
      setSessionVersion((current) => current + 1);
    }, 150);
  }, [onClose]);

  useBodyScrollLock(isOpen);

  if (!isOpen && !isClosing) {
    return null;
  }

  return (
    <SeriesGapModalSession
      key={sessionVersion}
      isOpen={isOpen}
      seriesId={seriesId}
      seriesName={seriesName}
      isClosing={isClosing}
      onRequestClose={handleRequestClose}
      onShowToast={onShowToast}
      onRequested={onRequested}
    />
  );
};

interface SeriesGapModalSessionProps {
  isOpen: boolean;
  seriesId?: number;
  seriesName?: string;
  isClosing: boolean;
  onRequestClose: () => void;
  onShowToast?: (message: string, type: ToastType) => void;
  onRequested?: () => void;
}

const SeriesGapModalSession = ({
  isOpen,
  seriesId,
  seriesName,
  isClosing,
  onRequestClose,
  onShowToast,
  onRequested,
}: SeriesGapModalSessionProps) => {
  const [report, setReport] = useState<SeriesGapReport | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [selection, setSelection] = useState<SeriesGapSelection>({});
  const singleSeries = seriesId !== undefined;
  const [onlyGaps, setOnlyGaps] = useState(!singleSeries);
  const [isSubmitting, setIsSubmitting] = useState(false);
  // Set when the session unmounts, so a load still polling for pending series stops.
  const cancelledRef = useRef(false);

  const load = useCallback(
    async (refresh: boolean) => {
      setIsLoading(true);
      setLoadError(null);
      // The server answers within its time budget and says how many series it did not
      // reach; ask again until it has reached them all.
      const fetchUntilComplete = async (askAgain: boolean): Promise<void> => {
        const next =
          seriesId === undefined
            ? await getSeriesGapReport(askAgain)
            : await getSeriesGapSeries(seriesId);
        if (cancelledRef.current) {
          return;
        }
        setReport(next);
        if (next.pending > 0) {
          await fetchUntilComplete(false);
        }
      };
      try {
        await fetchUntilComplete(refresh);
      } catch (error) {
        if (!cancelledRef.current) {
          setLoadError(
            getErrorMessage(
              error,
              seriesId === undefined
                ? 'Failed to load the series report'
                : 'Failed to load the series',
            ),
          );
        }
      } finally {
        if (!cancelledRef.current) {
          setIsLoading(false);
        }
      }
    },
    [seriesId],
  );

  useMountEffect(() => {
    void load(false);
    return () => {
      cancelledRef.current = true;
    };
  });

  const handleClose = useCallback(() => {
    if (isSubmitting) {
      return;
    }
    onRequestClose();
  }, [isSubmitting, onRequestClose]);

  useEscapeKey(isOpen, handleClose);
  const dialogFocus = useDialogFocus();

  const selectedItems = useMemo(() => Object.values(selection), [selection]);
  const visibleSeries = useMemo(
    () => (report ? report.series.filter((series) => isVisible(series, onlyGaps)) : []),
    [onlyGaps, report],
  );

  const handleToggle = useCallback((item: SeriesGapRequestItem) => {
    setSelection((current) => toggleItem(current, item));
  }, []);

  const handleSelectAll = useCallback((series: SeriesGapSeries, selected: boolean) => {
    setSelection((current) => withItems(current, missingItems(series), selected));
  }, []);

  const handleSelectFormat = useCallback(
    (series: SeriesGapSeries, format: SeriesGapFormat, selected: boolean) => {
      setSelection((current) =>
        withItems(current, missingItemsForFormat(series, format), selected),
      );
    },
    [],
  );

  const handleRequestSelected = useCallback(async () => {
    if (selectedItems.length === 0) {
      return;
    }
    setIsSubmitting(true);
    try {
      const result = await requestSeriesGapVolumes(selectedItems);
      onShowToast?.(summarizeRequestResult(result), result.errors > 0 ? 'error' : 'success');
      setSelection({});
      if (result.created > 0) {
        onRequested?.();
      }
      await load(false);
    } catch (error) {
      onShowToast?.(getErrorMessage(error, 'Failed to request the selected volumes'), 'error');
    } finally {
      setIsSubmitting(false);
    }
  }, [load, onRequested, onShowToast, selectedItems]);

  const renderBody = () => {
    if (!report) {
      if (loadError) {
        return (
          <div className="flex h-full flex-col items-center justify-center gap-3 text-center">
            <p className="text-sm opacity-70">{loadError}</p>
            <button
              type="button"
              onClick={() => {
                void load(false);
              }}
              className="rounded-lg border border-(--border-muted) px-4 py-2 text-sm font-medium transition-colors hover:bg-(--hover-surface)"
            >
              Try again
            </button>
          </div>
        );
      }
      return (
        <div className="flex h-full items-center justify-center text-sm opacity-60">
          {singleSeries ? 'Asking Hardcover...' : 'Reading the libraries and asking Hardcover...'}
        </div>
      );
    }
    if (report.formats.length === 0) {
      return (
        <div className="flex h-full items-center justify-center text-center text-sm opacity-70">
          No library is connected. Turn on the library check under Settings, Hardcover Sync, to see
          which series you collect.
        </div>
      );
    }
    if (visibleSeries.length === 0) {
      return (
        <div className="flex h-full items-center justify-center text-sm opacity-60">
          {onlyGaps
            ? 'No gaps in the series you collect.'
            : 'No series found in the connected libraries.'}
        </div>
      );
    }
    return (
      <>
        {loadError && <p className="mb-2 text-xs text-red-700 dark:text-red-300">{loadError}</p>}
        {visibleSeries.map((series) => (
          <SeriesSection
            key={series.key}
            series={series}
            formats={report.formats}
            selection={selection}
            onToggle={handleToggle}
            onSelectAll={handleSelectAll}
            onSelectFormat={handleSelectFormat}
            singleSeries={singleSeries}
          />
        ))}
      </>
    );
  };

  const dialogName = singleSeries ? 'Request series' : 'Series gaps';
  const emptyHint = singleSeries
    ? 'Tick the volumes to request'
    : 'Tick the missing volumes to request';
  const footerHint = selectedItems.length === 0 ? emptyHint : `${selectedItems.length} selected`;
  const reportSubtitle = report
    ? reportSummary(report)
    : 'Which volumes of the series you collect are missing';
  const headerSubtitle = singleSeries
    ? 'Pick the volumes to request. "Not in library" means no library has it and it is not requested yet; the sources are searched once you request it.'
    : reportSubtitle;
  const requestLabel =
    selectedItems.length > 0 ? `Request selected (${selectedItems.length})` : 'Request selected';

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4">
      <button
        type="button"
        className={`absolute inset-0 bg-black/60 transition-opacity duration-150 ${isClosing ? 'opacity-0' : 'opacity-100'}`}
        onClick={handleClose}
        tabIndex={-1}
        aria-label={`Close ${dialogName.toLowerCase()}`}
      />

      <div
        {...dialogFocus}
        className={`relative flex h-[85vh] max-h-[750px] w-full max-w-4xl flex-col overflow-hidden rounded-xl border border-(--border-muted) shadow-2xl ${isClosing ? 'settings-modal-exit' : 'settings-modal-enter'}`}
        style={{ background: 'var(--bg)' }}
        role="dialog"
        aria-modal="true"
        aria-labelledby={TITLE_ID}
      >
        <header className="flex items-center justify-between gap-3 border-b border-(--border-muted) px-6 py-4">
          <div className="min-w-0">
            <h3 id={TITLE_ID} className="text-sm font-medium">
              {dialogName}
              {singleSeries && seriesName ? `: ${seriesName}` : ''}
            </h3>
            <p className="text-xs opacity-60">{headerSubtitle}</p>
          </div>
          <div className="flex shrink-0 items-center gap-2">
            {!singleSeries && (
              <>
                <label className="flex cursor-pointer items-center gap-1.5 text-xs">
                  <input
                    type="checkbox"
                    className="h-4 w-4 accent-sky-600"
                    checked={onlyGaps}
                    onChange={(event) => setOnlyGaps(event.target.checked)}
                  />
                  Only series with gaps
                </label>
                <button
                  type="button"
                  onClick={() => {
                    void load(true);
                  }}
                  disabled={isLoading || isSubmitting}
                  className="rounded-lg border border-(--border-muted) px-3 py-1.5 text-xs font-medium transition-colors hover:bg-(--hover-surface) disabled:cursor-not-allowed disabled:opacity-50"
                  title="Forget the cached Hardcover answers and ask again"
                >
                  {isLoading ? 'Loading...' : 'Refresh'}
                </button>
              </>
            )}
            <button
              type="button"
              onClick={handleClose}
              className="hover-action rounded-full p-2 text-gray-500 transition-colors hover:text-gray-900 disabled:cursor-not-allowed disabled:opacity-50 dark:text-gray-400 dark:hover:text-gray-100"
              aria-label={`Close ${dialogName.toLowerCase()}`}
              disabled={isSubmitting}
            >
              <svg
                className="h-5 w-5"
                fill="none"
                stroke="currentColor"
                viewBox="0 0 24 24"
                strokeWidth={1.5}
              >
                <path strokeLinecap="round" strokeLinejoin="round" d="M6 18L18 6M6 6l12 12" />
              </svg>
            </button>
          </div>
        </header>

        <div className="flex-1 overflow-y-auto px-6 py-2">{renderBody()}</div>

        <footer className="flex items-center justify-between border-t border-(--border-muted) px-6 py-3">
          <span className="text-xs opacity-60">{footerHint}</span>
          <button
            type="button"
            onClick={() => {
              void handleRequestSelected();
            }}
            disabled={selectedItems.length === 0 || isSubmitting}
            className="rounded-lg bg-sky-600 px-4 py-2 text-sm font-medium text-white transition-colors hover:bg-sky-700 disabled:cursor-not-allowed disabled:opacity-50"
          >
            {isSubmitting ? 'Requesting...' : requestLabel}
          </button>
        </footer>
      </div>
    </div>
  );
};
