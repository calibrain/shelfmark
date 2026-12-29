import { useState, type CSSProperties } from 'react';

import { useSearchMode } from '../../contexts/SearchModeContext';
import type { Book, ButtonStateInfo, DisplayField } from '../../types';
import { getDownloadsCount } from '../../types';
import { bookSupportsTargets } from '../../utils/bookTargetLoader';
import { getFormatColor, getLanguageColor } from '../../utils/colorMaps';
import { isCoverLoaded, markCoverLoaded } from '../../utils/coverCache';
import type { PendingRequestKeys } from '../../utils/requestedBooks';
import { NO_PENDING_REQUESTS } from '../../utils/requestedBooks';
import { BookActionButton } from '../BookActionButton';
import { BookTargetDropdown } from '../BookTargetDropdown';
import { DisplayFieldIcon, DisplayFieldBadge, LibraryBadges, RequestedBadges } from '../shared';

interface ListViewProps {
  books: Book[];
  onDetails: (id: string) => Promise<void>;
  onDownload: (book: Book) => Promise<void>;
  onGetReleases: (book: Book) => Promise<void>;
  getButtonState: (bookId: string) => ButtonStateInfo;
  getUniversalButtonState: (bookId: string) => ButtonStateInfo;
  showSeriesPosition?: boolean;
  onShowToast?: (message: string, type: 'success' | 'error' | 'info') => void;
  pendingRequests?: PendingRequestKeys;
}

const getKeyedDisplayFields = (fields: DisplayField[]) => {
  const signatureCounts = new Map<string, number>();

  return fields.map((field) => {
    const signature = [field.icon ?? 'none', field.label, field.value].join('|');
    const nextCount = (signatureCounts.get(signature) ?? 0) + 1;
    signatureCounts.set(signature, nextCount);

    return {
      field,
      key: nextCount === 1 ? signature : `${signature}|${nextCount}`,
    };
  });
};

const mobileFieldPriority = (icon?: string) => {
  if (icon === 'star') return 0;
  if (icon === 'clock' || icon === 'book') return 1;
  if (icon === 'microphone') return 2;
  if (icon === 'users') return 3;
  return 4;
};

const ListViewThumbnail = ({
  preview,
  title,
  coverAspect,
}: {
  preview?: string;
  title?: string;
  coverAspect?: string;
}) => {
  const [imageLoaded, setImageLoaded] = useState(() => isCoverLoaded(preview));
  const [imageError, setImageError] = useState(false);
  const isSquare = coverAspect === 'square';
  const sizeClass = isSquare ? 'w-10 h-10 sm:w-14 sm:h-14' : 'w-7 h-10 sm:w-10 sm:h-14';

  if (!preview || imageError) {
    return (
      <div
        className={`${sizeClass} flex items-center justify-center rounded-sm bg-gray-200 text-[8px] font-medium text-gray-500 sm:text-[9px] dark:bg-gray-700 dark:text-gray-300`}
        aria-label="No cover available"
      >
        No Cover
      </div>
    );
  }

  return (
    <div
      className={`relative ${sizeClass} overflow-hidden rounded-sm border border-white/40 bg-gray-100 dark:border-gray-700/70 dark:bg-gray-800`}
    >
      {!imageLoaded && <div className="skeleton-shimmer absolute inset-0 animate-pulse" />}
      <img
        src={preview}
        alt={title || 'Book cover'}
        className={`h-full w-full object-cover ${isSquare ? 'object-center' : 'object-top'}`}
        loading="lazy"
        onLoad={() => {
          markCoverLoaded(preview);
          setImageLoaded(true);
        }}
        onError={() => setImageError(true)}
        style={{ opacity: imageLoaded ? 1 : 0, transition: 'opacity 0.2s ease-in-out' }}
      />
    </div>
  );
};

