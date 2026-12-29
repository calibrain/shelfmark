import { useState } from 'react';

import { useSearchMode } from '../../contexts/SearchModeContext';
import type { Book, ButtonStateInfo } from '../../types';
import { getDownloadsCount } from '../../types';
import { bookSupportsTargets } from '../../utils/bookTargetLoader';
import { isCoverLoaded, markCoverLoaded } from '../../utils/coverCache';
import type { PendingRequestKeys } from '../../utils/requestedBooks';
import { NO_PENDING_REQUESTS, requestedFormats } from '../../utils/requestedBooks';
import { BookActionButton } from '../BookActionButton';
import { BookTargetDropdown } from '../BookTargetDropdown';
import { DisplayFieldBadges, LibraryBadges, RequestedBadges, ownedFormats } from '../shared';

const SkeletonLoader = () => <div className="skeleton-shimmer h-full w-full animate-pulse" />;

interface CardViewProps {
  book: Book;
  onDetails: (id: string) => Promise<void>;
  onDownload: (book: Book) => Promise<void>;
  onGetReleases: (book: Book) => Promise<void>;
  buttonState: ButtonStateInfo;
  animationDelay?: number;
  showSeriesPosition?: boolean;
  onShowToast?: (message: string, type: 'success' | 'error' | 'info') => void;
  pendingRequests?: PendingRequestKeys;
}

