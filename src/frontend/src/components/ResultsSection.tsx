import type { ReactNode } from 'react';
import { useId, useLayoutEffect, useRef, useState } from 'react';

import { useSearchMode } from '../contexts/SearchModeContext';
import { SORT_OPTIONS } from '../data/filterOptions';
import { useMediaQuery } from '../hooks/useMediaQuery';
import type { Book, ButtonStateInfo, SortOption } from '../types';
import { prefersReducedMotion } from '../utils/prefersReducedMotion';
import type { PendingRequestKeys } from '../utils/requestedBooks';
import { NO_PENDING_REQUESTS } from '../utils/requestedBooks';
import { Dropdown } from './Dropdown';
import { CardView } from './resultsViews/CardView';
import { CompactView } from './resultsViews/CompactView';
import { ListView } from './resultsViews/ListView';

// Grid layout classes by view mode
const GRID_CLASSES = {
  mobile: 'grid-cols-1 items-start',
  card: 'grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 items-stretch',
  compact: 'grid-cols-1 sm:grid-cols-2 lg:grid-cols-2 xl:grid-cols-3 items-start',
} as const;

const EMPTY_EXTRAS: Book[] = [];

interface SeriesDisclosureSectionProps {
  id: string;
  title: string;
  ariaLabel: string;
  count: number;
  expanded: boolean;
  onToggle: () => void;
  children: ReactNode;
}

function SeriesDisclosureSection({
  id,
  title,
  ariaLabel,
  count,
  expanded,
  onToggle,
  children,
}: SeriesDisclosureSectionProps) {
  const sectionRef = useRef<HTMLDivElement>(null);
  const wasExpandedRef = useRef(expanded);

  useLayoutEffect(() => {
    if (expanded && !wasExpandedRef.current && sectionRef.current) {
      const node = sectionRef.current;
      const header = document.querySelector('header');
      const headerHeight = header ? header.getBoundingClientRect().height : 0;
      node.style.scrollMarginTop = `${Math.ceil(headerHeight + 12)}px`;
      node.scrollIntoView({
        behavior: prefersReducedMotion() ? 'auto' : 'smooth',
        block: 'start',
      });
    }
    wasExpandedRef.current = expanded;
  }, [expanded]);

  return (
    <div ref={sectionRef}>
      <button
        type="button"
        onClick={onToggle}
        aria-expanded={expanded}
        aria-controls={id}
        aria-label={ariaLabel}
        className="press-hover-action inline-flex min-h-11 w-full items-center justify-between gap-3 rounded-xl border border-(--border-muted) bg-(--bg-soft) px-4 py-2 text-left text-sm font-medium text-(--text) transition-none focus:outline-hidden focus-visible:ring-2 focus-visible:ring-emerald-500/50 sm:min-h-9"
      >
        <span className="flex min-w-0 items-center gap-2">
          <span>{title}</span>
          <span className="rounded-full bg-(--hover-action) px-2 py-0.5 text-xs font-normal opacity-80">
            {count}
          </span>
        </span>
        <svg
          className={`h-4 w-4 shrink-0 transition-transform duration-200 ${expanded ? 'rotate-180' : ''}`}
          fill="none"
          stroke="currentColor"
          viewBox="0 0 24 24"
          strokeWidth={1.75}
          aria-hidden="true"
        >
          <path strokeLinecap="round" strokeLinejoin="round" d="m6 9 6 6 6-6" />
        </svg>
      </button>
      {expanded && (
        <div id={id} className="dropdown-panel-enter mt-4">
          {children}
        </div>
      )}
    </div>
  );
}