export const ListView = ({
  books,
  onDetails,
  onDownload,
  onGetReleases,
  getButtonState,
  getUniversalButtonState,
  showSeriesPosition = false,
  onShowToast,
  pendingRequests = NO_PENDING_REQUESTS,
}: ListViewProps) => {
  const { searchMode } = useSearchMode();
  const [detailsLoadingId, setDetailsLoadingId] = useState<string | null>(null);
  const [releasesLoadingId, setReleasesLoadingId] = useState<string | null>(null);
  const [openDropdownBookId, setOpenDropdownBookId] = useState<string | null>(null);

  if (books.length === 0) {
    return null;
  }

  const handleDetails = async (bookId: string) => {
    setDetailsLoadingId(bookId);
    try {
      await onDetails(bookId);
    } finally {
      setDetailsLoadingId((current) => (current === bookId ? null : current));
    }
  };

  const handleGetReleases = async (book: Book) => {
    setReleasesLoadingId(book.id);
    try {
      await onGetReleases(book);
    } finally {
      setReleasesLoadingId((current) => (current === book.id ? null : current));
    }
  };

  const isUniversal = searchMode === 'universal';
  const hasYearColumn = books.some((book) => Boolean(book.year));
  const hasRatingColumn =
    isUniversal && books.some((book) => book.display_fields?.some((f) => f.icon === 'star'));
  const hasReadersColumn =
    isUniversal && books.some((book) => book.display_fields?.some((f) => f.icon === 'users'));
  const hasPagesColumn =
    isUniversal && books.some((book) => book.display_fields?.some((f) => f.icon === 'book'));
  const hasAudioColumn =
    isUniversal && books.some((book) => book.display_fields?.some((f) => f.icon === 'clock'));
  const hasNarratorColumn =
    isUniversal && books.some((book) => book.display_fields?.some((f) => f.icon === 'microphone'));
  const hasLanguageColumn = !isUniversal && books.some((book) => Boolean(book.language));
  const hasFormatColumn = !isUniversal && books.some((book) => Boolean(book.format));
  const hasSizeColumn = !isUniversal && books.some((book) => Boolean(book.size));
  const hasDownloadsColumn =
    !isUniversal &&
    books.some((book) => {
      const d = getDownloadsCount(book);
      return d != null && d > 0;
    });
  const desktopColumns = [
    'auto',
    'minmax(0,2fr)',
    ...(hasYearColumn ? ['minmax(50px,0.25fr)'] : []),
    ...(isUniversal
      ? [
          ...(hasRatingColumn ? ['minmax(72px,0.5fr)'] : []),
          ...(hasReadersColumn ? ['minmax(56px,0.4fr)'] : []),
          ...(hasPagesColumn ? ['minmax(56px,0.4fr)'] : []),
          ...(hasAudioColumn ? ['minmax(64px,0.45fr)'] : []),
          ...(hasNarratorColumn ? ['minmax(92px,0.7fr)'] : []),
        ]
      : [
          ...(hasLanguageColumn ? ['minmax(60px,0.3fr)'] : []),
          ...(hasFormatColumn ? ['minmax(60px,0.3fr)'] : []),
          ...(hasSizeColumn ? ['minmax(60px,0.3fr)'] : []),
          ...(hasDownloadsColumn ? ['minmax(70px,0.35fr)'] : []),
        ]),
    'auto',
  ].join(' ');
  const listGridStyle: CSSProperties & { '--list-cols': string } = {
    '--list-cols': desktopColumns,
  };

  return (
    <article
      className="w-full overflow-hidden rounded-2xl"
      style={{
        background: 'var(--bg-soft)',
        boxShadow: '0 10px 30px rgba(15, 23, 42, 0.08)',
      }}
      role="region"
      aria-label="List view of books"
    >
      <div className="w-full divide-y divide-[color-mix(in_srgb,var(--border-muted)_60%,transparent)]">
        {books.map((book, index) => {
          // Use appropriate button state function based on search mode
          const buttonState =
            searchMode === 'universal' ? getUniversalButtonState(book.id) : getButtonState(book.id);
          const isLoadingDetails = detailsLoadingId === book.id;
          const ratingField = book.display_fields?.find((field) => field.icon === 'star');
          const readersField = book.display_fields?.find((field) => field.icon === 'users');
          const pagesField = book.display_fields?.find((field) => field.icon === 'book');
          const audioField = book.display_fields?.find((field) => field.icon === 'clock');
          const narratorField = book.display_fields?.find((field) => field.icon === 'microphone');
          const targetProvider = book.provider;
          const targetBookId = book.provider_id;
          const mobileDisplayFields =
            searchMode === 'universal' && book.display_fields
              ? getKeyedDisplayFields(
                  book.display_fields
                    .filter((field) => field.icon !== 'editions')
                    .toSorted(
                      (left, right) =>
                        mobileFieldPriority(left.icon) - mobileFieldPriority(right.icon),
                    )
                    .slice(0, 3),
                )
              : [];

          // Compute color styles for direct mode badges
          const languageColor = getLanguageColor(book.language);
          const formatColor = getFormatColor(book.format);

          return (
            <div
              key={book.id}
              className="hover-row animate-pop-up relative w-full px-1.5 py-1.5 transition-colors duration-200 sm:px-2 sm:py-2"
              style={{
                zIndex: openDropdownBookId === book.id ? 30 : undefined,
                animationDelay: `${index * 50}ms`,
                animationFillMode: 'both',
              }}
              role="article"
            >
              {/* Mobile and Desktop: Single row layout */}
              {/* Universal mode uses separate columns for each display field, direct mode uses language/format/size */}
              <div
                className="grid w-full grid-cols-[auto_minmax(0,1fr)_auto_auto] items-center gap-2 sm:grid-cols-[var(--list-cols)] sm:gap-x-0.5 sm:gap-y-1"
                style={listGridStyle}
              >
                {/* Thumbnail */}
                <div className="flex items-center pl-1 sm:pl-3">
                  <ListViewThumbnail
                    preview={book.preview}
                    title={book.title}
                    coverAspect={book.cover_aspect}
                  />
                </div>

                {/* Title and Author */}
                <div className="flex min-w-0 flex-col justify-center sm:pl-3">
                  <h3
                    className="line-clamp-1 flex items-center gap-2 text-xs leading-tight font-semibold min-[400px]:text-sm sm:line-clamp-2 sm:text-base"
                    title={book.title || 'Untitled'}
                  >
                    {showSeriesPosition && book.series_position != null && (
                      <span
                        className="mr-1.5 inline-flex shrink-0 rounded-sm border border-emerald-700 bg-emerald-600 px-1.5 py-0.5 text-[10px] font-bold text-white sm:text-xs"
                        style={{
                          boxShadow: '0 1px 4px rgba(0, 0, 0, 0.3)',
                          textShadow: '0 1px 2px rgba(0, 0, 0, 0.3)',
                        }}
                      >
                        #{book.series_position}
                      </span>
                    )}
                    <span className="truncate">{book.title || 'Untitled'}</span>
                  </h3>
                  <p className="truncate text-[10px] text-gray-600 min-[400px]:text-xs sm:text-sm dark:text-gray-300">
                    {book.author || 'Unknown author'}
                    {book.year && <span className="sm:hidden"> • {book.year}</span>}
                  </p>
                  <div className="mt-0.5 flex flex-wrap gap-1 empty:hidden">
                    <LibraryBadges library={book.library} />
                    <RequestedBadges book={book} pendingRequests={pendingRequests} />
                  </div>
                </div>

                {/* Mobile universal mode info */}
                <div className="flex flex-col items-end text-[10px] leading-tight opacity-70 sm:hidden">
                  {mobileDisplayFields.length > 0 ? (
                    mobileDisplayFields.map(({ field, key }) => (
                      <span key={key} className="flex items-center gap-0.5" title={field.label}>
                        <DisplayFieldIcon icon={field.icon} />
                        <span>{field.value}</span>
                      </span>
                    ))
                  ) : (
                    <>
                      {book.format && <span>{book.format}</span>}
                      {book.size && <span>{book.size}</span>}
                    </>
                  )}
                </div>

                {/* Year - Desktop only, omitted when no row has a year */}
                {hasYearColumn && (
                  <div className="hidden justify-center text-xs text-gray-700 sm:flex dark:text-gray-200">
                    {book.year || (
                      <span className="text-xs text-gray-500 dark:text-gray-400">-</span>
                    )}
                  </div>
                )}

                {/* Universal mode: Display fields as separate columns - Desktop only */}
                {isUniversal && hasRatingColumn && (
                  <div className="hidden justify-start sm:flex">
                    {ratingField ? (
                      <DisplayFieldBadge field={ratingField} />
                    ) : (
                      <span className="text-xs text-gray-500 dark:text-gray-400">-</span>
                    )}
                  </div>
                )}
                {isUniversal && hasReadersColumn && (
                  <div className="hidden justify-start sm:flex">
                    {readersField ? (
                      <DisplayFieldBadge field={readersField} />
                    ) : (
                      <span className="text-xs text-gray-500 dark:text-gray-400">-</span>
                    )}
                  </div>
                )}
                {isUniversal && hasPagesColumn && (
                  <div className="hidden justify-start sm:flex">
                    {pagesField ? (
                      <DisplayFieldBadge field={pagesField} />
                    ) : (
                      <span className="text-xs text-gray-500 dark:text-gray-400">-</span>
                    )}
                  </div>
                )}
                {isUniversal && hasAudioColumn && (
                  <div className="hidden justify-start sm:flex">
                    {audioField ? (
                      <DisplayFieldBadge field={audioField} />
                    ) : (
                      <span className="text-xs text-gray-500 dark:text-gray-400">-</span>
                    )}
                  </div>
                )}
                {isUniversal && hasNarratorColumn && (
                  <div className="hidden justify-start sm:flex">
                    {narratorField ? (
                      <DisplayFieldBadge field={narratorField} />
                    ) : (
                      <span className="text-xs text-gray-500 dark:text-gray-400">-</span>
                    )}
                  </div>
                )}

                {/* Direct mode: Language Badge - Desktop only */}
                {hasLanguageColumn && (
                  <div className="hidden justify-center sm:flex">
                    {book.language ? (
                      <span
                        className={`${languageColor.bg} ${languageColor.text} rounded-md px-2 py-0.5 text-[11px] font-semibold tracking-wide uppercase`}
                        title={book.language}
                      >
                        {book.language}
                      </span>
                    ) : (
                      <span className="text-xs text-gray-500 dark:text-gray-400">-</span>
                    )}
                  </div>
                )}

                {/* Direct mode: Format Badge - Desktop only */}
                {hasFormatColumn && (
                  <div className="hidden justify-center sm:flex">
                    {book.format ? (
                      <span
                        className={`${formatColor.bg} ${formatColor.text} rounded-md px-2 py-0.5 text-[11px] font-semibold tracking-wide uppercase`}
                        title={book.format}
                      >
                        {book.format}
                      </span>
                    ) : (
                      <span className="text-xs text-gray-500 dark:text-gray-400">-</span>
                    )}
                  </div>
                )}

                {/* Direct mode: Size - Desktop only */}
                {hasSizeColumn && (
                  <div className="hidden justify-center text-xs text-gray-700 sm:flex dark:text-gray-200">
                    {book.size || (
                      <span className="text-xs text-gray-500 dark:text-gray-400">-</span>
                    )}
                  </div>
                )}

                {/* Direct mode: Downloads - Desktop only */}
                {hasDownloadsColumn && (
                  <div className="hidden justify-center text-xs text-gray-700 sm:flex dark:text-gray-200">
                    {(() => {
                      const d = getDownloadsCount(book);
                      return d != null && d > 0 ? d.toLocaleString() : '-';
                    })()}
                  </div>
                )}

                {/* Action Buttons */}
                <div className="flex flex-row justify-end gap-0.5 sm:gap-1 sm:pr-3">
                  {bookSupportsTargets(book) && targetProvider && targetBookId && (
                    <BookTargetDropdown
                      provider={targetProvider}
                      bookId={targetBookId}
                      onShowToast={onShowToast}
                      variant="icon"
                      onOpenChange={(isOpen) => setOpenDropdownBookId(isOpen ? book.id : null)}
                    />
                  )}
                  <button
                    type="button"
                    className="hover-action flex items-center justify-center rounded-full p-1.5 text-gray-600 transition-all duration-200 sm:p-2 dark:text-gray-200"
                    onClick={() => {
                      void handleDetails(book.id);
                    }}
                    disabled={isLoadingDetails}
                    aria-label={`View info for ${book.title || 'this book'}`}
                  >
                    {isLoadingDetails ? (
                      <div className="h-4 w-4 animate-spin rounded-full border-2 border-current border-t-transparent sm:h-5 sm:w-5" />
                    ) : (
                      <svg
                        className="h-4 w-4 sm:h-5 sm:w-5"
                        fill="none"
                        stroke="currentColor"
                        viewBox="0 0 24 24"
                        strokeWidth="1.5"
                      >
                        <path
                          strokeLinecap="round"
                          strokeLinejoin="round"
                          d="M13 16h-1v-4h-1m1-4h.01M12 20a8 8 0 100-16 8 8 0 000 16z"
                        />
                      </svg>
                    )}
                  </button>
                  <BookActionButton
                    book={book}
                    buttonState={buttonState}
                    onDownload={onDownload}
                    onGetReleases={(selectedBook) => {
                      void handleGetReleases(selectedBook);
                    }}
                    isLoadingReleases={releasesLoadingId === book.id}
                    variant="icon"
                    size="md"
                  />
                </div>
              </div>
            </div>
          );
        })}
      </div>
    </article>
  );
};
