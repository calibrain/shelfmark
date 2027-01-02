import {
  useState,
  useCallback,
  useLayoutEffect,
  useMemo,
  useRef,
  type KeyboardEventHandler,
  type MouseEvent as ReactMouseEvent,
  type TouchEvent as ReactTouchEvent,
} from 'react';
import { createPortal } from 'react-dom';

import { useReleaseSearchSession } from '../hooks/releaseModal/useReleaseSearchSession';
import { useTabIndicator } from '../hooks/ui/useTabIndicator';
import { useBackButtonHandler } from '../hooks/useBackButton';
import { useBodyScrollLock } from '../hooks/useBodyScrollLock';
import { useCoverPreview } from '../hooks/useCoverPreview';
import { useDialogFocus } from '../hooks/useDialogFocus';
import { useEscapeKey } from '../hooks/useEscapeKey';
import { useMediaQuery } from '../hooks/useMediaQuery';
import { useDependencyEffect } from '../hooks/useMountEffect';
import { inspectRelease } from '../services/api';
import type {
  Book,
  Release,
  Language,
  StatusData,
  ButtonStateInfo,
  ColumnSchema,
  ReleaseColumnConfig,
  LeadingCellConfig,
  ContentType,
  RequestPolicyMode,
  PackBook,
  InspectReleaseResponse,
  PackPlan,
} from '../types';
import { getColorStyleFromHint } from '../utils/colorMaps';
import { activeStatusText } from '../utils/downloadStatusText';
import { failedDownloadButtonState } from '../utils/failedDownloadButton';
import { groupFilesByFormat, type FormatGroup } from '../utils/formatReview';
import {
  LANGUAGE_OPTION_DEFAULT,
  getLanguageFilterValues,
  releaseLanguageMatchesFilter,
  buildLanguageNormalizer,
} from '../utils/languageFilters';
import { getNestedValue, toComparableText, toStringValue } from '../utils/objectHelpers';
import { toBookPlanPayload } from '../utils/packReview';
import { prefersReducedMotion } from '../utils/prefersReducedMotion';
import { getReleaseFormats } from '../utils/releaseFormats';
import { INITIAL_ENTER_ANIMATION, nextEnterAnimation } from '../utils/releaseModalEnterAnimation';
import { buildReleaseDownloadPayload, type ReleaseDownloadOptions } from '../utils/releasePayload';
import {
  getBookTitleCandidates,
  getBookAuthorCandidates,
  sortReleasesByBookMatch,
} from '../utils/releaseScoring';
import type { SortState } from '../utils/releaseSort';
import {
  getSavedSort,
  saveSort,
  clearSort,
  inferDefaultDirection,
  sortReleases,
  FORMAT_SORT_KEY,
  sortReleasesByFormat,
} from '../utils/releaseSort';
import {
  fadeOutModalOverlay,
  modalOverlayFor,
  restoreModalOverlay,
  setModalOverlaySwipeProgress,
} from '../utils/swipeOverlay';
import { STATUS_LABELS } from './activity/activityStyles';
import { BookDownloadButton } from './BookDownloadButton';
import { Dropdown } from './Dropdown';
import { DropdownList } from './DropdownList';
import { FormatReviewPanel } from './FormatReviewPanel';
import { LanguageMultiSelect } from './LanguageMultiSelect';
import { PackReviewPanel } from './PackReviewPanel';
import { ReleaseCell } from './ReleaseCell';
import { SwipeDownGrabber } from './SwipeDownGrabber';

// Combined mode configuration for the ReleaseModal
interface CombinedModeConfig {
  phase: 'ebook' | 'audiobook';
  stepLabel: string;
  ebookMode: RequestPolicyMode;
  audiobookMode: RequestPolicyMode;
  stagedEbookRelease: Release | null;
  stagedAudiobookRelease: Release | null;
  onNext?: (release: Release | null) => void;
  onBack?: (audiobookRelease: Release | null) => void;
  onDownload?: (release: Release | null) => void;
  onClearSelection?: (contentType: ContentType) => void;
}

// Determine the combined download button label based on action modes
function getCombinedDownloadLabel(
  ebookMode: RequestPolicyMode | null | undefined,
  audiobookMode: RequestPolicyMode | null | undefined,
  hasEbookAction = true,
  hasAudiobookAction = true,
): string {
  if (hasEbookAction && !hasAudiobookAction) {
    return getSingleCombinedActionLabel('ebook', ebookMode);
  }
  if (!hasEbookAction && hasAudiobookAction) {
    return getSingleCombinedActionLabel('audiobook', audiobookMode);
  }

  const ebookIsRequest = ebookMode === 'request_release' || ebookMode === 'request_book';
  const audiobookIsRequest =
    audiobookMode === 'request_release' || audiobookMode === 'request_book';
  if (ebookIsRequest && audiobookIsRequest) return 'Request Both';
  if (ebookIsRequest || audiobookIsRequest) return 'Download & Request';
  return 'Download Both';
}

function getSingleCombinedActionLabel(
  contentType: ContentType,
  mode: RequestPolicyMode | null | undefined,
): string {
  const noun = contentType === 'ebook' ? 'Book' : 'Audiobook';
  const isRequest = mode === 'request_release' || mode === 'request_book';
  return `${isRequest ? 'Request' : 'Download'} ${noun}`;
}

// Default column configuration (fallback when backend doesn't provide one)
const DEFAULT_COLUMN_CONFIG: ReleaseColumnConfig = {
  columns: [
    {
      key: 'extra.language',
      label: 'Language',
      render_type: 'badge',
      align: 'center',
      width: '60px',
      hide_mobile: false, // Language shown on mobile
      color_hint: { type: 'map', value: 'language' },
      fallback: '-',
      uppercase: true,
    },
    {
      key: 'format',
      label: 'Format',
      render_type: 'badge',
      align: 'center',
      width: '80px',
      hide_mobile: false, // Format shown on mobile
      color_hint: { type: 'map', value: 'format' },
      fallback: '-',
      uppercase: true,
    },
    {
      key: 'size',
      label: 'Size',
      render_type: 'size',
      align: 'center',
      width: '80px',
      hide_mobile: false, // Size shown on mobile
      fallback: '-',
      uppercase: false,
    },
  ],
  grid_template: 'minmax(0,2fr) 60px 80px 80px',
  supported_filters: ['format', 'language'], // Default: both filters available
};

interface ReleaseModalProps {
  book: Book | null;
  onClose: () => void;
  onDownload: (
    book: Book,
    release: Release,
    contentType: ContentType,
    options?: ReleaseDownloadOptions,
  ) => Promise<void>;
  onRequestRelease?: (book: Book, release: Release, contentType: ContentType) => Promise<void>;
  onRequestBook?: (book: Book, contentType: ContentType) => Promise<void>;
  suppressEscape?: boolean;
  getPolicyModeForSource?: (source: string, contentType: ContentType) => RequestPolicyMode;
  supportedFormats: string[];
  supportedAudiobookFormats?: string[]; // Audiobook formats (m4b, mp3)
  contentType: ContentType; // 'ebook' or 'audiobook'
  defaultLanguages: string[];
  bookLanguages: Language[];
  currentStatus: StatusData;
  defaultReleaseSource?: string; // Default book tab to show (e.g., 'direct_download')
  defaultAudiobookReleaseSource?: string; // Default audiobook tab to show
  searchAllSources?: boolean; // Search every tab when the modal opens, not only the open one
  onSearchSeries?: (seriesName: string, seriesId?: string) => void; // Callback to search for series
  defaultShowManualQuery?: boolean;
  isRequestMode?: boolean;
  showReleaseSourceLinks?: boolean;
  onShowToast?: (message: string, type: 'success' | 'error' | 'info') => void;
  onOpenDetails?: (book: Book) => void;
  overlayZIndex?: number;
  onDownloadSuccess?: () => void;
  // Combined mode (ebook + audiobook in one transaction)
  combinedMode?: CombinedModeConfig | null;
}

const getShortReleaseTabLabel = (label: string) => label.replace(/\s*\([^)]*\)\s*$/, '');

interface ReleaseModalSessionProps extends Omit<ReleaseModalProps, 'book' | 'onClose'> {
  book: Book;
  isClosing: boolean;
  animateEnter: boolean;
  onClose: () => void;
}

// Thumbnail component for release rows
const ReleaseThumbnail = ({ preview, title }: { preview?: string; title?: string }) => {
  const [imageLoaded, setImageLoaded] = useState(false);
  const [imageError, setImageError] = useState(false);

  if (!preview || imageError) {
    return (
      <div
        className="flex h-10 w-7 shrink-0 items-center justify-center rounded-sm bg-zinc-200 text-[7px] font-medium text-zinc-500 sm:h-12 sm:w-8 sm:text-[8px] dark:bg-zinc-700 dark:text-zinc-400"
        aria-label="No cover available"
      >
        No Cover
      </div>
    );
  }

  return (
    <div className="relative h-10 w-7 shrink-0 overflow-hidden rounded-sm border border-white/40 bg-zinc-100 sm:h-12 sm:w-8 dark:border-zinc-700/70 dark:bg-zinc-800">
      {!imageLoaded && <div className="skeleton-shimmer absolute inset-0 animate-pulse" />}
      <img
        src={preview}
        alt={title || 'Book cover'}
        className="h-full w-full object-cover object-top"
        loading="lazy"
        onLoad={() => setImageLoaded(true)}
        onError={() => setImageError(true)}
        style={{ opacity: imageLoaded ? 1 : 0, transition: 'opacity 0.2s ease-in-out' }}
      />
    </div>
  );
};

// Leading cell component - shows thumbnail, badge, or nothing based on config
const LeadingCell = ({ config, release }: { config?: LeadingCellConfig; release: Release }) => {
  // Default to thumbnail mode if no config
  const cellType = config?.type || 'thumbnail';

  if (cellType === 'none') {
    return null;
  }

  if (cellType === 'thumbnail') {
    const key = config?.key || 'extra.preview';
    const preview = toStringValue(getNestedValue(release, key));
    return <ReleaseThumbnail preview={preview} title={release.title} />;
  }

  // Badge type
  if (cellType === 'badge' && config?.key) {
    const displayValue = toComparableText(getNestedValue(release, config.key));
    const colorStyle = getColorStyleFromHint(displayValue, config.color_hint);
    const text = config.uppercase ? displayValue.toUpperCase() : displayValue;

    return (
      <div
        className={`h-10 w-7 rounded-lg sm:h-12 sm:w-8 ${colorStyle.bg} flex shrink-0 items-center justify-center`}
      >
        <span
          className={`text-[8px] font-bold sm:text-[9px] ${colorStyle.text} px-0.5 text-center leading-tight`}
        >
          {text}
        </span>
      </div>
    );
  }

  // Fallback
  return <ReleaseThumbnail preview={undefined} title={release.title} />;
};

// Radio indicator for selection mode
const RadioIndicator = ({ selected }: { selected: boolean }) => (
  <div className="flex h-8 w-8 shrink-0 items-center justify-center">
    <div
      className={`flex h-5 w-5 items-center justify-center rounded-full border-2 transition-colors ${
        selected
          ? 'border-(--selection-bg) bg-(--selection-bg) text-(--selection-fg)'
          : 'border-zinc-300 dark:border-zinc-600'
      }`}
    >
      {selected && (
        <svg
          className="h-3 w-3 text-white"
          fill="none"
          viewBox="0 0 24 24"
          strokeWidth="3"
          stroke="currentColor"
        >
          <path strokeLinecap="round" strokeLinejoin="round" d="m4.5 12.75 6 6 9-13.5" />
        </svg>
      )}
    </div>
  </div>
);