interface ResultsSectionProps {
  books: Book[];
  extras?: Book[];
  editions?: Book[];
  visible: boolean;
  onDetails: (id: string) => Promise<void>;
  onDownload: (book: Book) => Promise<void>;
  onGetReleases: (book: Book) => Promise<void>;
  getButtonState: (bookId: string) => ButtonStateInfo;
  getUniversalButtonState: (bookId: string) => ButtonStateInfo;
  sortValue: string;
  onSortChange: (value: string) => void;
  metadataSortOptions?: SortOption[];
  showSortControl?: boolean;
  // Pagination (universal mode)
  hasMore?: boolean;
  isLoadingMore?: boolean;
  onLoadMore?: () => void;
  totalFound?: number;
  // Direct mode: total result count from release sources
  directTotalResults?: number | string | null;
  onShowToast?: (message: string, type: 'success' | 'error' | 'info') => void;
  resultsSourceUrl?: string;
  /** Results with a request still awaiting a decision, from the sidebar's records. */
  pendingRequests?: PendingRequestKeys;
  /** Optional filter/context chip shown before the Sort control. */
  toolbarStart?: ReactNode;
  /** Plays the mobile entry transition when a genre browse result set mounts. */
  entryAnimation?: 'genre';
  /** Search/sort request is in flight; defer poster reveal animation until it lands. */
  isLoading?: boolean;
}