export const CardView = ({
  book,
  onDetails,
  onDownload,
  onGetReleases,
  buttonState,
  animationDelay = 0,
  showSeriesPosition = false,
  onShowToast,
  pendingRequests = NO_PENDING_REQUESTS,
}: CardViewProps) => {
  const { searchMode } = useSearchMode();
  const [isLoadingDetails, setIsLoadingDetails] = useState(false);
  const [isLoadingReleases, setIsLoadingReleases] = useState(false);
  const [imageLoaded, setImageLoaded] = useState(() => isCoverLoaded(book.preview));
  const [imageError, setImageError] = useState(false);
  const [isHovered, setIsHovered] = useState(false);
  const [dropdownOpen, setDropdownOpen] = useState(false);
  const targetProvider = book.provider;
  const targetBookId = book.provider_id;
  const hasBadges =
    ownedFormats(book.library).length > 0 || requestedFormats(book, pendingRequests).length > 0;
  let zIndex: number | undefined;
  if (dropdownOpen) {
    zIndex = 20;
  } else if (isHovered) {
    zIndex = 10;
  }

  const handleDetails = async (id: string) => {
    setIsLoadingDetails(true);
    try {
      await onDetails(id);
    } finally {
      setIsLoadingDetails(false);
    }
  };

  const handleGetReleases = async (selectedBook: Book) => {
    setIsLoadingReleases(true);
    try {
      await onGetReleases(selectedBook);
    } finally {
      setIsLoadingReleases(false);
    }
  };

  return (
    // eslint-disable-next-line jsx-a11y/no-noninteractive-element-interactions -- mouse handlers drive a decorative hover shadow only; no interactive behavior requiring keyboard support
    <article
      className="book-card space-between animate-pop-up relative flex h-full w-full flex-col transition-shadow duration-300 max-sm:h-[180px] max-sm:flex-row sm:max-w-[292px] sm:flex-col"
      style={{
        background: 'var(--bg-soft)',
        borderRadius: '.75rem',
        boxShadow: isHovered || dropdownOpen ? '0 10px 30px rgba(0, 0, 0, 0.15)' : 'none',
        zIndex,
        animationDelay: `${animationDelay}ms`,
        animationFillMode: 'both',
      }}
      onMouseEnter={() => {
        if (window.matchMedia('(hover: hover)').matches) {
          setIsHovered(true);
        }
      }}
      onMouseLeave={() => setIsHovered(false)}
    >
      <div className="relative aspect-[2/3] w-full max-sm:h-full max-sm:w-[120px] max-sm:shrink-0 sm:w-full">
        <div className="absolute inset-0 overflow-hidden max-sm:rounded-l-[.75rem] sm:rounded-t-[.75rem]">
          {book.preview && !imageError ? (
            <>
              {!imageLoaded && (
                <div className="absolute inset-0">
                  <SkeletonLoader />
                </div>
              )}
              <img
                src={book.preview}
                alt={book.title || 'Book cover'}
                className="h-full w-full"
                loading="lazy"
                style={{
                  opacity: imageLoaded ? 1 : 0,
                  transition: 'opacity 0.3s ease-in-out',
                  objectFit: 'cover',
                  objectPosition: 'top',
                }}
                onLoad={() => {
                  markCoverLoaded(book.preview);
                  setImageLoaded(true);
                }}
                onError={() => setImageError(true)}
              />
            </>
          ) : (
            <div
              className="flex h-full w-full items-center justify-center text-sm opacity-50"
              style={{ background: 'var(--border-muted)' }}
            >
              No Cover
            </div>
          )}

          <div
            className="pointer-events-none absolute inset-0 bg-white transition-opacity duration-300"
            style={{ opacity: isHovered || dropdownOpen ? 0.02 : 0 }}
          />
        </div>
      </div>

      <div className="flex flex-col gap-2 p-4 max-sm:min-w-0 max-sm:flex-1 max-sm:justify-between max-sm:gap-2 max-sm:p-3 max-sm:py-2 sm:flex sm:flex-1 sm:flex-col sm:justify-end">
        <div className="min-w-0">
          <h3
            className="line-clamp-2 text-base leading-tight font-semibold max-sm:min-w-0"
            title={book.title || 'Untitled'}
          >
            {showSeriesPosition && book.series_position != null && (
              <span className="mr-1.5 inline-flex shrink-0 items-center rounded-md border border-emerald-700 bg-emerald-600 px-1.5 py-0.5 align-middle text-[10px] leading-none font-bold text-white">
                #{book.series_position}
              </span>
            )}
            {book.title || 'Untitled'}
          </h3>
          <p className="mt-0.5 truncate text-sm opacity-80 max-sm:min-w-0 max-sm:text-xs">
            {book.author || 'Unknown author'}
          </p>
          <div className="mt-2 flex items-center justify-between gap-2 text-xs max-sm:gap-1 max-sm:text-[10px]">
            <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 max-sm:gap-x-1">
              <span className="opacity-70">{book.year || '-'}</span>
              {hasBadges && (
                <div className="flex flex-wrap gap-1">
                  <LibraryBadges library={book.library} />
                  <RequestedBadges book={book} pendingRequests={pendingRequests} />
                </div>
              )}
            </div>
            <div className="hidden shrink-0 items-center gap-0.5 sm:flex">
              {bookSupportsTargets(book) && targetProvider && targetBookId && (
                <BookTargetDropdown
                  provider={targetProvider}
                  bookId={targetBookId}
                  onShowToast={onShowToast}
                  variant="icon"
                  className="press-hover-surface press-opacity h-8 w-8 shrink-0 rounded-full text-(--text) opacity-75 focus-visible:ring-2 focus-visible:ring-sky-500/50 focus-visible:outline-hidden [&_svg]:h-4 [&_svg]:w-4"
                  onOpenChange={setDropdownOpen}
                />
              )}
              <button
                type="button"
                className="press-hover-surface press-opacity inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-full text-(--text) opacity-75 transition-none focus-visible:ring-2 focus-visible:ring-sky-500/50 focus-visible:outline-hidden disabled:opacity-50"
                onClick={(e) => {
                  e.stopPropagation();
                  void handleDetails(book.id);
                }}
                disabled={isLoadingDetails}
                aria-label="Book info"
                title="Book info"
              >
                {isLoadingDetails ? (
                  <div className="h-3.5 w-3.5 animate-spin rounded-full border-2 border-current border-t-transparent" />
                ) : (
                  <svg className="h-4 w-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                    <path
                      strokeLinecap="round"
                      strokeLinejoin="round"
                      strokeWidth={1.75}
                      d="M13 16h-1v-4h-1m1-4h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z"
                    />
                  </svg>
                )}
              </button>
            </div>
          </div>
        </div>

        <div className="mt-auto flex w-full flex-col gap-2">
          <div
            className={`w-full ${
              searchMode === 'universal' && book.display_fields && book.display_fields.length > 0
                ? ''
                : 'mt-1 flex flex-wrap items-center gap-2 text-xs opacity-70 max-sm:gap-1 max-sm:text-[10px]'
            }`}
          >
            {searchMode === 'universal' && book.display_fields && book.display_fields.length > 0 ? (
              <DisplayFieldBadges
                fields={book.display_fields.filter((f) => f.icon !== 'editions')}
                pairLayout
              />
            ) : (
              <>
                <span>{book.language || '-'}</span>
                <span>•</span>
                <span>{book.format || '-'}</span>
                {book.size && (
                  <>
                    <span>•</span>
                    <span>{book.size}</span>
                  </>
                )}
                {searchMode !== 'universal' &&
                  (() => {
                    const d = getDownloadsCount(book);
                    return d != null && d > 0 ? (
                      <>
                        <span>•</span>
                        <span>{d.toLocaleString()}</span>
                      </>
                    ) : null;
                  })()}
              </>
            )}
          </div>
          <div className="flex items-center gap-1.5 sm:hidden">
            {bookSupportsTargets(book) && targetProvider && targetBookId && (
              <BookTargetDropdown
                provider={targetProvider}
                bookId={targetBookId}
                onShowToast={onShowToast}
                variant="icon"
                className="press-hover-surface press-opacity inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-full text-(--text) opacity-75 focus-visible:ring-2 focus-visible:ring-sky-500/50 focus-visible:outline-hidden [&_svg]:h-4 [&_svg]:w-4"
                onOpenChange={setDropdownOpen}
              />
            )}
            <button
              type="button"
              className="flex flex-1 items-center justify-center gap-1 rounded-sm border px-2 py-1.5 text-xs"
              onClick={() => {
                void handleDetails(book.id);
              }}
              style={{ borderColor: 'var(--border-muted)' }}
              disabled={isLoadingDetails}
            >
              <span className="details-button-text">{isLoadingDetails ? 'Loading' : 'Info'}</span>
              <div
                className={`details-spinner h-3 w-3 rounded-full border-2 border-current border-t-transparent ${isLoadingDetails ? '' : 'hidden'}`}
              />
            </button>
            <BookActionButton
              book={book}
              buttonState={buttonState}
              onDownload={onDownload}
              onGetReleases={(selectedBook) => {
                void handleGetReleases(selectedBook);
              }}
              isLoadingReleases={isLoadingReleases}
              size="sm"
              className="flex-1"
            />
          </div>
        </div>
      </div>

      <BookActionButton
        book={book}
        buttonState={buttonState}
        onDownload={onDownload}
        onGetReleases={(selectedBook) => {
          void handleGetReleases(selectedBook);
        }}
        isLoadingReleases={isLoadingReleases}
        className="hidden rounded-none sm:flex"
        fullWidth
        style={{
          borderBottomLeftRadius: '.75rem',
          borderBottomRightRadius: '.75rem',
        }}
      />
    </article>
  );
};