// Phase indicator chip for combined mode footer
const PhaseChip = ({
  release,
  isActive,
  label,
  onClear,
}: {
  release: Release | null;
  isActive: boolean;
  label: string;
  onClear?: () => void;
}) => {
  let phaseChipClassName = 'bg-zinc-100 text-zinc-400 dark:bg-zinc-800 dark:text-zinc-500';
  if (release) {
    phaseChipClassName = 'bg-(--accent-soft) text-(--accent-text)';
  } else if (isActive) {
    phaseChipClassName = 'bg-zinc-100 text-(--text) dark:bg-zinc-800';
  }

  const selectedIcon = onClear ? (
    <span className="relative h-3 w-3 shrink-0">
      <svg
        className="phase-chip-check absolute inset-0 h-3 w-3 opacity-100 transition-opacity group-hover:opacity-0 group-focus-visible:opacity-0"
        fill="none"
        viewBox="0 0 24 24"
        strokeWidth="2.5"
        stroke="currentColor"
      >
        <path strokeLinecap="round" strokeLinejoin="round" d="m4.5 12.75 6 6 9-13.5" />
      </svg>
      <svg
        className="group-press-opacity absolute inset-0 h-3 w-3 opacity-0 transition-opacity group-focus-visible:opacity-100"
        fill="none"
        viewBox="0 0 24 24"
        strokeWidth="2.5"
        stroke="currentColor"
      >
        <path strokeLinecap="round" strokeLinejoin="round" d="M6 18 18 6M6 6l12 12" />
      </svg>
    </span>
  ) : (
    <svg
      className="h-3 w-3"
      fill="none"
      viewBox="0 0 24 24"
      strokeWidth="2.5"
      stroke="currentColor"
    >
      <path strokeLinecap="round" strokeLinejoin="round" d="m4.5 12.75 6 6 9-13.5" />
    </svg>
  );

  const chipContent = release ? (
    <>
      {selectedIcon}
      {release.format?.toUpperCase() || label} · {release.size || '?'}
    </>
  ) : (
    <>
      {isActive ? '\u25CF' : '\u25CB'} {label}
    </>
  );

  if (release && onClear) {
    return (
      <button
        type="button"
        onClick={onClear}
        className={`release-link-control group inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-xs font-medium transition-none focus:outline-hidden focus-visible:ring-2 focus-visible:ring-sky-500/50 ${phaseChipClassName}`}
        aria-label={`Remove selected ${label.toLowerCase()}`}
      >
        {chipContent}
      </button>
    );
  }

  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-xs font-medium ${phaseChipClassName}`}
    >
      {chipContent}
    </span>
  );
};

// Release row component with dynamic columns
const ReleaseRow = ({
  release,
  index,
  onDownload,
  buttonState,
  columns,
  gridTemplate,
  leadingCell,
  onlineServers,
  showReleaseSourceLinks,
  selectionMode = false,
  isSelected = false,
  onSelect,
}: {
  release: Release;
  index: number;
  onDownload: () => Promise<void>;
  buttonState: ButtonStateInfo;
  columns: ColumnSchema[];
  gridTemplate: string;
  leadingCell?: LeadingCellConfig;
  onlineServers?: string[];
  showReleaseSourceLinks: boolean;
  selectionMode?: boolean;
  isSelected?: boolean;
  onSelect?: () => void;
}) => {
  const author = toStringValue(release.extra?.author);

  // Filter columns visible on mobile
  const mobileColumns = columns.filter((c) => !c.hide_mobile);

  // Determine if leading cell should be shown
  // Default to showing thumbnail if no config provided, hide only if explicitly set to 'none'
  const showLeadingCell = leadingCell?.type !== 'none';

  // Build grid template based on whether leading cell is shown
  const desktopGridTemplate = showLeadingCell
    ? `auto ${gridTemplate} auto`
    : `${gridTemplate} auto`;

  const mobileGridTemplate = showLeadingCell ? 'auto 1fr auto' : '1fr auto';

  const handleRowClick = selectionMode && onSelect ? onSelect : undefined;
  const handleRowKeyDown: KeyboardEventHandler<HTMLDivElement> | undefined =
    selectionMode && onSelect
      ? (event) => {
          if (event.key === 'Enter' || event.key === ' ') {
            event.preventDefault();
            onSelect();
          }
        }
      : undefined;
  const selectionProps =
    selectionMode && onSelect
      ? {
          onClick: handleRowClick,
          onKeyDown: handleRowKeyDown,
          role: 'option' as const,
          'aria-selected': isSelected,
          tabIndex: 0,
        }
      : undefined;

  return (
    <div
      className={`hover-row animate-pop-up py-1.5 pr-3 pl-4 transition-colors duration-200 sm:py-2 sm:pr-4 sm:pl-5 ${
        selectionMode ? 'cursor-pointer' : ''
      } ${isSelected ? 'bg-(--accent-soft)' : ''}`}
      style={{
        animationDelay: `${index * 30}ms`,
        animationFillMode: 'both',
      }}
      {...selectionProps}
    >
      {/* Desktop layout with dynamic grid */}
      <div
        className="hidden items-center gap-3 sm:grid"
        style={{ gridTemplateColumns: desktopGridTemplate }}
      >
        {/* Leading cell: Thumbnail, Badge, or nothing */}
        {showLeadingCell && <LeadingCell config={leadingCell} release={release} />}

        {/* Fixed: Title and author */}
        <div className="min-w-0">
          <p className="line-clamp-2 text-sm font-medium" title={release.title}>
            {showReleaseSourceLinks && release.info_url ? (
              <a
                href={release.info_url}
                target="_blank"
                rel="noopener noreferrer"
                className="release-link-control"
                onClick={(e) => e.stopPropagation()}
              >
                {release.title}
              </a>
            ) : (
              release.title
            )}
          </p>
          {author && <p className="truncate text-xs text-zinc-500 dark:text-zinc-400">{author}</p>}
        </div>

        {/* Dynamic columns from schema */}
        {columns.map((col) => (
          <ReleaseCell key={col.key} column={col} release={release} onlineServers={onlineServers} />
        ))}

        {/* Fixed: Action button or radio indicator */}
        {selectionMode ? (
          <RadioIndicator selected={isSelected} />
        ) : (
          <BookDownloadButton
            buttonState={buttonState}
            onDownload={onDownload}
            variant="icon"
            size="sm"
            ariaLabel={`${buttonState.text} ${release.title}`}
          />
        )}
      </div>

      {/* Mobile layout - author inline with title, info line below */}
      <div
        className="grid items-center gap-2 sm:hidden"
        style={{ gridTemplateColumns: mobileGridTemplate }}
      >
        {/* Leading cell: Thumbnail, Badge, or nothing */}
        {showLeadingCell && <LeadingCell config={leadingCell} release={release} />}

        <div className="min-w-0">
          {/* Title and author on same line */}
          <p className="line-clamp-1 text-sm leading-tight" title={release.title}>
            {showReleaseSourceLinks && release.info_url ? (
              <a
                href={release.info_url}
                target="_blank"
                rel="noopener noreferrer"
                className="release-link-control font-medium"
                onClick={(e) => e.stopPropagation()}
              >
                {release.title}
              </a>
            ) : (
              <span className="font-medium">{release.title}</span>
            )}
            {author && (
              <span className="font-normal text-zinc-500 dark:text-zinc-400"> — {author}</span>
            )}
          </p>
          {/* Plugin-provided info line (format, size, indexer, seeders, etc.) */}
          {mobileColumns.length > 0 && (
            <div className="mt-0.5 flex flex-wrap items-center gap-x-1.5 gap-y-0.5 text-[10px] text-zinc-500 dark:text-zinc-400">
              {(() => {
                // Pre-filter columns that will render content to avoid orphan dots
                const columnsWithContent = mobileColumns.filter((col) => {
                  const rawValue = getNestedValue(release, col.key);
                  const value =
                    rawValue !== undefined && rawValue !== null
                      ? toComparableText(rawValue)
                      : col.fallback;

                  if (col.render_type === 'flag_icon') {
                    // flag_icon returns null in compact mode when empty
                    if (!value || value === col.fallback) {
                      return false;
                    }
                  }

                  if (col.render_type === 'tags') {
                    // tags render null in compact mode when empty and no fallback
                    if (Array.isArray(rawValue)) {
                      return rawValue.some((tag) => String(tag).trim()) || Boolean(col.fallback);
                    }
                    if (!value || value === col.fallback) {
                      return Boolean(col.fallback);
                    }
                  }

                  if (col.render_type === 'text' || col.render_type === 'number') {
                    // Optional detail columns (series, narrator, bitrate) are often blank
                    return value.trim() !== '';
                  }

                  return true;
                });
                return columnsWithContent.map((col, idx) => (
                  <span key={col.key} className="flex items-center gap-1.5">
                    {idx > 0 && <span className="text-zinc-300 dark:text-zinc-600">·</span>}
                    <ReleaseCell
                      column={col}
                      release={release}
                      compact
                      onlineServers={onlineServers}
                    />
                  </span>
                ));
              })()}
            </div>
          )}
        </div>

        {selectionMode ? (
          <RadioIndicator selected={isSelected} />
        ) : (
          <BookDownloadButton
            buttonState={buttonState}
            onDownload={onDownload}
            variant="icon"
            size="sm"
            ariaLabel={`${buttonState.text} ${release.title}`}
          />
        )}
      </div>
    </div>
  );
};

// Shimmer block with wave animation
function ShimmerBlock({ className }: { className: string }) {
  return (
    <div className={`relative overflow-hidden rounded-sm bg-(--skeleton-base) ${className}`}>
      <div
        className="absolute inset-0"
        style={{
          background:
            'linear-gradient(90deg, transparent 0%, var(--skeleton-highlight) 50%, transparent 100%)',
          backgroundSize: '200% 100%',
          animation: 'wave 2s ease-in-out infinite',
        }}
      />
    </div>
  );
}

// Loading skeleton for releases - matches ReleaseRow layout
// Renders enough rows to fill the container, fading out at the bottom via a gradient mask
function ReleaseSkeleton() {
  // Render enough rows to cover tall viewports; overflow is hidden by the mask
  const rows = 8;
  return (
    <div
      className="divide-y divide-[color-mix(in_srgb,var(--border-muted)_60%,transparent)] overflow-hidden"
      style={{
        maskImage: 'linear-gradient(to bottom, black 40%, transparent 100%)',
        WebkitMaskImage: 'linear-gradient(to bottom, black 40%, transparent 100%)',
      }}
    >
      {Array.from({ length: rows }, (_, i) => (
        <div key={i} className="px-5 py-2">
          <div className="grid grid-cols-[auto_1fr_auto] items-center gap-2 sm:grid-cols-[auto_minmax(0,2fr)_60px_80px_80px_auto] sm:gap-3">
            {/* Thumbnail skeleton */}
            <ShimmerBlock className="h-10 w-7 sm:h-14 sm:w-10" />

            {/* Title and author skeleton */}
            <div className="min-w-0 space-y-1.5">
              <ShimmerBlock className="h-4 w-3/4" />
              <ShimmerBlock className="h-3 w-1/2" />
            </div>

            {/* Language badge skeleton - desktop */}
            <div className="hidden justify-center sm:flex">
              <ShimmerBlock className="h-5 w-8" />
            </div>

            {/* Format badge skeleton - desktop */}
            <div className="hidden justify-center sm:flex">
              <ShimmerBlock className="h-5 w-12" />
            </div>

            {/* Size skeleton - desktop */}
            <div className="hidden justify-center sm:flex">
              <ShimmerBlock className="h-4 w-14" />
            </div>

            {/* Mobile info + action skeleton */}
            <div className="flex items-center gap-2">
              {/* Mobile: format + size inline */}
              <div className="flex flex-col items-end gap-1 sm:hidden">
                <ShimmerBlock className="h-3 w-10" />
                <ShimmerBlock className="h-3 w-14" />
              </div>

              {/* Action button skeleton */}
              <ShimmerBlock className="h-8 w-8 rounded-full!" />
            </div>
          </div>
        </div>
      ))}
    </div>
  );
}

// Empty state component
function EmptyState({ message }: { message: string }) {
  return (
    <div className="px-4 py-12 text-center">
      <div className="mb-4 inline-flex h-14 w-14 items-center justify-center rounded-full bg-(--bg-soft)">
        <svg
          className="h-7 w-7 text-(--text) opacity-60"
          fill="none"
          stroke="currentColor"
          viewBox="0 0 24 24"
          strokeWidth={1.5}
        >
          <path
            strokeLinecap="round"
            strokeLinejoin="round"
            d="M19.5 14.25v-2.625a3.375 3.375 0 0 0-3.375-3.375h-1.5A1.125 1.125 0 0 1 13.5 7.125v-1.5a3.375 3.375 0 0 0-3.375-3.375H8.25m0 12.75h7.5m-7.5 3H12M10.5 2.25H5.625c-.621 0-1.125.504-1.125 1.125v17.25c0 .621.504 1.125 1.125 1.125h12.75c.621 0 1.125-.504 1.125-1.125V11.25a9 9 0 0 0-9-9Z"
          />
        </svg>
      </div>
      <p className="text-sm text-zinc-500 dark:text-zinc-400">{message}</p>
    </div>
  );
}

// Error state component
function ErrorState({ message }: { message: string }) {
  return (
    <div className="px-4 py-12 text-center">
      <div className="mb-4 inline-flex h-14 w-14 items-center justify-center rounded-full bg-red-100 dark:bg-red-900/30">
        <svg
          className="h-7 w-7 text-red-600 dark:text-red-400"
          fill="none"
          stroke="currentColor"
          viewBox="0 0 24 24"
          strokeWidth={1.5}
        >
          <path
            strokeLinecap="round"
            strokeLinejoin="round"
            d="M12 9v3.75m9-.75a9 9 0 1 1-18 0 9 9 0 0 1 18 0Zm-9 3.75h.008v.008H12v-.008Z"
          />
        </svg>
      </div>
      <h4 className="mb-2 text-base font-semibold text-zinc-900 dark:text-zinc-100">
        Error Loading Releases
      </h4>
      <p className="mx-auto max-w-xs text-sm text-zinc-500 dark:text-zinc-400">{message}</p>
    </div>
  );
}

const EMPTY_SUPPORTED_AUDIOBOOK_FORMATS: string[] = [];
const EMPTY_INDEXER_FILTER: string[] = [];

const ReleaseModalSession = ({
  book,
  onClose,
  onDownload,
  onRequestRelease,
  onRequestBook,
  getPolicyModeForSource,
  supportedFormats,
  supportedAudiobookFormats = EMPTY_SUPPORTED_AUDIOBOOK_FORMATS,
  contentType,
  defaultLanguages,
  bookLanguages,
  currentStatus,
  defaultReleaseSource,
  defaultAudiobookReleaseSource,
  searchAllSources = false,
  defaultShowManualQuery = false,
  isRequestMode = false,
  showReleaseSourceLinks = true,
  onOpenDetails,
  overlayZIndex = 1000,
  onDownloadSuccess,
  combinedMode = null,
  isClosing,
  animateEnter,
}: ReleaseModalSessionProps) => {
  // Use audiobook formats when in audiobook mode
  const effectiveFormats =
    contentType === 'audiobook' && supportedAudiobookFormats.length > 0
      ? supportedAudiobookFormats
      : supportedFormats;
  const [isRequestingBook, setIsRequestingBook] = useState(false);
  const { coverPreview, onCoverError } = useCoverPreview(book.preview);
  const [selectedRelease, setSelectedRelease] = useState<Release | null>(null);
  // Multi-book packs: `multiBook` is the manual header toggle (heuristic split for
  // releases we can't inspect); `packReview` holds an inspected pack awaiting approval.
  const [multiBook, setMultiBook] = useState(false);
  const [packReview, setPackReview] = useState<{
    release: Release;
    plan: PackPlan;
    books: PackBook[];
  } | null>(null);
  const [packSubmitting, setPackSubmitting] = useState(false);
  // Format picker: `chooseFormats` is the header toggle; `formatReview` holds an inspected
  // release with several formats awaiting the user's selection.
  const [chooseFormats, setChooseFormats] = useState(false);
  const [formatReview, setFormatReview] = useState<{
    release: Release;
    groups: FormatGroup[];
  } | null>(null);
  const isCombinedMode = combinedMode != null;
  const combinedPhase = combinedMode?.phase ?? null;
  const combinedStepLabel = combinedMode?.stepLabel ?? '';
  const combinedEbookMode = combinedMode?.ebookMode ?? null;
  const combinedAudiobookMode = combinedMode?.audiobookMode ?? null;
  const stagedEbookRelease = combinedMode?.stagedEbookRelease ?? null;
  const stagedAudiobookRelease = combinedMode?.stagedAudiobookRelease ?? null;
  let stagedReleaseForPhase: Release | null = null;
  if (combinedPhase === 'ebook') {
    stagedReleaseForPhase = stagedEbookRelease;
  } else if (combinedPhase === 'audiobook') {
    stagedReleaseForPhase = stagedAudiobookRelease;
  }
  const onCombinedNext = combinedMode?.onNext;
  const onCombinedBack = combinedMode?.onBack;
  const onCombinedDownload = combinedMode?.onDownload;
  const onCombinedClearSelection = combinedMode?.onClearSelection;

  const handleClose = onClose;
  const isMobile = useMediaQuery('(max-width: 639px)');
  const isCompactToolbar = useMediaQuery('(max-width: 767px)');
  const modalSurfaceRef = useRef<HTMLDivElement>(null);
  const dismissSwipeRef = useRef<{ x: number; y: number; time: number } | null>(null);
  const dismissAxisRef = useRef<'none' | 'x' | 'y'>('none');
  const dismissStartedInHeaderRef = useRef(false);
  const dismissClosingRef = useRef(false);
  const suppressDismissClickRef = useRef(false);

  const resetDismissSwipe = useCallback((animate: boolean) => {
    const surface = modalSurfaceRef.current;
    if (!surface) {
      return;
    }
    if (animate && !prefersReducedMotion()) {
      surface.style.transition = 'none';
      surface.getBoundingClientRect();
      surface.style.transition = 'transform 240ms cubic-bezier(0.32, 0.72, 0, 1)';
    } else {
      surface.style.transition = '';
    }
    surface.style.transform = '';
    surface.style.willChange = '';
    restoreModalOverlay(modalOverlayFor(surface), animate);
  }, []);

  const getDismissOffset = useCallback((deltaY: number) => {
    const fromHeader = dismissStartedInHeaderRef.current;
    const adjusted = Math.max(0, deltaY - (fromHeader ? 0 : 12));
    const resisted = adjusted * (fromHeader ? 1 : 0.55);
    return Math.min(window.innerHeight || 1, resisted);
  }, []);

  const handleDismissTouchStart = (event: ReactTouchEvent<HTMLDivElement>) => {
    const wasDraggingVertically = dismissAxisRef.current === 'y';
    dismissAxisRef.current = 'none';
    dismissStartedInHeaderRef.current = false;
    suppressDismissClickRef.current = false;
    if (wasDraggingVertically && !dismissClosingRef.current) {
      resetDismissSwipe(true);
    }
    if (!isMobile || dismissClosingRef.current || event.touches.length !== 1) {
      dismissSwipeRef.current = null;
      return;
    }
    const target = event.target;
    const element = target instanceof Element ? target : null;
    if (element?.closest('[data-no-swipe], [data-focus-scope="floating"]')) {
      dismissSwipeRef.current = null;
      return;
    }
    const outerScroll = scrollContainerRef.current;
    let ancestor = element;
    while (ancestor && ancestor !== outerScroll) {
      if (ancestor instanceof HTMLElement) {
        const overflowY = window.getComputedStyle(ancestor).overflowY;
        if (
          (overflowY === 'auto' || overflowY === 'scroll') &&
          ancestor.scrollHeight > ancestor.clientHeight
        ) {
          dismissSwipeRef.current = null;
          return;
        }
      }
      ancestor = ancestor.parentElement;
    }
    dismissStartedInHeaderRef.current = Boolean(element?.closest('header'));
    const touch = event.touches[0];
    dismissSwipeRef.current = { x: touch.clientX, y: touch.clientY, time: performance.now() };
  };

  const handleDismissTouchMove = (event: ReactTouchEvent<HTMLDivElement>) => {
    const start = dismissSwipeRef.current;
    if (!start || event.touches.length !== 1) {
      return;
    }
    const touch = event.touches[0];
    const deltaX = touch.clientX - start.x;
    const deltaY = touch.clientY - start.y;
    if (dismissAxisRef.current === 'none') {
      if (Math.abs(deltaX) < 6 && Math.abs(deltaY) < 6) {
        return;
      }
      if (deltaY > 0 && deltaY > Math.abs(deltaX) * 1.2) {
        const scroll = scrollContainerRef.current;
        if (scroll && scroll.scrollTop > 0 && !dismissStartedInHeaderRef.current) {
          dismissSwipeRef.current = null;
          return;
        }
        dismissAxisRef.current = 'y';
        suppressDismissClickRef.current = true;
      } else {
        dismissAxisRef.current = 'x';
        return;
      }
    }
    if (dismissAxisRef.current !== 'y') {
      return;
    }
    const surface = modalSurfaceRef.current;
    if (!surface) {
      return;
    }
    const offset = getDismissOffset(deltaY);
    surface.style.animation = 'none';
    surface.style.transition = 'none';
    surface.style.willChange = 'transform';
    surface.style.transform = `translate3d(0, ${offset}px, 0)`;
    setModalOverlaySwipeProgress(modalOverlayFor(surface), offset, window.innerHeight || 1);
  };

  const handleDismissTouchEnd = (event: ReactTouchEvent<HTMLDivElement>) => {
    const start = dismissSwipeRef.current;
    dismissSwipeRef.current = null;
    const axis = dismissAxisRef.current;
    dismissAxisRef.current = 'none';
    if (!start || axis !== 'y') {
      return;
    }
    const touch = event.changedTouches[0];
    if (!touch) {
      resetDismissSwipe(true);
      return;
    }
    const deltaY = touch.clientY - start.y;
    const elapsed = Math.max(performance.now() - start.time, 1);
    const offset = getDismissOffset(deltaY);
    const flick = offset >= 24 && offset / elapsed > 0.55;
    if (offset >= 80 || flick) {
      dismissClosingRef.current = true;
      suppressDismissClickRef.current = true;
      handleClose();
      return;
    }
    resetDismissSwipe(true);
  };

  const handleDismissTouchCancel = () => {
    dismissSwipeRef.current = null;
    dismissAxisRef.current = 'none';
    resetDismissSwipe(true);
  };

  const handleDismissClickCapture = (event: ReactMouseEvent<HTMLDivElement>) => {
    if (suppressDismissClickRef.current) {
      event.preventDefault();
      event.stopPropagation();
      suppressDismissClickRef.current = false;
    }
  };

  const {
    sourcesLoading,
    sourcesError,
    activeTab,
    setActiveTab,
    allTabs,
    releasesBySource,
    loadingBySource,
    errorBySource,
    expandedBySource,
    searchStatus,
    formatFilter,
    setFormatFilter,
    languageFilter,
    setLanguageFilter,
    indexerFilter,
    indexerFilterBySource,
    indexerFilterDefaults,
    setIndexerFilter,
    manualQuery,
    setManualQuery,
    resetSubmittedManualQuery,
    showManualQuery,
    toggleManualQuery,
    applyCurrentFilters,
    runManualSearch,
    expandSearch,
    searchActiveTab,
    isIndexerFilterInitialized,
  } = useReleaseSearchSession({
    book,
    contentType,
    defaultReleaseSource,
    defaultAudiobookReleaseSource,
    searchAllSources,
    defaultShowManualQuery,
    bookLanguages,
    defaultLanguages,
  });

  // Keep the pill/highlight immediate, but let the loaded destination list mount
  // after the 260 ms settle. Rendering a cached list on the same frame as the pill
  // animation blocks the main thread mid-transition.
  const [contentTab, setContentTab] = useState(activeTab);
  const sourceControlsLocked = contentTab !== activeTab;
  const contentIndexerFilter = indexerFilterBySource[contentTab] ?? EMPTY_INDEXER_FILTER;
  useDependencyEffect(() => {
    if (contentTab === activeTab) {
      return undefined;
    }
    const targetLoaded = releasesBySource[activeTab]?.releases !== undefined;
    const delay = targetLoaded && !prefersReducedMotion() ? 260 : 0;
    const timer = window.setTimeout(() => {
      setContentTab(activeTab);
    }, delay);
    return () => window.clearTimeout(timer);
  }, [activeTab, contentTab, releasesBySource]);

  const dialogFocus = useDialogFocus();
  const dialogFocusRef = dialogFocus.ref;
  const setModalSurfaceRef = useCallback(
    (element: HTMLDivElement | null) => {
      modalSurfaceRef.current = element;
      return dialogFocusRef(element);
    },
    [dialogFocusRef],
  );
  const scrollContainerRef = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const scroll = scrollContainerRef.current;
    if (scroll) {
      scroll.scrollTop = 0;
    }
    // oxlint-disable-next-line react/exhaustive-effect-dependencies
  }, [book.id]);

  // Sort state - keyed by source name, persisted to localStorage
  // null means "Default" (best title match), undefined means "not set yet"
  const [sortBySource, setSortBySource] = useState<Record<string, SortState | null>>({});
  const [formatSortExpanded, setFormatSortExpanded] = useState(false);
  const formatSortButtonRef = useRef<HTMLButtonElement>(null);
  const formatSortScrollRafRef = useRef<number | null>(null);

  const activeBookId = book?.id;
  const [appliedCombinedSelection, setAppliedCombinedSelection] = useState<{
    bookId: Book['id'] | null;
    phase: CombinedModeConfig['phase'] | null;
    release: Release | null;
  }>({
    bookId: null,
    phase: null,
    release: null,
  });
  if (
    isCombinedMode &&
    (appliedCombinedSelection.bookId !== (activeBookId ?? null) ||
      appliedCombinedSelection.phase !== combinedPhase ||
      appliedCombinedSelection.release !== stagedReleaseForPhase)
  ) {
    setSelectedRelease(stagedReleaseForPhase);
    setAppliedCombinedSelection({
      bookId: activeBookId ?? null,
      phase: combinedPhase,
      release: stagedReleaseForPhase,
    });
  }

  const handleRequestBook = useCallback(async (): Promise<void> => {
    if (!book || !onRequestBook || isRequestingBook) {
      return;
    }
    setIsRequestingBook(true);
    try {
      await onRequestBook(book, contentType);
    } finally {
      setIsRequestingBook(false);
    }
  }, [book, onRequestBook, isRequestingBook, contentType]);

  const tabRefs = useRef<Record<string, HTMLButtonElement | null>>({});
  const indicatorRef = useRef<HTMLDivElement | null>(null);
  const tabIndicatorStyle = useTabIndicator(tabRefs, activeTab, allTabs);
  const tabStripRef = useRef<HTMLDivElement>(null);
  const tabSwipeStartRef = useRef<{ x: number; y: number; time: number } | null>(null);
  const tabSwipeAxisRef = useRef<'none' | 'x' | 'y'>('none');
  const tabSwipeMetricsRef = useRef<Record<string, { left: number; width: number }>>({});
  const indicatorTransition =
    'transform 260ms cubic-bezier(0.22, 1.25, 0.36, 1), width 260ms cubic-bezier(0.22, 1.25, 0.36, 1)';

  // React's touchmove listener is passive, so Safari can cancel a downward sheet drag for
  // native scroll bounce when it starts at the top of the release list.
  useLayoutEffect(() => {
    const surface = modalSurfaceRef.current;
    if (!surface || !isMobile) {
      return undefined;
    }
    const handleNativeTouchMove = (event: TouchEvent) => {
      const start = dismissSwipeRef.current;
      if (!start || dismissClosingRef.current || event.touches.length !== 1) {
        return;
      }
      if (dismissAxisRef.current === 'y') {
        event.preventDefault();
        return;
      }
      if (dismissAxisRef.current !== 'none') {
        return;
      }
      const touch = event.touches[0];
      const deltaX = touch.clientX - start.x;
      const deltaY = touch.clientY - start.y;
      if (Math.abs(deltaX) < 6 && Math.abs(deltaY) < 6) {
        return;
      }
      if (deltaY > 0 && deltaY > Math.abs(deltaX) * 1.2) {
        const scroll = scrollContainerRef.current;
        if (scroll && scroll.scrollTop > 0 && !dismissStartedInHeaderRef.current) {
          return;
        }
        dismissAxisRef.current = 'y';
        suppressDismissClickRef.current = true;
        event.preventDefault();
      }
    };
    surface.addEventListener('touchmove', handleNativeTouchMove, { passive: false });
    return () => surface.removeEventListener('touchmove', handleNativeTouchMove);
  }, [isMobile]);

  // Update the provider indicator directly during drag so the release list never
  // re-renders per move.
  const setIndicatorPosition = (
    fromTab: string,
    toTab: string,
    progress: number,
    animate: boolean,
  ) => {
    const indicator = indicatorRef.current;
    const fromButton = tabRefs.current[fromTab];
    const toButton = tabRefs.current[toTab];
    const container = fromButton?.parentElement;
    if (!indicator || !fromButton || !toButton || !container) {
      return;
    }
    const measure = (button: HTMLButtonElement) => {
      const containerRect = container.getBoundingClientRect();
      const buttonRect = button.getBoundingClientRect();
      return { left: buttonRect.left - containerRect.left, width: buttonRect.width };
    };
    const metrics = tabSwipeMetricsRef.current;
    const from = metrics[fromTab] ?? measure(fromButton);
    const to = metrics[toTab] ?? measure(toButton);
    const p = Math.min(1, Math.max(0, progress));
    const left = from.left * (1 - p) + to.left * p;
    const width = from.width * (1 - p) + to.width * p;
    indicator.style.transition = animate && !prefersReducedMotion() ? indicatorTransition : 'none';
    indicator.style.transform = `translate3d(${left}px, 0, 0)`;
    indicator.style.width = `${width}px`;
  };

  // The strip's scrollbar is hidden, so bring the selected tab fully into view. This sets
  // the strip's own scrollLeft: scrollIntoView would also scroll the modal vertically.
  const selectTab = (name: string, tab: HTMLButtonElement) => {
    setActiveTab(name);
    const strip = tabStripRef.current;
    strip?.scrollTo({
      left: tab.offsetLeft - (strip.clientWidth - tab.offsetWidth) / 2,
      behavior: 'smooth',
    });
  };

  const handleTabSwipeStart = (event: ReactTouchEvent<HTMLDivElement>) => {
    tabSwipeAxisRef.current = 'none';
    tabSwipeMetricsRef.current = {};
    if (event.touches.length !== 1 || selectedRelease) {
      tabSwipeStartRef.current = null;
      return;
    }
    const target = event.target;
    const element = target instanceof Element ? target : null;
    if (
      element?.closest(
        'button, a, input, select, textarea, [role="button"], [role="slider"], [data-no-swipe]',
      )
    ) {
      tabSwipeStartRef.current = null;
      return;
    }
    const firstButton = Object.values(tabRefs.current).find(
      (b): b is HTMLButtonElement => b !== null,
    );
    const containerRect = firstButton?.parentElement?.getBoundingClientRect();
    if (containerRect) {
      const metrics: Record<string, { left: number; width: number }> = {};
      for (const [name, button] of Object.entries(tabRefs.current)) {
        if (!button) continue;
        const rect = button.getBoundingClientRect();
        metrics[name] = { left: rect.left - containerRect.left, width: rect.width };
      }
      tabSwipeMetricsRef.current = metrics;
    }
    const touch = event.touches[0];
    tabSwipeStartRef.current = { x: touch.clientX, y: touch.clientY, time: performance.now() };
  };

  const handleTabSwipeMove = (event: ReactTouchEvent<HTMLDivElement>) => {
    const start = tabSwipeStartRef.current;
    if (!start || event.touches.length !== 1) {
      return;
    }
    if (tabSwipeAxisRef.current === 'y') {
      return;
    }
    const touch = event.touches[0];
    const deltaX = touch.clientX - start.x;
    const deltaY = touch.clientY - start.y;
    if (tabSwipeAxisRef.current === 'none') {
      if (Math.abs(deltaX) < 6 && Math.abs(deltaY) < 6) {
        return;
      }
      if (Math.abs(deltaX) > Math.abs(deltaY) * 1.2) {
        tabSwipeAxisRef.current = 'x';
      } else {
        tabSwipeAxisRef.current = 'y';
        tabSwipeStartRef.current = null;
        return;
      }
    }
    const currentIndex = allTabs.findIndex((tab) => tab.name === activeTab);
    const nextTab = allTabs[currentIndex + (deltaX < 0 ? 1 : -1)]?.name;
    if (currentIndex >= 0 && nextTab) {
      const progress = Math.min(1, Math.abs(deltaX) / 72);
      setIndicatorPosition(activeTab, nextTab, progress, false);
    }
  };

  const handleTabSwipeEnd = (event: ReactTouchEvent<HTMLDivElement>) => {
    const start = tabSwipeStartRef.current;
    tabSwipeStartRef.current = null;
    const axis = tabSwipeAxisRef.current;
    tabSwipeAxisRef.current = 'none';
    if (!start) {
      setIndicatorPosition(activeTab, activeTab, 1, true);
      return;
    }
    const touch = event.changedTouches[0];
    const currentIndex = allTabs.findIndex((tab) => tab.name === activeTab);
    if (currentIndex < 0 || !touch) {
      setIndicatorPosition(activeTab, activeTab, 1, true);
      return;
    }
    const deltaX = touch.clientX - start.x;
    const deltaY = touch.clientY - start.y;
    const elapsed = Math.max(performance.now() - start.time, 1);
    const horizontal = axis === 'x' || Math.abs(deltaX) >= Math.abs(deltaY) * 1.5;
    const flick = Math.abs(deltaX) >= 20 && Math.abs(deltaX) / elapsed > 0.5;
    const passed = horizontal && elapsed <= 800 && (Math.abs(deltaX) >= 36 || flick);
    const nextTab = passed ? allTabs[currentIndex + (deltaX < 0 ? 1 : -1)]?.name : undefined;
    setIndicatorPosition(nextTab ?? activeTab, nextTab ?? activeTab, 1, true);
    if (nextTab) {
      const button = tabRefs.current[nextTab];
      if (button) {
        selectTab(nextTab, button);
      } else {
        setActiveTab(nextTab);
      }
    }
  };

  const handleTabSwipeCancel = () => {
    tabSwipeStartRef.current = null;
    tabSwipeAxisRef.current = 'none';
    setIndicatorPosition(activeTab, activeTab, 1, true);
  };

  // Get unique formats from current releases for filter dropdown
  // Only show formats that are in the supported list
  const availableFormats = useMemo(() => {
    const releases = releasesBySource[contentTab]?.releases || [];
    const formats = new Set<string>();
    const effectiveLower = new Set(effectiveFormats.map((f) => f.toLowerCase()));

    releases.forEach((r) => {
      const releaseFormats = getReleaseFormats(r);
      releaseFormats.forEach((fmt) => {
        // Only include formats that are in the supported list
        if (effectiveLower.has(fmt)) {
          formats.add(fmt);
        }
      });
    });
    return Array.from(formats).toSorted();
  }, [releasesBySource, contentTab, effectiveFormats]);

  // Build select options for format filter
  const formatOptions = useMemo(() => {
    const options = [{ value: '', label: 'All Formats' }];
    availableFormats.forEach((fmt) => {
      options.push({ value: fmt, label: fmt.toUpperCase() });
    });
    return options;
  }, [availableFormats]);

  // Get available indexers for filter dropdown
  // Prefer available_indexers from column config (all enabled Prowlarr indexers),
  // fall back to unique indexers from results if not provided
  const availableIndexers = useMemo(() => {
    // Use column config's available_indexers if provided (e.g., from Prowlarr)
    const configIndexers = releasesBySource[contentTab]?.column_config?.available_indexers;
    if (configIndexers && configIndexers.length > 0) {
      return configIndexers;
    }
    // Fall back to indexers found in results
    const releases = releasesBySource[contentTab]?.releases || [];
    const indexers = new Set<string>();
    releases.forEach((r) => {
      if (r.indexer) {
        indexers.add(r.indexer);
      }
    });
    return Array.from(indexers).toSorted();
  }, [releasesBySource, contentTab]);

  // Resolve language filter to actual language codes for filtering
  const resolvedLanguageCodes = useMemo(() => {
    return getLanguageFilterValues(languageFilter, bookLanguages, defaultLanguages);
  }, [languageFilter, bookLanguages, defaultLanguages]);

  // Build language normalizer for release filtering (handles both codes like "en" and names like "English")
  const languageNormalizer = useMemo(() => {
    return buildLanguageNormalizer(bookLanguages);
  }, [bookLanguages]);

  // Get column config from response or use default (moved before filteredReleases for sorting)
  const columnConfig = useMemo((): ReleaseColumnConfig => {
    const response = releasesBySource[contentTab];
    if (response?.column_config) {
      return response.column_config;
    }
    return DEFAULT_COLUMN_CONFIG;
  }, [releasesBySource, contentTab]);

  // Get sortable columns from column config
  const sortableColumns = useMemo(() => {
    return columnConfig.columns.filter((col) => col.sortable) || [];
  }, [columnConfig]);

  // Build unified list of all sort options (from sortable columns + extra_sort_options)
  const allSortOptions = useMemo(() => {
    const fromColumns = sortableColumns.map((col) => ({
      label: col.label,
      sortKey: col.sort_key || col.key,
      defaultDirection: inferDefaultDirection(col.render_type),
    }));
    const fromExtra = (columnConfig.extra_sort_options || []).map((opt) => ({
      label: opt.label,
      sortKey: opt.sort_key,
      defaultDirection: opt.default_direction ?? ('desc' as const),
    }));
    return [...fromColumns, ...fromExtra];
  }, [sortableColumns, columnConfig.extra_sort_options]);

  const isValidSortForCurrentResults = useCallback(
    (sort: SortState | null): boolean => {
      if (!sort) return false;

      if (sort.key === FORMAT_SORT_KEY) {
        return !!sort.value && availableFormats.includes(sort.value);
      }

      return allSortOptions.some((opt) => opt.sortKey === sort.key);
    },
    [availableFormats, allSortOptions],
  );

  // Get current sort state for active tab (from state, localStorage, or default to null = best match)
  const currentSort = useMemo((): SortState | null => {
    // Check state first - explicit null means "Default" was selected
    if (contentTab in sortBySource) {
      const inMemory = sortBySource[contentTab];
      return inMemory === null || isValidSortForCurrentResults(inMemory) ? inMemory : null;
    }
    // Check localStorage
    const saved = getSavedSort(contentTab);
    if (isValidSortForCurrentResults(saved)) {
      return saved;
    }
    // Default to null (best-match sorting)
    return null;
  }, [contentTab, sortBySource, isValidSortForCurrentResults]);

  // Handle sort change - null means "Default" (best title match), otherwise toggle direction or set new column
  const handleSortChange = useCallback(
    (sortKey: string | null, defaultDirection: 'asc' | 'desc', value?: string) => {
      if (sortKey === null) {
        // "Default" selected - use best-match sorting
        setSortBySource((prev) => {
          const next = { ...prev };
          delete next[contentTab];
          return next;
        });
        clearSort(contentTab);
        return;
      }

      const currentState = sortBySource[contentTab] ?? currentSort;
      let newState: SortState;

      const isSameSort =
        currentState && currentState.key === sortKey && currentState.value === value;
      if (isSameSort) {
        // Same key+value - toggle direction
        newState = {
          key: sortKey,
          direction: currentState.direction === 'asc' ? 'desc' : 'asc',
          ...(value !== undefined && { value }),
        };
      } else {
        // New key or different value - use provided default direction
        newState = {
          key: sortKey,
          direction: defaultDirection,
          ...(value !== undefined && { value }),
        };
      }

      setSortBySource((prev) => ({ ...prev, [contentTab]: newState }));
      saveSort(contentTab, newState);
    },
    [contentTab, sortBySource, currentSort],
  );

  // Filter and sort releases based on settings and user selection
  const { filteredReleases, hiddenBySupportedFormat } = useMemo(() => {
    const releases = releasesBySource[contentTab]?.releases || [];
    const effectiveLower = new Set(effectiveFormats.map((f) => f.toLowerCase()));
    const supportsIndexerFilter = columnConfig.supported_filters?.includes('indexer');
    const selectedFormat = formatFilter.toLowerCase();

    const matchingFilters = releases.filter((r) => {
      // Language filtering - use r.language when provided by enriched indexers
      // Releases with no language (null/undefined) always pass
      const releaseLang = r.language;
      if (
        !releaseLanguageMatchesFilter(
          releaseLang,
          resolvedLanguageCodes ?? defaultLanguages,
          languageNormalizer,
        )
      ) {
        return false;
      }

      // Indexer filtering - empty array means show all
      if (supportsIndexerFilter && contentIndexerFilter.length > 0 && r.indexer) {
        if (!contentIndexerFilter.includes(r.indexer)) {
          return false;
        }
      }

      return true;
    });

    let filtered = matchingFilters.filter((r) => {
      const releaseFormats = getReleaseFormats(r);
      if (formatFilter) return releaseFormats.includes(selectedFormat);
      return releaseFormats.length === 0 || releaseFormats.some((fmt) => effectiveLower.has(fmt));
    });
    const formatsExcludedReleases = !formatFilter && filtered.length < matchingFilters.length;

    // Then, sort by explicit column/format, or default to book-title relevance with exact author boost
    if (currentSort?.key === FORMAT_SORT_KEY && currentSort.value) {
      filtered = sortReleasesByFormat(filtered, currentSort.value, currentSort.direction);
    } else if (currentSort && allSortOptions.length > 0) {
      filtered = sortReleases(filtered, currentSort.key, currentSort.direction);
    } else {
      const responseBook = releasesBySource[contentTab]?.book;
      const titleCandidates = getBookTitleCandidates(book, responseBook);
      const authorCandidates = getBookAuthorCandidates(book, responseBook);
      filtered = sortReleasesByBookMatch(filtered, titleCandidates, authorCandidates);
    }

    return { filteredReleases: filtered, hiddenBySupportedFormat: formatsExcludedReleases };
  }, [
    releasesBySource,
    contentTab,
    formatFilter,
    resolvedLanguageCodes,
    effectiveFormats,
    defaultLanguages,
    languageNormalizer,
    contentIndexerFilter,
    currentSort,
    allSortOptions,
    columnConfig,
    book,
  ]);

  const getReleaseActionMode = useCallback(
    (release: Release): RequestPolicyMode => {
      if (!getPolicyModeForSource) {
        return 'download';
      }
      return getPolicyModeForSource(release.source, contentType);
    },
    [getPolicyModeForSource, contentType],
  );

  // Get button state for a release row (queue state + policy mode).
  const getButtonState = useCallback(
    (release: Release): ButtonStateInfo => {
      const releaseId = release.source_id;
      const mode = getReleaseActionMode(release);
      // Check error first
      if (currentStatus.error && currentStatus.error[releaseId]) {
        if (mode === 'request_release') {
          return { text: 'Request', state: 'download' };
        }
        if (mode === 'blocked' || mode === 'request_book') {
          return { text: 'Unavailable', state: 'blocked' };
        }
        return failedDownloadButtonState(currentStatus.error[releaseId]);
      }
      // Check completed
      if (currentStatus.complete && currentStatus.complete[releaseId]) {
        return { text: 'Downloaded', state: 'complete' };
      }
      // Check in-progress states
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
      if (mode === 'request_release') {
        return { text: 'Request', state: 'download' };
      }
      if (mode === 'blocked' || mode === 'request_book') {
        return { text: 'Unavailable', state: 'blocked' };
      }
      return { text: 'Download', state: 'download' };
    },
    [currentStatus, getReleaseActionMode],
  );

  // Handle row action based on resolved policy mode.
  const handleReleaseAction = useCallback(
    async (release: Release): Promise<void> => {
      if (!book || contentTab !== activeTab) {
        return;
      }

      // In combined mode, clicking a row selects it (don't download)
      if (isCombinedMode) {
        const mode = getReleaseActionMode(release);
        if (mode === 'blocked' || mode === 'request_book') {
          return;
        }
        setSelectedRelease(release);
        return;
      }

      const mode = getReleaseActionMode(release);
      if (mode === 'download') {
        // Look at the release's files before queueing so a whole-series pack can be
        // reviewed and filed as separate books instead of one mangled item.
        let inspected = false;
        let plan: PackPlan | null = null;
        let inspectedFiles: InspectReleaseResponse['files'] = [];
        let reason: string | null = null;
        try {
          const inspection = await inspectRelease(
            buildReleaseDownloadPayload(book, release, contentType),
          );
          inspected = inspection.inspected;
          plan = inspection.plan;
          inspectedFiles = inspection.files;
          reason = inspection.reason;
        } catch (error) {
          console.error('Release inspection failed:', error);
        }
        if (inspected && plan?.is_pack) {
          setPackReview({ release, plan, books: plan.books });
          return;
        }
        if (inspected && chooseFormats && plan) {
          const groups = groupFilesByFormat(
            inspectedFiles,
            new Set(plan.books.flatMap((planBook) => planBook.files)),
          );
          if (groups.length > 1) {
            setFormatReview({ release, groups });
            return;
          }
        }
        // Not a pack (or couldn't be inspected): queue exactly as before. A release we
        // couldn't inspect might still be an unnoticed pack, so leave a console breadcrumb
        // rather than interrupting the user; the multi-book toggle forces the split.
        if (!inspected && !multiBook) {
          console.warn(
            `Could not inspect release "${release.title}" before download${
              reason ? `: ${reason}` : ''
            }. If it contains several books, enable the multi-book pack toggle.`,
          );
        }
        await onDownload(book, release, contentType, multiBook ? { multiBook: true } : {});
        onDownloadSuccess?.();
        handleClose();
        return;
      }
      if (mode === 'request_release') {
        if (onRequestRelease) {
          await onRequestRelease(book, release, contentType);
          handleClose();
        }
      }
    },
    [
      book,
      isCombinedMode,
      getReleaseActionMode,
      onDownload,
      onDownloadSuccess,
      onRequestRelease,
      contentType,
      handleClose,
      multiBook,
      chooseFormats,
      contentTab,
      activeTab,
    ],
  );

  const handleFormatConfirm = useCallback(
    async (ignoredFiles: string[]): Promise<void> => {
      if (!book || !formatReview) {
        return;
      }
      setPackSubmitting(true);
      try {
        await onDownload(book, formatReview.release, contentType, { ignoredFiles });
        onDownloadSuccess?.();
        handleClose();
      } finally {
        setPackSubmitting(false);
      }
    },
    // oxlint-disable-next-line react/memo-dependencies
    [book, formatReview, onDownload, onDownloadSuccess, contentType, handleClose],
  );

  const handlePackConfirm = useCallback(
    async (books: PackBook[] | null, ignoredFiles: string[] = []): Promise<void> => {
      if (!book || !packReview) {
        return;
      }
      setPackSubmitting(true);
      try {
        await onDownload(
          book,
          packReview.release,
          contentType,
          books ? { multiBook: true, bookPlan: toBookPlanPayload(books), ignoredFiles } : {},
        );
        onDownloadSuccess?.();
        handleClose();
      } finally {
        setPackSubmitting(false);
      }
    },
    // Same as handleRequestBook above: the body reads `onDownload`, `contentType` and
    // `handleClose`, so they stay in the list whatever the advisory infers.
    // oxlint-disable-next-line react/memo-dependencies
    [book, packReview, onDownload, onDownloadSuccess, contentType, handleClose],
  );

  const titleId = `release-modal-title-${book.id}`;

  const currentTabLoading = loadingBySource[contentTab] ?? false;
  const currentTabError = errorBySource[contentTab] ?? null;
  const hasActiveTab = contentTab.length > 0;
  const currentTabUnsearched =
    hasActiveTab &&
    releasesBySource[contentTab] === undefined &&
    !currentTabLoading &&
    !currentTabError;
  const isInitialLoading = hasActiveTab && currentTabLoading;
  // Keep these controls mounted and merely disable them per source so switching
  // providers never changes the toolbar's button count or reflows it mid-animation.
  const sortAvailable = allSortOptions.length > 0 || availableFormats.length > 1;
  const filterAvailable =
    (columnConfig.supported_filters?.includes('format') && availableFormats.length > 0) ||
    (columnConfig.supported_filters?.includes('language') && bookLanguages.length > 0) ||
    (columnConfig.supported_filters?.includes('indexer') && availableIndexers.length > 1);
  let combinedFooterEbookMode = combinedEbookMode;
  if (combinedPhase === 'ebook') {
    combinedFooterEbookMode = selectedRelease
      ? getReleaseActionMode(selectedRelease)
      : combinedEbookMode;
  } else if (stagedEbookRelease) {
    combinedFooterEbookMode = getReleaseActionMode(stagedEbookRelease);
  }

  let combinedFooterAudiobookMode = combinedAudiobookMode;
  if (combinedPhase === 'audiobook') {
    combinedFooterAudiobookMode = selectedRelease
      ? getReleaseActionMode(selectedRelease)
      : combinedAudiobookMode;
  } else if (stagedAudiobookRelease) {
    combinedFooterAudiobookMode = getReleaseActionMode(stagedAudiobookRelease);
  }

  const hasCombinedEbookAction =
    combinedPhase === 'ebook'
      ? selectedRelease !== null
      : stagedEbookRelease !== null || combinedFooterEbookMode === 'request_book';
  const hasCombinedAudiobookAction =
    combinedPhase === 'audiobook'
      ? selectedRelease !== null
      : stagedAudiobookRelease !== null || combinedFooterAudiobookMode === 'request_book';
  const hasCombinedActionOutsideCurrentPhase =
    combinedPhase === 'ebook' ? hasCombinedAudiobookAction : hasCombinedEbookAction;
  const canCompleteCombinedAction =
    selectedRelease !== null || hasCombinedActionOutsideCurrentPhase;
  const currentCombinedPhaseLabel = combinedPhase === 'ebook' ? 'Book' : 'Audiobook';
  const nextCombinedPhaseLabel = combinedPhase === 'ebook' ? 'Audiobook' : 'Book';
  let emptyStateMessage = 'No releases found for this book.';
  if (formatFilter) {
    emptyStateMessage = `No ${formatFilter.toUpperCase()} releases found. Try a different format.`;
  } else if (hiddenBySupportedFormat) {
    emptyStateMessage = 'Matching releases were hidden because their formats are not enabled.';
  } else if (isCombinedMode) {
    emptyStateMessage = `No ${currentCombinedPhaseLabel.toLowerCase()} releases found.`;
  }
  let modalAnimationClassName = '';
  if (isClosing) {
    modalAnimationClassName = 'settings-modal-exit';
  } else if (animateEnter) {
    modalAnimationClassName = isMobile ? 'mobile-modal-enter' : 'settings-modal-enter';
  } else {
    modalAnimationClassName = 'release-modal-no-step-animation';
  }
  const canClearEbookSelection =
    combinedPhase === 'ebook' ? selectedRelease !== null : stagedEbookRelease !== null;
  const canClearAudiobookSelection =
    combinedPhase === 'audiobook' ? selectedRelease !== null : stagedAudiobookRelease !== null;
  const clearEbookSelection = canClearEbookSelection
    ? () => {
        if (combinedPhase === 'ebook') {
          setSelectedRelease(null);
        }
        onCombinedClearSelection?.('ebook');
      }
    : undefined;
  const clearAudiobookSelection = canClearAudiobookSelection
    ? () => {
        if (combinedPhase === 'audiobook') {
          setSelectedRelease(null);
        }
        onCombinedClearSelection?.('audiobook');
      }
    : undefined;

  const modal = (
    <div
      className={`modal-overlay active sm:px-6 sm:py-6 ${isClosing ? 'modal-overlay-exit' : 'modal-overlay-enter'}`}
      style={{ zIndex: overlayZIndex }}
    >
      <button
        type="button"
        className="absolute inset-0 border-0 bg-transparent p-0"
        onClick={handleClose}
        tabIndex={-1}
        aria-label="Close release modal"
      />
      <div
        ref={setModalSurfaceRef}
        tabIndex={dialogFocus.tabIndex}
        data-release-modal-surface
        onTouchStart={handleDismissTouchStart}
        onTouchMove={handleDismissTouchMove}
        onTouchEnd={handleDismissTouchEnd}
        onTouchCancel={handleDismissTouchCancel}
        onClickCapture={handleDismissClickCapture}
        className={`details-container relative z-10 h-full w-full sm:h-auto ${modalAnimationClassName}`}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
      >
        <div className="flex h-full flex-col overflow-hidden rounded-none border-0 border-(--border-muted) bg-(--panel-bg) text-(--text) shadow-none sm:h-[90vh] sm:max-h-[90vh] sm:rounded-2xl sm:border sm:shadow-2xl">
          {/* Header */}
          <header className="relative flex items-start gap-3 border-b border-(--border-muted) px-4 py-3 sm:px-5 sm:py-4">
            <SwipeDownGrabber label="Dismiss releases" onDismiss={handleClose} />
            {/* Mobile: static thumbnail always visible */}
            {!isRequestMode && (
              <div className="shrink-0 sm:hidden">
                {coverPreview ? (
                  <img
                    key={coverPreview}
                    src={coverPreview}
                    onError={onCoverError}
                    alt=""
                    width={book.cover_aspect === 'square' ? 48 : 40}
                    height={56}
                    className={`rounded-sm object-cover shadow-md ${book.cover_aspect === 'square' ? 'object-center' : 'object-top'}`}
                    style={{
                      width: book.cover_aspect === 'square' ? 48 : 40,
                      height: 56,
                      minWidth: book.cover_aspect === 'square' ? 48 : 40,
                    }}
                  />
                ) : (
                  <div
                    className="flex items-center justify-center rounded-sm border border-dashed border-(--border-muted) bg-(--panel-bg)/60 text-[7px] text-zinc-500"
                    style={{
                      width: book.cover_aspect === 'square' ? 48 : 40,
                      height: 56,
                      minWidth: book.cover_aspect === 'square' ? 48 : 40,
                    }}
                  >
                    No cover
                  </div>
                )}
              </div>
            )}
            {/* Desktop: animated thumbnail that appears when scrolling */}
            {!isRequestMode && (
              <div
                className="hidden shrink-0 overflow-hidden transition-[width,margin] duration-300 ease-out sm:block"
                style={{
                  width: book.cover_aspect === 'square' ? 68 : 46,
                  marginRight: 0,
                }}
              >
                <div className="transition-opacity duration-300 ease-out" style={{ opacity: 1 }}>
                  {coverPreview ? (
                    <img
                      key={coverPreview}
                      src={coverPreview}
                      onError={onCoverError}
                      alt=""
                      width={book.cover_aspect === 'square' ? 68 : 46}
                      height={68}
                      className={`rounded-sm object-cover shadow-md ${book.cover_aspect === 'square' ? 'object-center' : 'object-top'}`}
                      style={{
                        width: book.cover_aspect === 'square' ? 68 : 46,
                        height: 68,
                        minWidth: book.cover_aspect === 'square' ? 68 : 46,
                      }}
                    />
                  ) : (
                    <div
                      className="flex items-center justify-center rounded-sm border border-dashed border-(--border-muted) bg-(--panel-bg)/60 text-[7px] text-zinc-500"
                      style={{
                        width: book.cover_aspect === 'square' ? 68 : 46,
                        height: 68,
                        minWidth: book.cover_aspect === 'square' ? 68 : 46,
                      }}
                    >
                      No cover
                    </div>
                  )}
                </div>
              </div>
            )}
            <div className="min-w-0 flex-1 space-y-1">
              <p className="text-xs font-semibold tracking-wider text-zinc-500 uppercase opacity-70 dark:text-zinc-400">
                {isCombinedMode ? combinedStepLabel : 'Releases'}
              </p>
              <h3 id={titleId} className="truncate text-base leading-snug font-semibold sm:text-lg">
                {book.provider === 'manual' ? 'Manual Query' : book.title || 'Untitled'}
              </h3>
              {!isRequestMode && (
                <p className="truncate text-xs text-zinc-600 sm:text-sm dark:text-zinc-300">
                  {book.author || 'Unknown author'}
                </p>
              )}
            </div>
            <div className="flex shrink-0 items-center gap-1.5 sm:gap-2">
              {!isCombinedMode && onOpenDetails && (
                <button
                  type="button"
                  onClick={() => onOpenDetails(book)}
                  aria-label="Book info"
                  title="Book info"
                  className="release-secondary-control relative inline-flex h-11 w-11 shrink-0 items-center justify-center gap-1 rounded-lg border border-(--border-muted) bg-(--bg-soft) text-xs font-semibold text-emerald-700 transition-none focus:outline-hidden focus-visible:ring-2 focus-visible:ring-emerald-500/50 sm:h-9 sm:w-auto sm:px-3 sm:text-sm dark:text-emerald-300"
                >
                  <svg
                    className="h-4 w-4 shrink-0"
                    fill="none"
                    stroke="currentColor"
                    viewBox="0 0 24 24"
                    strokeWidth={1.5}
                    aria-hidden="true"
                  >
                    <path
                      strokeLinecap="round"
                      strokeLinejoin="round"
                      d="M11.25 11.25l.041-.02a.75.75 0 011.063.852l-.708 2.836a.75.75 0 001.063.853l.041-.021M21 12a9 9 0 11-18 0 9 9 0 0118 0zm-9-3.75h.008v.008H12V8.25z"
                    />
                  </svg>
                  <span className="hidden sm:inline">Info</span>
                </button>
              )}
              {!isCombinedMode && onRequestBook && (
                <button
                  type="button"
                  onClick={() => {
                    void handleRequestBook();
                  }}
                  disabled={isRequestingBook}
                  aria-label={isRequestingBook ? 'Adding to requests' : 'Add to requests'}
                  title={isRequestingBook ? 'Adding to requests' : 'Add to requests'}
                  className="release-primary-control relative inline-flex h-11 w-11 shrink-0 items-center justify-center gap-1.5 rounded-lg bg-emerald-600 text-white transition-none focus:outline-hidden focus-visible:ring-2 focus-visible:ring-emerald-500/50 disabled:cursor-not-allowed disabled:opacity-60 sm:h-9 sm:w-auto sm:px-3 sm:text-sm"
                >
                  <svg
                    className="h-4 w-4 shrink-0"
                    fill="none"
                    stroke="currentColor"
                    viewBox="0 0 24 24"
                    strokeWidth={2}
                    aria-hidden="true"
                  >
                    <path strokeLinecap="round" strokeLinejoin="round" d="M12 4.5v15m7.5-7.5h-15" />
                  </svg>
                  <span className="hidden sm:inline">
                    {isRequestingBook ? 'Adding...' : 'Add to requests'}
                  </span>
                </button>
              )}
              <button
                type="button"
                onClick={handleClose}
                className="release-icon-control relative inline-flex h-11 w-11 items-center justify-center rounded-full text-gray-500 transition-none after:absolute after:-inset-1 after:content-[''] focus:outline-hidden focus-visible:ring-2 focus-visible:ring-sky-500/50 sm:h-10 sm:w-10 dark:text-gray-400"
                aria-label="Close"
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

          {/* Scrollable content */}
          <div
            ref={scrollContainerRef}
            className="min-h-0 flex-1 overflow-y-auto"
            onTouchStart={handleTabSwipeStart}
            onTouchMove={handleTabSwipeMove}
            onTouchEnd={handleTabSwipeEnd}
            onTouchCancel={handleTabSwipeCancel}
          >
            {/* Source tabs + filters - sticky within scroll container */}
            <div className="sticky top-0 z-10 border-b border-(--border-muted) bg-(--panel-bg)">
              {sourcesLoading && (
                <div className="flex gap-1 px-5 py-2">
                  <div className="skeleton-shimmer h-10 w-32 animate-pulse rounded-sm" />
                </div>
              )}
              {!sourcesLoading && allTabs.length === 0 && (
                <div className="px-5 py-3 text-sm text-zinc-500 dark:text-zinc-400">
                  {sourcesError || 'No release sources are available for this book.'}
                </div>
              )}
              {!sourcesLoading && allTabs.length > 0 && (
                <div
                  className={`flex items-center px-4 pt-1.5 sm:px-5 sm:py-0 ${allTabs.length > 1 ? 'flex-wrap sm:flex-nowrap' : ''}`}
                >
                  {/* Tabs - scrollable on narrow screens. With more than one source they get
                      their own row on phones, because the controls would otherwise leave
                      them about 110px. */}
                  <div
                    ref={tabStripRef}
                    className={`scrollbar-hide min-w-0 flex-1 overflow-x-auto ${allTabs.length > 1 ? 'basis-full sm:basis-0' : ''}`}
                  >
                    <div className="relative flex gap-1">
                      {/* Sliding underline */}
                      <div
                        ref={indicatorRef}
                        className="pointer-events-none absolute bottom-0 left-0 h-0.5 bg-(--selection-bg)"
                        style={{
                          transform: `translate3d(${tabIndicatorStyle.left}px, 0, 0)`,
                          width: tabIndicatorStyle.width,
                          transition: prefersReducedMotion() ? 'none' : indicatorTransition,
                        }}
                      />
                      {allTabs.map((tab) => (
                        <button
                          key={tab.name}
                          type="button"
                          ref={(el) => {
                            tabRefs.current[tab.name] = el;
                          }}
                          onClick={(event) => selectTab(tab.name, event.currentTarget)}
                          className={`relative z-10 min-h-11 rounded-t-xl border-b-2 border-transparent px-3 py-2 text-xs font-medium whitespace-nowrap transition-none focus:outline-hidden focus-visible:ring-2 focus-visible:ring-emerald-500/50 sm:min-h-10 sm:px-4 sm:text-sm ${
                            activeTab === tab.name
                              ? 'text-emerald-700 dark:text-emerald-300'
                              : 'release-tab-control text-zinc-600 dark:text-zinc-400'
                          }`}
                          aria-label={tab.displayName || tab.name}
                          title={tab.displayName || tab.name}
                        >
                          <span className="sm:hidden">
                            {getShortReleaseTabLabel(tab.displayName || tab.name)}
                          </span>
                          <span className="hidden sm:inline">{tab.displayName || tab.name}</span>
                        </button>
                      ))}
                    </div>
                  </div>
                  {allTabs.length > 1 && (
                    <div
                      aria-hidden="true"
                      className="-mx-4 basis-[calc(100%+2rem)] border-b border-(--border-muted) sm:hidden"
                    />
                  )}

                  {/* Results count from release sources. Deliberately not flex-1: a
                      second growing child would halve the scrollable tab strip beside
                      it, and it would claim that space even on tabs whose source
                      reports no total (only direct_download does). Hidden below sm:
                      the label is ~150px and the full-screen mobile modal has no room
                      for it without pushing the tabs out of reach. */}
                  <div className="hidden flex-none justify-center sm:flex">
                    {(() => {
                      const searchInfo = releasesBySource[contentTab]?.search_info?.[contentTab];
                      const totalCount = searchInfo?.total_results;
                      if (totalCount === undefined || totalCount === null || totalCount === 0)
                        return null;
                      const isCapped = totalCount === '500+';
                      const totalCountNum = isCapped ? 500 : Number(totalCount);
                      // AA-style: show page range + total
                      if (totalCountNum === 1) {
                        return (
                          <span className="mx-2 shrink-0 text-xs whitespace-nowrap text-gray-500 dark:text-gray-400">
                            Result 1 (1 Total)
                          </span>
                        );
                      }
                      const shownEnd = Math.min(totalCountNum, 50);
                      const totalStr = isCapped ? '500+' : String(totalCountNum);
                      return (
                        <span className="mx-2 shrink-0 text-xs whitespace-nowrap text-gray-500 dark:text-gray-400">
                          Results 1-{shownEnd} ({totalStr} Total)
                        </span>
                      );
                    })()}
                  </div>

                  {/* Right: Controls */}
                  <div className="flex w-full items-center justify-end gap-2 px-0 py-1.5 sm:ml-auto sm:w-auto sm:justify-end sm:gap-2">
                    {/* Multi-book pack toggle (desktop; compact screens use Options) */}
                    {!isCompactToolbar && !isCombinedMode && (
                      <button
                        type="button"
                        onClick={() => setMultiBook((prev) => !prev)}
                        className={`release-toolbar-control relative inline-flex h-9 w-full min-w-0 flex-1 basis-0 items-center justify-center gap-1 rounded-lg border px-0.5 text-xs font-medium transition-none after:absolute after:inset-x-0 after:-inset-y-1 after:content-[''] focus:outline-hidden focus-visible:ring-2 focus-visible:ring-emerald-500/50 sm:w-auto sm:flex-none sm:gap-1.5 sm:px-2.5 sm:text-sm ${
                          multiBook
                            ? 'border-(--accent-soft-border) bg-(--accent-soft) text-(--accent-text)'
                            : 'border-(--border-muted) text-(--text)'
                        }`}
                        data-active={multiBook}
                        aria-label="Multi-book pack"
                        aria-pressed={multiBook}
                        title="Multi-book pack: file each subfolder (or each file) as a separate book. Only needed when a release can't be inspected before download."
                      >
                        <svg
                          className="h-4 w-4 shrink-0"
                          fill="none"
                          stroke="currentColor"
                          viewBox="0 0 24 24"
                          strokeWidth={1.5}
                          aria-hidden="true"
                        >
                          <path
                            strokeLinecap="round"
                            strokeLinejoin="round"
                            d="M6.429 9.75 2.25 12l4.179 2.25m0-4.5 5.571 3 5.571-3m-11.142 0L2.25 7.5 12 2.25l9.75 5.25-4.179 2.25m0 0L21.75 12l-4.179 2.25m0 0 4.179 2.25L12 21.75 2.25 16.5l4.179-2.25m11.142 0-5.571 3-5.571-3"
                          />
                        </svg>
                        <span className="truncate">Split</span>
                      </button>
                    )}

                    {/* Format picker toggle (desktop; compact screens use Options) */}
                    {!isCompactToolbar && !isCombinedMode && (
                      <button
                        type="button"
                        onClick={() => setChooseFormats((prev) => !prev)}
                        className={`release-toolbar-control relative inline-flex h-9 w-full min-w-0 flex-1 basis-0 items-center justify-center gap-1 rounded-lg border px-0.5 text-xs font-medium transition-none after:absolute after:inset-x-0 after:-inset-y-1 after:content-[''] focus:outline-hidden focus-visible:ring-2 focus-visible:ring-emerald-500/50 sm:w-auto sm:flex-none sm:gap-1.5 sm:px-2.5 sm:text-sm ${
                          chooseFormats
                            ? 'border-(--accent-soft-border) bg-(--accent-soft) text-(--accent-text)'
                            : 'border-(--border-muted) text-(--text)'
                        }`}
                        data-active={chooseFormats}
                        aria-label="Choose formats"
                        aria-pressed={chooseFormats}
                        title="Choose formats: when a release has several formats, pick which ones to download."
                      >
                        <svg
                          className="h-4 w-4 shrink-0"
                          fill="none"
                          stroke="currentColor"
                          viewBox="0 0 24 24"
                          strokeWidth={1.5}
                          aria-hidden="true"
                        >
                          <path
                            strokeLinecap="round"
                            strokeLinejoin="round"
                            d="M10.5 6h9.75M10.5 6a1.5 1.5 0 1 1-3 0m3 0a1.5 1.5 0 1 0-3 0M3.75 6H7.5m3 12h9.75m-9.75 0a1.5 1.5 0 0 1-3 0m3 0a1.5 1.5 0 0 0-3 0m-3.75 0H7.5m9-6h3.75m-3.75 0a1.5 1.5 0 0 1-3 0m3 0a1.5 1.5 0 0 0-3 0m-9.75 0h9.75"
                          />
                        </svg>
                        <span className="truncate">Formats</span>
                      </button>
                    )}

                    {/* Manual query button */}
                    <button
                      type="button"
                      onClick={toggleManualQuery}
                      className={`release-toolbar-control relative inline-flex h-9 w-full min-w-0 flex-1 basis-0 items-center justify-center gap-1 rounded-lg border px-0.5 text-xs font-medium transition-none after:absolute after:inset-x-0 after:-inset-y-1 after:content-[''] focus:outline-hidden focus-visible:ring-2 focus-visible:ring-emerald-500/50 sm:w-auto sm:flex-none sm:gap-1.5 sm:px-2.5 sm:text-sm ${
                        showManualQuery
                          ? 'border-(--accent-soft-border) bg-(--accent-soft) text-(--accent-text)'
                          : 'border-(--border-muted) text-(--text)'
                      }`}
                      data-active={showManualQuery}
                      aria-label="Manual search query"
                      aria-pressed={showManualQuery}
                      title="Type a custom search query; overrides title/author/ISBN expansion"
                    >
                      <svg
                        className="h-4 w-4 shrink-0"
                        fill="none"
                        stroke="currentColor"
                        viewBox="0 0 24 24"
                        strokeWidth={1.5}
                        aria-hidden="true"
                      >
                        <path
                          strokeLinecap="round"
                          strokeLinejoin="round"
                          d="m16.862 4.487 1.687-1.688a1.875 1.875 0 0 1 2.652 2.652L10.582 16.07a4.5 4.5 0 0 1-1.897 1.13L6 18l.8-2.685a4.5 4.5 0 0 1 1.13-1.897l8.932-8.931Zm0 0L19.5 7.125M18 14v4.75A2.25 2.25 0 0 1 15.75 21H5.25A2.25 2.25 0 0 1 3 18.75V8.25A2.25 2.25 0 0 1 5.25 6H10"
                        />
                      </svg>
                      <span className="truncate">Query</span>
                    </button>

                    {isCompactToolbar && !isCombinedMode && (
                      <Dropdown
                        align="left"
                        widthClassName="min-w-0 flex-1 basis-0 sm:w-auto sm:flex-none"
                        panelClassName="w-64 max-w-[calc(100vw-1.5rem)]"
                        detachedPanel
                        positionStrategy="fixed"
                        renderTrigger={({ isOpen, toggle }) => {
                          const active = multiBook || chooseFormats;
                          return (
                            <button
                              type="button"
                              onClick={toggle}
                              aria-label="Download options"
                              aria-haspopup="menu"
                              aria-expanded={isOpen}
                              data-active={active}
                              className={`release-toolbar-control relative inline-flex h-9 w-full min-w-0 flex-1 basis-0 items-center justify-center gap-1 rounded-lg border px-0.5 text-xs font-medium transition-none after:absolute after:inset-x-0 after:-inset-y-1 after:content-[''] focus:outline-hidden focus-visible:ring-2 focus-visible:ring-emerald-500/50 sm:w-auto sm:flex-none sm:gap-1.5 sm:px-2.5 sm:text-sm ${
                                active
                                  ? 'border-(--accent-soft-border) bg-(--accent-soft) text-(--accent-text)'
                                  : 'border-(--border-muted) text-(--text)'
                              } ${isOpen ? 'bg-(--hover-surface)' : ''}`}
                            >
                              <svg
                                className="h-4 w-4 shrink-0"
                                fill="none"
                                stroke="currentColor"
                                viewBox="0 0 24 24"
                                strokeWidth={1.5}
                                aria-hidden="true"
                              >
                                <path
                                  strokeLinecap="round"
                                  strokeLinejoin="round"
                                  d="M10.5 6h9.75M10.5 6a1.5 1.5 0 1 1-3 0m3 0a1.5 1.5 0 1 0-3 0M3.75 6H7.5m3 12h9.75m-9.75 0a1.5 1.5 0 0 1-3 0m3 0a1.5 1.5 0 0 0-3 0m-3.75 0H7.5m9-6h3.75m-3.75 0a1.5 1.5 0 0 1-3 0m3 0a1.5 1.5 0 0 0-3 0m-9.75 0h9.75"
                                />
                              </svg>
                              <span className="truncate">Options</span>
                              {active && (
                                <span
                                  aria-hidden="true"
                                  className="h-1.5 w-1.5 shrink-0 rounded-full bg-(--accent-text)"
                                />
                              )}
                            </button>
                          );
                        }}
                      >
                        {() => (
                          <div className="px-1.5 py-2" role="menu">
                            <button
                              type="button"
                              role="menuitemcheckbox"
                              aria-checked={multiBook}
                              onClick={() => setMultiBook((prev) => !prev)}
                              className="hover-surface flex min-h-10 w-full items-start gap-2.5 rounded-md px-3 py-2 text-left text-sm font-medium transition-none md:min-h-0"
                            >
                              <span
                                className={`mt-0.5 flex h-4 w-4 shrink-0 items-center justify-center rounded border ${
                                  multiBook
                                    ? 'border-(--selection-bg) bg-(--selection-bg) text-(--selection-fg)'
                                    : 'border-(--border-muted)'
                                }`}
                                aria-hidden="true"
                              >
                                {multiBook && (
                                  <svg
                                    className="h-3 w-3"
                                    fill="none"
                                    stroke="currentColor"
                                    viewBox="0 0 24 24"
                                    strokeWidth={2.5}
                                  >
                                    <path
                                      strokeLinecap="round"
                                      strokeLinejoin="round"
                                      d="m4.5 12.75 6 6 9-13.5"
                                    />
                                  </svg>
                                )}
                              </span>
                              <span className="min-w-0">
                                <span className="block">Split multi-book packs</span>
                                <span className="block text-xs font-normal opacity-60">
                                  For releases that cannot be inspected
                                </span>
                              </span>
                            </button>
                            <button
                              type="button"
                              role="menuitemcheckbox"
                              aria-checked={chooseFormats}
                              onClick={() => setChooseFormats((prev) => !prev)}
                              className="hover-surface flex min-h-10 w-full items-start gap-2.5 rounded-md px-3 py-2 text-left text-sm font-medium transition-none md:min-h-0"
                            >
                              <span
                                className={`mt-0.5 flex h-4 w-4 shrink-0 items-center justify-center rounded border ${
                                  chooseFormats
                                    ? 'border-(--selection-bg) bg-(--selection-bg) text-(--selection-fg)'
                                    : 'border-(--border-muted)'
                                }`}
                                aria-hidden="true"
                              >
                                {chooseFormats && (
                                  <svg
                                    className="h-3 w-3"
                                    fill="none"
                                    stroke="currentColor"
                                    viewBox="0 0 24 24"
                                    strokeWidth={2.5}
                                  >
                                    <path
                                      strokeLinecap="round"
                                      strokeLinejoin="round"
                                      d="m4.5 12.75 6 6 9-13.5"
                                    />
                                  </svg>
                                )}
                              </span>
                              <span className="min-w-0">
                                <span className="block">Choose formats to download</span>
                                <span className="block text-xs font-normal opacity-60">
                                  Pick formats when a release offers several
                                </span>
                              </span>
                            </button>
                          </div>
                        )}
                      </Dropdown>
                    )}

                    {/* Sort dropdown - always mounted so switching sources never reflows the toolbar */}
                    <Dropdown
                      align="right"
                      widthClassName="min-w-0 flex-1 basis-0 sm:w-auto sm:flex-none"
                      panelClassName="w-56"
                      detachedPanel
                      positionStrategy="fixed"
                      maxMenuHeight={640}
                      onOpenChange={(open) => {
                        if (!open) setFormatSortExpanded(false);
                      }}
                      renderTrigger={({ isOpen, toggle }) => (
                        <button
                          type="button"
                          onClick={toggle}
                          disabled={sourceControlsLocked || !sortAvailable}
                          className={`release-toolbar-control relative inline-flex h-9 w-full min-w-0 basis-0 items-center justify-center gap-1 rounded-lg border px-0.5 text-xs font-medium transition-none after:absolute after:inset-x-0 after:-inset-y-1 after:content-[''] focus:outline-hidden focus-visible:ring-2 focus-visible:ring-emerald-500/50 disabled:cursor-not-allowed disabled:opacity-60 sm:w-auto sm:flex-none sm:gap-1.5 sm:px-2.5 sm:text-sm ${
                            currentSort
                              ? 'border-(--accent-soft-border) bg-(--accent-soft) text-(--accent-text)'
                              : 'border-(--border-muted) text-(--text)'
                          } ${isOpen ? 'bg-(--hover-surface)' : ''}`}
                          data-active={Boolean(currentSort)}
                          aria-label="Sort releases"
                          aria-haspopup="menu"
                          aria-expanded={isOpen}
                        >
                          <svg
                            className="h-4 w-4 shrink-0"
                            fill="none"
                            stroke="currentColor"
                            viewBox="0 0 24 24"
                            strokeWidth={1.5}
                            aria-hidden="true"
                          >
                            <path
                              strokeLinecap="round"
                              strokeLinejoin="round"
                              d="M3 7.5 7.5 3m0 0L12 7.5M7.5 3v13.5m13.5 0L16.5 21m0 0L12 16.5m4.5 4.5V7.5"
                            />
                          </svg>
                          <span className="truncate">Sort by</span>
                        </button>
                      )}
                    >
                      {({ close }) => (
                        <div className="p-1.5">
                          {/* Default option - book-title best match */}
                          <button
                            type="button"
                            onClick={() => {
                              handleSortChange(null, 'asc');
                              setFormatSortExpanded(false);
                              close();
                            }}
                            className={`flex min-h-10 w-full items-center justify-between rounded-md px-3 py-2 text-left text-sm transition-none md:min-h-0 ${
                              !currentSort
                                ? 'dropdown-option-selected'
                                : 'hover-surface text-(--text)'
                            }`}
                          >
                            <span>Best Match (Default)</span>
                            {!currentSort && (
                              <span className="dropdown-option-check" aria-hidden="true">
                                <svg
                                  className="h-3 w-3"
                                  fill="none"
                                  stroke="currentColor"
                                  viewBox="0 0 24 24"
                                  strokeWidth={3}
                                >
                                  <path
                                    strokeLinecap="round"
                                    strokeLinejoin="round"
                                    d="m4.5 12.75 6 6 9-13.5"
                                  />
                                </svg>
                              </span>
                            )}
                          </button>
                          {allSortOptions.map((opt) => {
                            const isSelected = currentSort?.key === opt.sortKey;
                            const direction = isSelected ? currentSort?.direction : null;
                            return (
                              <button
                                key={opt.sortKey}
                                type="button"
                                onClick={() => {
                                  handleSortChange(opt.sortKey, opt.defaultDirection);
                                  setFormatSortExpanded(false);
                                  // Don't close - allow toggling direction
                                  if (!isSelected) close();
                                }}
                                className={`flex min-h-10 w-full items-center justify-between rounded-md px-3 py-2 text-left text-sm transition-none md:min-h-0 ${
                                  isSelected
                                    ? 'dropdown-option-selected'
                                    : 'hover-surface text-(--text)'
                                }`}
                              >
                                <span>{opt.label}</span>
                                {isSelected && direction && (
                                  <svg
                                    className="ml-auto h-4 w-4 shrink-0 text-current"
                                    fill="none"
                                    stroke="currentColor"
                                    viewBox="0 0 24 24"
                                    strokeWidth={2}
                                  >
                                    {direction === 'asc' ? (
                                      <path
                                        strokeLinecap="round"
                                        strokeLinejoin="round"
                                        d="M4.5 15.75l7.5-7.5 7.5 7.5"
                                      />
                                    ) : (
                                      <path
                                        strokeLinecap="round"
                                        strokeLinejoin="round"
                                        d="M19.5 8.25l-7.5 7.5-7.5-7.5"
                                      />
                                    )}
                                  </svg>
                                )}
                              </button>
                            );
                          })}

                          {/* Format priority sort sub-menu */}
                          {availableFormats.length > 1 && (
                            <>
                              {allSortOptions.length > 0 && <div className="h-1" />}
                              <button
                                ref={formatSortButtonRef}
                                type="button"
                                onClick={() => {
                                  const willExpand = !formatSortExpanded;
                                  setFormatSortExpanded(willExpand);
                                  if (willExpand) {
                                    if (formatSortScrollRafRef.current !== null) {
                                      cancelAnimationFrame(formatSortScrollRafRef.current);
                                    }
                                    const startedAt = performance.now();
                                    const followExpansion = () => {
                                      const scrollContainer = document.querySelector<HTMLElement>(
                                        '[data-focus-scope="floating"] .overflow-auto',
                                      );
                                      if (scrollContainer) {
                                        scrollContainer.scrollTop = scrollContainer.scrollHeight;
                                      }
                                      if (performance.now() - startedAt < 280) {
                                        formatSortScrollRafRef.current =
                                          requestAnimationFrame(followExpansion);
                                      } else {
                                        formatSortScrollRafRef.current = null;
                                      }
                                    };
                                    formatSortScrollRafRef.current =
                                      requestAnimationFrame(followExpansion);
                                  }
                                }}
                                aria-expanded={formatSortExpanded}
                                className={`press-hover-action flex min-h-10 w-full items-center justify-between gap-2 rounded-lg border px-3 py-2 text-left text-sm font-medium transition-none md:min-h-0 ${
                                  currentSort?.key === FORMAT_SORT_KEY
                                    ? 'border-(--accent-soft-border) bg-(--accent-soft) text-(--accent-text)'
                                    : 'border-(--border-muted) bg-(--bg-soft) text-(--text)'
                                }`}
                              >
                                <span>
                                  Format
                                  {currentSort?.key === FORMAT_SORT_KEY && currentSort.value
                                    ? ` (${currentSort.value.toUpperCase()})`
                                    : ''}
                                </span>
                                <svg
                                  className={`h-4 w-4 shrink-0 transition-transform ${formatSortExpanded ? 'rotate-180' : ''}`}
                                  fill="none"
                                  stroke="currentColor"
                                  viewBox="0 0 24 24"
                                  strokeWidth={1.5}
                                  aria-hidden="true"
                                >
                                  <path
                                    strokeLinecap="round"
                                    strokeLinejoin="round"
                                    d="m19.5 8.25-7.5 7.5-7.5-7.5"
                                  />
                                </svg>
                              </button>
                              <div
                                className={`sheet-advanced-panel ${formatSortExpanded ? 'is-open' : ''}`}
                              >
                                <div className="sheet-advanced-panel-inner">
                                  <div className="mt-1 rounded-lg border border-(--border-muted) bg-(--panel-bg) p-1">
                                    {availableFormats.map((fmt) => {
                                      const isSelected =
                                        currentSort?.key === FORMAT_SORT_KEY &&
                                        currentSort.value === fmt;
                                      const direction = isSelected ? currentSort?.direction : null;
                                      return (
                                        <button
                                          key={fmt}
                                          type="button"
                                          onClick={() => {
                                            handleSortChange(FORMAT_SORT_KEY, 'asc', fmt);
                                            if (!isSelected) close();
                                          }}
                                          className={`flex min-h-10 w-full items-center justify-between rounded px-3 py-2 text-left text-sm transition-none md:min-h-0 md:py-2 ${
                                            isSelected
                                              ? 'dropdown-option-selected'
                                              : 'hover-surface text-(--text)'
                                          }`}
                                        >
                                          <span>{fmt.toUpperCase()}</span>
                                          {isSelected && direction && (
                                            <svg
                                              className="ml-auto h-4 w-4 shrink-0 text-current"
                                              fill="none"
                                              stroke="currentColor"
                                              viewBox="0 0 24 24"
                                              strokeWidth={2}
                                              aria-hidden="true"
                                            >
                                              {direction === 'asc' ? (
                                                <path
                                                  strokeLinecap="round"
                                                  strokeLinejoin="round"
                                                  d="M4.5 15.75l7.5-7.5 7.5 7.5"
                                                />
                                              ) : (
                                                <path
                                                  strokeLinecap="round"
                                                  strokeLinejoin="round"
                                                  d="M19.5 8.25l-7.5 7.5-7.5-7.5"
                                                />
                                              )}
                                            </svg>
                                          )}
                                        </button>
                                      );
                                    })}
                                  </div>
                                </div>
                              </div>
                            </>
                          )}
                        </div>
                      )}
                    </Dropdown>

                    {/* Filter funnel button - always mounted for a stable toolbar */}
                    <Dropdown
                      align="right"
                      widthClassName="min-w-0 flex-1 basis-0 sm:w-auto sm:flex-none"
                      panelClassName="w-56 max-w-[calc(100vw-1.5rem)]"
                      detachedPanel
                      positionStrategy="fixed"
                      noScrollLimit
                      renderTrigger={({ isOpen, toggle }) => {
                        // Active filter: format is set, language is not default, or indexers differ from defaults
                        const hasLanguageFilter = !(
                          languageFilter.length === 1 &&
                          languageFilter[0] === LANGUAGE_OPTION_DEFAULT
                        );
                        const supportsIndexerFilter =
                          columnConfig.supported_filters?.includes('indexer');
                        // Check if indexer filter differs from defaults (only after initialization)
                        // Don't show dot while loading or before filter is initialized from defaults
                        const hasResults = releasesBySource[contentTab]?.releases !== undefined;
                        const isInitialized = isIndexerFilterInitialized(contentTab);
                        const defaultIndexers =
                          indexerFilterDefaults[contentTab] ?? columnConfig.default_indexers ?? [];
                        const indexersMatchDefault =
                          indexerFilter.length === defaultIndexers.length &&
                          indexerFilter.every((idx) => defaultIndexers.includes(idx));
                        const hasIndexerFilter =
                          supportsIndexerFilter &&
                          hasResults &&
                          isInitialized &&
                          !indexersMatchDefault;
                        const hasActiveFilter =
                          formatFilter !== '' || hasLanguageFilter || hasIndexerFilter;
                        return (
                          <button
                            type="button"
                            onClick={toggle}
                            disabled={sourceControlsLocked || !filterAvailable}
                            className={`release-toolbar-control relative inline-flex h-9 w-full min-w-0 basis-0 items-center justify-center gap-1 rounded-lg border px-0.5 text-xs font-medium transition-none after:absolute after:inset-x-0 after:-inset-y-1 after:content-[''] focus:outline-hidden focus-visible:ring-2 focus-visible:ring-emerald-500/50 disabled:cursor-not-allowed disabled:opacity-60 sm:w-auto sm:flex-none sm:gap-1.5 sm:px-2.5 sm:text-sm ${
                              hasActiveFilter
                                ? 'border-(--accent-soft-border) bg-(--accent-soft) text-(--accent-text)'
                                : 'border-(--border-muted) text-(--text)'
                            } ${isOpen ? 'bg-(--hover-surface)' : ''}`}
                            data-active={hasActiveFilter}
                            aria-label="Filter releases"
                            aria-haspopup="menu"
                            aria-expanded={isOpen}
                            title={
                              filterAvailable
                                ? undefined
                                : 'Filtering is not available for this source'
                            }
                          >
                            <svg
                              className="h-4 w-4 shrink-0"
                              fill="none"
                              stroke="currentColor"
                              viewBox="0 0 24 24"
                              strokeWidth={1.5}
                              aria-hidden="true"
                            >
                              <path
                                strokeLinecap="round"
                                strokeLinejoin="round"
                                d="M12 3c2.755 0 5.455.232 8.083.678.533.09.917.556.917 1.096v1.044a2.25 2.25 0 0 1-.659 1.591l-5.432 5.432a2.25 2.25 0 0 0-.659 1.591v2.927a2.25 2.25 0 0 1-1.244 2.013L9.75 21v-6.568a2.25 2.25 0 0 0-.659-1.591L3.659 7.409A2.25 2.25 0 0 1 3 5.818V4.774c0-.54.384-1.006.917-1.096A48.32 48.32 0 0 1 12 3Z"
                              />
                            </svg>
                            <span className="truncate">Filter</span>
                          </button>
                        );
                      }}
                    >
                      {({ close }) => {
                        const handleFilterSearch = () => {
                          close();
                          applyCurrentFilters();
                        };
                        return (
                          <div
                            className={`space-y-2 px-1.5 py-2 ${sourceControlsLocked ? 'pointer-events-none opacity-60' : ''}`}
                            aria-disabled={sourceControlsLocked}
                          >
                            {columnConfig.supported_filters?.includes('format') &&
                              availableFormats.length > 0 && (
                                <DropdownList
                                  label="Format"
                                  options={formatOptions}
                                  value={formatFilter}
                                  onChange={(val) =>
                                    setFormatFilter(typeof val === 'string' ? val : (val[0] ?? ''))
                                  }
                                  placeholder="All Formats"
                                  inline
                                  panelRadius="0.5rem"
                                  maxMenuHeight={200}
                                />
                              )}
                            {columnConfig.supported_filters?.includes('language') && (
                              <LanguageMultiSelect
                                label="Language"
                                options={bookLanguages}
                                value={languageFilter}
                                onChange={setLanguageFilter}
                                defaultLanguageCodes={defaultLanguages}
                                inline
                                panelRadius="0.5rem"
                                maxMenuHeight={200}
                              />
                            )}
                            {columnConfig.supported_filters?.includes('indexer') &&
                              availableIndexers.length > 1 && (
                                <DropdownList
                                  label="Indexers"
                                  options={availableIndexers.map((idx) => ({
                                    value: idx,
                                    label: idx,
                                  }))}
                                  multiple
                                  value={indexerFilter}
                                  onChange={(val) => {
                                    let nextIndexerFilter: string[] = [];
                                    if (Array.isArray(val)) {
                                      nextIndexerFilter = val;
                                    } else if (val) {
                                      nextIndexerFilter = [val];
                                    }
                                    setIndexerFilter(nextIndexerFilter);
                                  }}
                                  placeholder="All Indexers"
                                  inline
                                  panelRadius="0.5rem"
                                  maxMenuHeight={200}
                                />
                              )}
                            {/* Apply button - re-fetch when the source supports server-side filters */}
                            {(columnConfig.supported_filters?.includes('language') ||
                              columnConfig.supported_filters?.includes('indexer')) && (
                              <button
                                type="button"
                                disabled={sourceControlsLocked}
                                onPointerDown={(event) => event.stopPropagation()}
                                onMouseDown={(event) => {
                                  event.preventDefault();
                                  event.stopPropagation();
                                }}
                                onClick={handleFilterSearch}
                                className="release-primary-control inline-flex min-h-11 w-full items-center justify-center rounded-lg bg-emerald-600 px-4 py-2 text-sm font-semibold text-white transition-none focus:outline-hidden focus-visible:ring-2 focus-visible:ring-emerald-500/50 disabled:cursor-not-allowed disabled:opacity-60 sm:min-h-9"
                              >
                                Search
                              </button>
                            )}
                          </div>
                        );
                      }}
                    </Dropdown>
                  </div>
                </div>
              )}
            </div>

            {/* Manual query panel (below source tabs) */}
            <div className={`sheet-advanced-panel ${showManualQuery ? 'is-open' : ''}`}>
              <div className="sheet-advanced-panel-inner">
                <div className="border-b border-(--border-muted) bg-(--panel-bg) px-5 py-3">
                  <form
                    className="flex items-center gap-2"
                    onSubmit={(e) => {
                      e.preventDefault();
                      runManualSearch();
                    }}
                  >
                    <input
                      type="text"
                      value={manualQuery}
                      onChange={(e) => {
                        const nextValue = e.target.value;
                        setManualQuery(nextValue);
                        if (!nextValue.trim()) {
                          resetSubmittedManualQuery();
                        }
                      }}
                      placeholder="Type a custom search query (overrides all sources)"
                      aria-label="Custom search query"
                      className="h-11 w-full rounded-lg border border-(--border-muted) bg-(--panel-bg) px-3 text-base text-(--text) md:h-[38px] md:text-sm"
                    />
                    <button
                      type="submit"
                      disabled={currentTabLoading || !manualQuery.trim()}
                      className={`release-primary-control inline-flex h-11 items-center justify-center rounded-lg px-4 text-sm font-semibold text-white transition-none focus:outline-hidden focus-visible:ring-2 focus-visible:ring-emerald-500/50 disabled:cursor-not-allowed disabled:opacity-60 md:h-[38px] ${
                        currentTabLoading || !manualQuery.trim()
                          ? 'cursor-not-allowed bg-emerald-600/60'
                          : 'bg-emerald-600'
                      }`}
                    >
                      {currentTabLoading ? 'Searching…' : 'Search'}
                    </button>
                  </form>
                  <p className="mt-2 text-xs text-zinc-500 dark:text-zinc-400">
                    Manual query overrides ISBN/title/author/language expansion.
                  </p>
                </div>
              </div>
            </div>

            {/* Release list content */}
            <div className="min-h-[200px]">
              {(() => {
                if (formatReview) {
                  return (
                    <FormatReviewPanel
                      release={formatReview.release}
                      groups={formatReview.groups}
                      onBack={() => setFormatReview(null)}
                      onConfirm={handleFormatConfirm}
                      isSubmitting={packSubmitting}
                    />
                  );
                }
                if (packReview) {
                  return (
                    <PackReviewPanel
                      release={packReview.release}
                      plan={packReview.plan}
                      books={packReview.books}
                      onChange={(books) => setPackReview({ ...packReview, books })}
                      onBack={() => setPackReview(null)}
                      onConfirm={handlePackConfirm}
                      isSubmitting={packSubmitting}
                    />
                  );
                }
                if (sourcesLoading) {
                  return <ReleaseSkeleton />;
                }
                if (sourcesError) {
                  return <ErrorState message={sourcesError} />;
                }
                if (!hasActiveTab) {
                  return <EmptyState message="No release sources are available for this book." />;
                }
                if (isInitialLoading && filteredReleases.length === 0) {
                  return <ReleaseSkeleton />;
                }
                if (currentTabUnsearched) {
                  const tabLabel = getShortReleaseTabLabel(
                    allTabs.find((tab) => tab.name === contentTab)?.displayName ?? contentTab,
                  );
                  return (
                    <div className="flex flex-col items-center px-4 py-10 text-center">
                      <div className="mb-4 inline-flex h-14 w-14 items-center justify-center rounded-full bg-(--bg-soft)">
                        <svg
                          className="h-7 w-7 text-(--text) opacity-60"
                          fill="none"
                          stroke="currentColor"
                          viewBox="0 0 24 24"
                          strokeWidth={1.5}
                        >
                          <path
                            strokeLinecap="round"
                            strokeLinejoin="round"
                            d="m21 21-5.197-5.197m0 0A7.5 7.5 0 1 0 5.196 5.196a7.5 7.5 0 0 0 10.607 10.607Z"
                          />
                        </svg>
                      </div>
                      <p className="text-sm text-zinc-500 dark:text-zinc-400">
                        Search {tabLabel} for downloads.
                      </p>
                      <button
                        type="button"
                        onClick={searchActiveTab}
                        disabled={sourceControlsLocked}
                        className="release-primary-control mt-4 inline-flex min-h-11 items-center justify-center rounded-lg bg-emerald-600 px-4 py-2 text-sm font-semibold text-white transition-none focus:outline-hidden focus-visible:ring-2 focus-visible:ring-emerald-500/50 disabled:cursor-not-allowed disabled:opacity-60 sm:min-h-9"
                      >
                        Search {tabLabel}
                      </button>
                    </div>
                  );
                }
                if (currentTabError) {
                  return <ErrorState message={currentTabError} />;
                }
                if (filteredReleases.length === 0 && !currentTabLoading) {
                  return (
                    <>
                      <EmptyState message={emptyStateMessage} />
                      {/* Action button - plugin-defined or default expand search */}
                      {(columnConfig.action_button ||
                        (!expandedBySource[contentTab] &&
                          releasesBySource[contentTab]?.search_info?.[contentTab]?.search_type &&
                          !['title_author', 'expanded'].includes(
                            releasesBySource[contentTab]?.search_info?.[contentTab]?.search_type ??
                              '',
                          ))) && (
                        <div className="py-3 text-center">
                          <button
                            type="button"
                            disabled={sourceControlsLocked}
                            onClick={() => {
                              void expandSearch();
                            }}
                            className="release-link-control inline-flex min-h-11 items-center justify-center rounded-full px-3 py-1.5 text-sm text-zinc-500 transition-none focus:outline-hidden focus-visible:ring-2 focus-visible:ring-sky-500/50 disabled:cursor-not-allowed disabled:opacity-60 sm:min-h-9 dark:text-zinc-400"
                          >
                            {columnConfig.action_button?.label ?? 'Expand search'}
                          </button>
                        </div>
                      )}
                    </>
                  );
                }

                return (
                  <>
                    {/* Key includes filter to force remount when filter changes */}
                    <div
                      key={`releases-${formatFilter}-${languageFilter.join(',')}`}
                      className={`divide-y divide-[color-mix(in_srgb,var(--border-muted)_60%,transparent)] ${contentTab !== activeTab ? 'pointer-events-none' : ''}`}
                    >
                      {filteredReleases.map((release, index) => (
                        <ReleaseRow
                          key={`${release.source}-${release.source_id}`}
                          release={release}
                          index={index}
                          onDownload={() => handleReleaseAction(release)}
                          buttonState={getButtonState(release)}
                          columns={columnConfig.columns}
                          gridTemplate={columnConfig.grid_template}
                          leadingCell={columnConfig.leading_cell}
                          onlineServers={columnConfig.online_servers}
                          showReleaseSourceLinks={showReleaseSourceLinks}
                          selectionMode={isCombinedMode}
                          isSelected={
                            isCombinedMode && selectedRelease?.source_id === release.source_id
                          }
                          onSelect={
                            isCombinedMode && contentTab === activeTab
                              ? () => setSelectedRelease(release)
                              : undefined
                          }
                        />
                      ))}
                    </div>
                    {/* Action button - plugin-defined or default expand search */}
                    {!currentTabLoading &&
                      (columnConfig.action_button ||
                        (!expandedBySource[contentTab] &&
                          releasesBySource[contentTab]?.search_info?.[contentTab]?.search_type &&
                          !['title_author', 'expanded'].includes(
                            releasesBySource[contentTab]?.search_info?.[contentTab]?.search_type ??
                              '',
                          ))) && (
                        <div
                          className="animate-pop-up py-3 text-center"
                          style={{
                            animationDelay: `${filteredReleases.length * 30}ms`,
                            animationFillMode: 'both',
                          }}
                        >
                          <button
                            type="button"
                            disabled={sourceControlsLocked}
                            onClick={() => {
                              void expandSearch();
                            }}
                            className="release-link-control inline-flex min-h-11 items-center justify-center rounded-full px-3 py-1.5 text-sm text-zinc-500 transition-none focus:outline-hidden focus-visible:ring-2 focus-visible:ring-sky-500/50 disabled:cursor-not-allowed disabled:opacity-60 sm:min-h-9 dark:text-zinc-400"
                          >
                            {columnConfig.action_button?.label ?? 'Expand search'}
                          </button>
                        </div>
                      )}
                    {/* Expanding search - show skeleton below existing results */}
                    {currentTabLoading && filteredReleases.length > 0 && <ReleaseSkeleton />}
                  </>
                );
              })()}
            </div>

            {/* Sticky search status indicator - stays at bottom of visible scroll area */}
            {searchStatus && searchStatus.source === contentTab && currentTabLoading && (
              <div className="pointer-events-none sticky bottom-0 z-10 flex items-center justify-center pt-2 pb-4">
                <div className="pointer-events-auto flex items-center gap-2.5 rounded-xl border border-(--border-muted) bg-(--bg-soft) px-4 py-2 text-sm text-zinc-500 shadow-lg dark:text-zinc-400">
                  {searchStatus.phase !== 'complete' && searchStatus.phase !== 'error' && (
                    <div className="h-3.5 w-3.5 animate-spin rounded-full border-2 border-current border-t-transparent" />
                  )}
                  {searchStatus.message}
                </div>
              </div>
            )}
          </div>

          {/* Combined mode footer */}
          {isCombinedMode && (
            <div className="border-t border-(--border-muted) bg-(--panel-bg) px-5 py-4">
              <div className="flex flex-wrap items-center justify-between gap-2 sm:gap-3">
                {/* Phase indicators with live selection chips */}
                <div className="flex min-w-0 flex-col items-start gap-1 text-sm sm:flex-row sm:items-center sm:gap-3">
                  <PhaseChip
                    release={combinedPhase === 'ebook' ? selectedRelease : stagedEbookRelease}
                    isActive={combinedPhase === 'ebook'}
                    label="Book"
                    onClear={clearEbookSelection}
                  />
                  <PhaseChip
                    release={
                      combinedPhase === 'audiobook' ? selectedRelease : stagedAudiobookRelease
                    }
                    isActive={combinedPhase === 'audiobook'}
                    label="Audiobook"
                    onClear={clearAudiobookSelection}
                  />
                </div>

                {/* Action buttons */}
                <div className="flex shrink-0 items-center justify-end gap-3">
                  {onCombinedBack && (
                    <button
                      type="button"
                      onClick={() => {
                        const picked = selectedRelease;
                        setSelectedRelease(stagedEbookRelease);
                        onCombinedBack(picked);
                      }}
                      className="release-secondary-control inline-flex min-h-11 items-center justify-center rounded-xl px-3 py-1.5 text-sm font-medium text-(--text) transition-none focus:outline-hidden focus-visible:ring-2 focus-visible:ring-sky-500/50 sm:min-h-9"
                    >
                      &larr; Back
                    </button>
                  )}

                  {combinedPhase === 'ebook' && onCombinedNext && (
                    <button
                      type="button"
                      onClick={() => {
                        if (selectedRelease) {
                          const picked = selectedRelease;
                          setSelectedRelease(stagedAudiobookRelease);
                          onCombinedNext(picked);
                        } else {
                          setSelectedRelease(stagedAudiobookRelease);
                          onCombinedNext(null);
                        }
                      }}
                      className="release-primary-control inline-flex min-h-11 items-center justify-center rounded-lg bg-emerald-600 px-4 py-1.5 text-sm font-semibold text-white transition-none focus:outline-hidden focus-visible:ring-2 focus-visible:ring-emerald-500/50 disabled:cursor-not-allowed disabled:opacity-50 sm:min-h-9"
                    >
                      {selectedRelease
                        ? `Select ${nextCombinedPhaseLabel} →`
                        : `Skip ${currentCombinedPhaseLabel} →`}
                    </button>
                  )}

                  {onCombinedDownload && (
                    <button
                      type="button"
                      onClick={() => {
                        if (selectedRelease) {
                          onCombinedDownload(selectedRelease);
                        } else if (canCompleteCombinedAction) {
                          onCombinedDownload(null);
                        }
                      }}
                      disabled={!canCompleteCombinedAction}
                      className="release-primary-control inline-flex min-h-11 items-center justify-center rounded-lg bg-emerald-600 px-4 py-1.5 text-sm font-semibold text-white transition-none focus:outline-hidden focus-visible:ring-2 focus-visible:ring-emerald-500/50 disabled:cursor-not-allowed disabled:opacity-50 sm:min-h-9"
                    >
                      {getCombinedDownloadLabel(
                        combinedFooterEbookMode,
                        combinedFooterAudiobookMode,
                        hasCombinedEbookAction,
                        hasCombinedAudiobookAction,
                      )}
                    </button>
                  )}
                </div>
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );

  if (typeof document === 'undefined') {
    return modal;
  }

  return createPortal(modal, document.body);
};

export const ReleaseModal = ({
  book,
  onClose,
  suppressEscape = false,
  ...rest
}: ReleaseModalProps) => {
  const [isClosing, setIsClosing] = useState(false);
  const [enterAnimation, setEnterAnimation] = useState(INITIAL_ENTER_ANIMATION);
  const isMobile = useMediaQuery('(max-width: 639px)');

  const handleClose = useCallback(() => {
    const surface =
      isMobile && typeof document !== 'undefined'
        ? document.querySelector<HTMLElement>('[data-release-modal-surface]')
        : null;
    if (surface && !prefersReducedMotion()) {
      surface.style.pointerEvents = 'none';
      surface.style.animation = 'none';
      surface.style.willChange = 'transform';
      surface.style.transition = 'none';
      surface.getBoundingClientRect();
      surface.style.transition = 'transform 240ms cubic-bezier(0.32, 0.72, 0, 1)';
      surface.style.transform = 'translate3d(0, 100%, 0)';
      fadeOutModalOverlay(modalOverlayFor(surface));
      window.setTimeout(() => {
        onClose();
      }, 240);
      return;
    }
    setIsClosing(true);
    setTimeout(() => {
      onClose();
      setIsClosing(false);
    }, 220);
  }, [isMobile, onClose]);

  useBodyScrollLock(Boolean(book));
  useEscapeKey(Boolean(book) && !suppressEscape, handleClose);
  useBackButtonHandler(Boolean(book), 1000, handleClose);

  const sessionKey = book
    ? [
        book.id,
        rest.defaultShowManualQuery ? 'manual' : 'auto',
        book.search_title || '',
        book.title || '',
        book.search_author || '',
        book.author || '',
      ].join('|')
    : null;

  // Decided once per session key and held for that session's lifetime, so a
  // re-render mid-session cannot restart the enter animation.
  const nextAnimation = nextEnterAnimation(enterAnimation, sessionKey, rest.combinedMode != null);
  if (nextAnimation !== enterAnimation) {
    setEnterAnimation(nextAnimation);
  }
  const animateEnter = nextAnimation.animate;

  if (!book && !isClosing) return null;
  if (!book || !sessionKey) return null;

  return (
    <ReleaseModalSession
      key={sessionKey}
      book={book}
      onClose={handleClose}
      isClosing={isClosing}
      animateEnter={animateEnter}
      {...rest}
    />
  );
};