export const ResultsSection = ({
  books,
  extras = EMPTY_EXTRAS,
  editions = EMPTY_EXTRAS,
  visible,
  onDetails,
  onDownload,
  onGetReleases,
  getButtonState,
  getUniversalButtonState,
  sortValue,
  onSortChange,
  metadataSortOptions,
  showSortControl = true,
  hasMore,
  isLoadingMore,
  onLoadMore,
  totalFound,
  directTotalResults,
  onShowToast,
  resultsSourceUrl,
  pendingRequests = NO_PENDING_REQUESTS,
  toolbarStart,
  entryAnimation,
  isLoading = false,
}: ResultsSectionProps) => {
  const { searchMode } = useSearchMode();
  const activeViewClasses =
    searchMode === 'universal'
      ? 'bg-emerald-600 text-white press-primary-emerald'
      : 'bg-sky-700 text-white press-primary-sky';
  const viewButtonClass = (active: boolean) =>
    `inline-flex h-9 w-9 items-center justify-center rounded-full transition-none focus:outline-hidden focus-visible:ring-2 focus-visible:ring-emerald-500/50 ${
      active ? activeViewClasses : 'press-hover-action text-gray-900 dark:text-gray-100'
    }`;
  const [viewMode, setViewMode] = useState<'card' | 'compact' | 'list'>(() => {
    if (typeof window === 'undefined') {
      return 'compact';
    }

    try {
      const saved = window.localStorage.getItem('bookViewMode');
      return saved === 'card' || saved === 'compact' || saved === 'list' ? saved : 'compact';
    } catch {
      return 'compact';
    }
  });
  const extrasKey = extras.map((book) => book.id).join('|');
  const [expandedExtrasKey, setExpandedExtrasKey] = useState('');
  const extrasExpanded = expandedExtrasKey !== '' && expandedExtrasKey === extrasKey;
  const editionsKey = editions.map((book) => book.id).join('|');
  const [expandedEditionsKey, setExpandedEditionsKey] = useState('');
  const editionsExpanded = expandedEditionsKey !== '' && expandedEditionsKey === editionsKey;
  const extrasSectionId = useId();
  const editionsSectionId = useId();
  const isDesktop = useMediaQuery('(min-width: 640px)');
  const sectionRef = useRef<HTMLElement>(null);
  const posterAnimationsRef = useRef<Animation[]>([]);
  const resultKey = `${sortValue}|${books.map((book) => book.id).join('|')}`;
  const lastRevealedResultsRef = useRef(resultKey);

  // Give every result row/card in a new result set the same staggered rise-in on all
  // viewports, so items always arrive top-to-bottom in an even cadence. All covers are
  // preloaded first, so a lower item can never finish loading ahead of an upper one.
  useLayoutEffect(() => {
    for (const animation of posterAnimationsRef.current) {
      animation.cancel();
    }
    posterAnimationsRef.current = [];
    if (!visible) {
      lastRevealedResultsRef.current = resultKey;
      return undefined;
    }
    if (isLoading || prefersReducedMotion()) {
      return undefined;
    }
    const previousKey = lastRevealedResultsRef.current;
    if (previousKey === resultKey) {
      return undefined;
    }
    lastRevealedResultsRef.current = resultKey;
    // Appending the next page keeps the same prefix; don't replay the whole grid.
    if (!previousKey.endsWith('|') && resultKey.startsWith(`${previousKey}|`)) {
      return undefined;
    }
    const section = sectionRef.current;
    if (!section) {
      return undefined;
    }
    const items = Array.from(section.querySelectorAll<HTMLElement>('.book-card, .hover-row'));
    for (const [index, item] of items.entries()) {
      const animation = item.animate(
        [
          { opacity: 0, transform: 'translate3d(0, 16px, 0)' },
          { opacity: 1, transform: 'translate3d(0, 0, 0)' },
        ],
        {
          duration: 350,
          delay: index * 50,
          easing: 'ease-out',
          fill: 'both',
        },
      );
      void animation.finished.then(() => animation.cancel()).catch(() => undefined);
      posterAnimationsRef.current.push(animation);
    }
    return () => {
      for (const animation of posterAnimationsRef.current) {
        animation.cancel();
      }
      posterAnimationsRef.current = [];
    };
  }, [isLoading, resultKey, visible]);

  const updateViewMode = (nextViewMode: 'card' | 'compact' | 'list') => {
    setViewMode(nextViewMode);
    try {
      window.localStorage.setItem('bookViewMode', nextViewMode);
    } catch {
      // Best effort only.
    }
  };

  if (!visible) return null;

  const renderBookItems = (items: Book[]) =>
    items.map((book) => {
      const shouldUseCardLayout = isDesktop && viewMode === 'card';
      const buttonState =
        searchMode === 'universal' ? getUniversalButtonState(book.id) : getButtonState(book.id);

      return shouldUseCardLayout ? (
        <CardView
          key={book.id}
          book={book}
          onDetails={onDetails}
          onDownload={onDownload}
          onGetReleases={onGetReleases}
          buttonState={buttonState}
          showSeriesPosition={sortValue === 'series_order'}
          onShowToast={onShowToast}
          pendingRequests={pendingRequests}
        />
      ) : (
        <CompactView
          key={book.id}
          book={book}
          onDetails={onDetails}
          showDetailsButton={!isDesktop}
          onDownload={onDownload}
          onGetReleases={onGetReleases}
          buttonState={buttonState}
          showSeriesPosition={sortValue === 'series_order'}
          onShowToast={onShowToast}
          pendingRequests={pendingRequests}
        />
      );
    });

  const renderSeriesItems = (items: Book[]) =>
    viewMode === 'list' ? (
      <ListView
        books={items}
        onDetails={onDetails}
        onDownload={onDownload}
        onGetReleases={onGetReleases}
        getButtonState={getButtonState}
        getUniversalButtonState={getUniversalButtonState}
        showSeriesPosition
        onShowToast={onShowToast}
        pendingRequests={pendingRequests}
      />
    ) : (
      <div
        className={`grid gap-3 sm:gap-5 ${!isDesktop ? GRID_CLASSES.mobile : GRID_CLASSES[viewMode]}`}
      >
        {renderBookItems(items)}
      </div>
    );

  return (
    <section
      id="results-section"
      ref={sectionRef}
      className={`mb-4 w-full sm:mb-8${entryAnimation === 'genre' ? ' genre-results-enter' : ''}`}
    >
      <div className="relative z-10 mb-2 flex items-center gap-2 sm:mb-3">
        {/* Left: stock Sort control first, then the active genre/filter chip beside it */}
        <div className="flex min-w-0 items-center gap-2.5">
          {showSortControl && (
            <SortControl
              value={sortValue}
              onChange={onSortChange}
              metadataSortOptions={metadataSortOptions}
            />
          )}
          {toolbarStart}
          {!showSortControl && resultsSourceUrl && (
            <a
              href={resultsSourceUrl}
              target="_blank"
              rel="noopener noreferrer"
              className="animate-pop-up press-gray-text inline-flex items-center gap-1.5 px-3 py-2 text-sm font-medium text-gray-600 transition-colors dark:text-gray-400"
            >
              View list on Hardcover
              <svg className="h-3.5 w-3.5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  strokeWidth={2}
                  d="M10 6H6a2 2 0 00-2 2v10a2 2 0 002 2h10a2 2 0 002-2v-4M14 4h6m0 0v6m0-6L10 14"
                />
              </svg>
            </a>
          )}
        </div>

        {/* Center: Results count */}
        <div className="flex flex-1 justify-center">
          {(() => {
            const count = directTotalResults ?? null;
            if (count === null || count === 0) return null;
            const isCapped = directTotalResults === '500+';
            const totalCount = isCapped ? 500 : Number(count);
            // AA-style: show page range + total
            if (totalCount === 1) {
              return (
                <span className="mx-2 mt-4 px-2 text-xs whitespace-nowrap text-gray-500 dark:text-gray-400">
                  Result 1 (1 Total)
                </span>
              );
            }
            const shownEnd = Math.min(totalCount, 50);
            const totalStr = isCapped ? '500+' : String(totalCount);
            return (
              <span className="mx-2 mt-4 px-2 text-xs whitespace-nowrap text-gray-500 dark:text-gray-400">
                Results 1-{shownEnd} ({totalStr} Total)
              </span>
            );
          })()}
        </div>

        {/* Right: View toggle buttons - Desktop: show all 3, Mobile: show Compact and List only */}
        <div className="ml-auto flex shrink-0 items-center gap-2">
          {isDesktop && (
            <button
              type="button"
              onClick={() => updateViewMode('card')}
              className={viewButtonClass(viewMode === 'card')}
              title="Card view"
              aria-label="Card view"
              aria-pressed={viewMode === 'card'}
            >
              <svg
                className="h-5 w-5"
                fill="none"
                stroke="currentColor"
                viewBox="0 0 24 24"
                strokeWidth="1.5"
              >
                <path
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  d="M3.75 6A2.25 2.25 0 0 1 6 3.75h2.25A2.25 2.25 0 0 1 10.5 6v2.25a2.25 2.25 0 0 1-2.25 2.25H6a2.25 2.25 0 0 1-2.25-2.25V6ZM3.75 15.75A2.25 2.25 0 0 1 6 13.5h2.25a2.25 2.25 0 0 1 2.25 2.25V18a2.25 2.25 0 0 1-2.25 2.25H6A2.25 2.25 0 0 1 3.75 18v-2.25ZM13.5 6a2.25 2.25 0 0 1 2.25-2.25H18A2.25 2.25 0 0 1 20.25 6v2.25A2.25 2.25 0 0 1 18 10.5h-2.25a2.25 2.25 0 0 1-2.25-2.25V6ZM13.5 15.75a2.25 2.25 0 0 1 2.25-2.25H18a2.25 2.25 0 0 1 2.25 2.25V18A2.25 2.25 0 0 1 18 20.25h-2.25A2.25 2.25 0 0 1 13.5 18v-2.25Z"
                />
              </svg>
            </button>
          )}
          <button
            type="button"
            onClick={() => updateViewMode('compact')}
            className={viewButtonClass(viewMode === 'compact')}
            title="Compact view"
            aria-label="Compact view"
            aria-pressed={viewMode === 'compact'}
          >
            <svg
              className="h-5 w-5"
              fill="none"
              stroke="currentColor"
              viewBox="0 0 24 24"
              strokeWidth="1.5"
            >
              <rect x="3.75" y="4.5" width="6" height="6" rx="1.125" />
              <path strokeLinecap="round" strokeLinejoin="round" d="M12 6h8.25M12 8.25h6" />
              <rect x="3.75" y="13.5" width="6" height="6" rx="1.125" />
              <path strokeLinecap="round" strokeLinejoin="round" d="M12 15h8.25M12 17.25h6" />
            </svg>
          </button>
          <button
            type="button"
            onClick={() => updateViewMode('list')}
            className={viewButtonClass(viewMode === 'list')}
            title="List view"
            aria-label="List view"
            aria-pressed={viewMode === 'list'}
          >
            <svg
              className="h-5 w-5"
              fill="none"
              stroke="currentColor"
              viewBox="0 0 24 24"
              strokeWidth="1.5"
            >
              <path
                strokeLinecap="round"
                strokeLinejoin="round"
                d="M8.25 6.75h12M8.25 12h12m-12 5.25h12M3.75 6.75h.007v.008H3.75V6.75Zm.375 0a.375.375 0 1 1-.75 0 .375.375 0 0 1 .75 0ZM3.75 12h.007v.008H3.75V12Zm.375 0a.375.375 0 1 1-.75 0 .375.375 0 0 1 .75 0Zm-.375 5.25h.007v.008H3.75v-.008Zm.375 0a.375.375 0 1 1-.75 0 .375.375 0 0 1 .75 0Z"
              />
            </svg>
          </button>
        </div>
      </div>
      {viewMode === 'list' ? (
        <ListView
          books={books}
          onDetails={onDetails}
          onDownload={onDownload}
          onGetReleases={onGetReleases}
          getButtonState={getButtonState}
          getUniversalButtonState={getUniversalButtonState}
          showSeriesPosition={sortValue === 'series_order'}
          onShowToast={onShowToast}
          pendingRequests={pendingRequests}
        />
      ) : (
        <div
          id="results-grid"
          className={`grid gap-3 sm:gap-5 ${!isDesktop ? GRID_CLASSES.mobile : GRID_CLASSES[viewMode]}`}
        >
          {renderBookItems(books)}
        </div>
      )}
      {books.length === 0 && <div className="mt-4 text-sm opacity-80">No results found.</div>}

      {(extras.length > 0 || editions.length > 0) && (
        <div className="mt-8 space-y-3">
          {extras.length > 0 && (
            <SeriesDisclosureSection
              id={extrasSectionId}
              title="Novellas & extras"
              ariaLabel={`Novellas and extras (${extras.length})`}
              count={extras.length}
              expanded={extrasExpanded}
              onToggle={() => setExpandedExtrasKey(extrasExpanded ? '' : extrasKey)}
            >
              {renderSeriesItems(extras)}
            </SeriesDisclosureSection>
          )}

          {editions.length > 0 && (
            <SeriesDisclosureSection
              id={editionsSectionId}
              title="Editions & split parts"
              ariaLabel={`Editions and split parts (${editions.length})`}
              count={editions.length}
              expanded={editionsExpanded}
              onToggle={() => setExpandedEditionsKey(editionsExpanded ? '' : editionsKey)}
            >
              {renderSeriesItems(editions)}
            </SeriesDisclosureSection>
          )}
        </div>
      )}

      {/* Load More button (universal mode pagination) */}
      {searchMode === 'universal' && hasMore && onLoadMore && (
        <div className="mt-12 flex flex-col items-center gap-2">
          <button
            type="button"
            onClick={onLoadMore}
            disabled={isLoadingMore}
            className={`rounded-full px-3 py-2 text-sm font-medium transition-all duration-200 ${
              isLoadingMore
                ? 'cursor-wait bg-gray-300 text-gray-500 dark:bg-gray-600 dark:text-gray-400'
                : 'press-primary-emerald bg-emerald-600 text-white'
            }`}
          >
            {isLoadingMore ? (
              <span className="flex items-center gap-2">
                <svg className="h-4 w-4 animate-spin" viewBox="0 0 24 24">
                  <circle
                    className="opacity-25"
                    cx="12"
                    cy="12"
                    r="10"
                    stroke="currentColor"
                    strokeWidth="4"
                    fill="none"
                  />
                  <path
                    className="opacity-75"
                    fill="currentColor"
                    d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z"
                  />
                </svg>
                Loading...
              </span>
            ) : (
              'Load More'
            )}
          </button>
          {totalFound !== undefined && totalFound > 0 && (
            <span className="text-sm text-gray-500 dark:text-gray-400">
              Showing {books.length} of {totalFound} results
            </span>
          )}
        </div>
      )}
    </section>
  );
};

interface SortControlProps {
  value: string;
  onChange: (value: string) => void;
  metadataSortOptions?: SortOption[];
}

// Default universal mode sort options (fallback if not provided by API)
const DEFAULT_UNIVERSAL_SORT_OPTIONS: SortOption[] = [
  { value: 'relevance', label: 'Most relevant' },
];

const SortControl = ({ value, onChange, metadataSortOptions }: SortControlProps) => {
  const { searchMode } = useSearchMode();
  // Use different sort options based on search mode
  // For universal mode, use dynamic options from API (with fallback)
  let sortOptions = SORT_OPTIONS;
  if (searchMode === 'universal') {
    sortOptions =
      metadataSortOptions && metadataSortOptions.length > 0
        ? metadataSortOptions
        : DEFAULT_UNIVERSAL_SORT_OPTIONS;
  }
  const selected = sortOptions.find((option) => option.value === value) ?? sortOptions[0];
  const isNonDefaultSort = selected.value !== sortOptions[0]?.value;
  let activeSortColor = 'text-gray-900 dark:text-gray-100';
  if (isNonDefaultSort) {
    activeSortColor =
      searchMode === 'universal' ? 'text-(--accent-text)' : 'text-(--direct-accent-text)';
  }

  return (
    <Dropdown
      align="left"
      widthClassName="w-auto"
      panelClassName="w-60 sm:w-72"
      maxMenuHeight={420}
      renderTrigger={({ isOpen, toggle }) => (
        <button
          type="button"
          onClick={toggle}
          className={`press-hover-action relative flex items-center gap-2 rounded-full px-3 py-2 transition-none focus:outline-hidden focus-visible:ring-2 focus-visible:ring-emerald-500/50 ${activeSortColor} ${
            isOpen ? 'bg-(--hover-action)' : ''
          } animate-pop-up`}
          data-active={isNonDefaultSort}
          aria-haspopup="listbox"
          aria-expanded={isOpen}
          aria-label="Change sort order"
        >
          <svg
            xmlns="http://www.w3.org/2000/svg"
            fill="none"
            viewBox="0 0 24 24"
            strokeWidth={1.5}
            stroke="currentColor"
            aria-hidden="true"
            className="h-5 w-5 sm:h-6 sm:w-6"
          >
            <path
              strokeLinecap="round"
              strokeLinejoin="round"
              d="M3 7.5 7.5 3m0 0L12 7.5M7.5 3v13.5m13.5 0L16.5 21m0 0L12 16.5m4.5 4.5V7.5"
            />
          </svg>
          <span className="text-sm font-medium whitespace-nowrap">{selected.label}</span>
        </button>
      )}
    >
      {({ close }) => (
        <div role="listbox" aria-label="Sort results" className="p-1">
          {sortOptions.map((option) => {
            const isSelected = option.value === selected.value;
            let sortOptionClassName = 'hover-surface';
            if (isSelected) {
              sortOptionClassName =
                searchMode === 'universal'
                  ? 'dropdown-option-selected'
                  : 'dropdown-option-selected dropdown-option-selected-direct';
            }
            return (
              <button
                type="button"
                key={option.value || 'default'}
                className={`flex min-h-10 w-full items-center justify-between gap-2 rounded-lg px-3 py-2 text-left text-sm transition-none md:min-h-0 ${sortOptionClassName}`}
                onClick={() => {
                  onChange(option.value);
                  close();
                }}
                role="option"
                aria-selected={isSelected}
              >
                <span>{option.label}</span>
                {isSelected && (
                  <span className="dropdown-option-check" aria-hidden="true">
                    <svg
                      xmlns="http://www.w3.org/2000/svg"
                      fill="none"
                      viewBox="0 0 24 24"
                      strokeWidth={3}
                      stroke="currentColor"
                      className="h-3 w-3"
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
            );
          })}
        </div>
      )}
    </Dropdown>
  );
};
