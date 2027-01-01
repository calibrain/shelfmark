import {
  useCallback,
  useLayoutEffect,
  useRef,
  useState,
  type MouseEvent as ReactMouseEvent,
  type TouchEvent as ReactTouchEvent,
} from 'react';
import { createPortal } from 'react-dom';

import { useDescriptionOverflow } from '../hooks/releaseModal/useDescriptionOverflow';
import { useBackButtonHandler } from '../hooks/useBackButton';
import { useBodyScrollLock } from '../hooks/useBodyScrollLock';
import { useCoverPreview } from '../hooks/useCoverPreview';
import { useDialogFocus } from '../hooks/useDialogFocus';
import { useEscapeKey } from '../hooks/useEscapeKey';
import { useMediaQuery } from '../hooks/useMediaQuery';
import { useDependencyEffect, useMountEffect } from '../hooks/useMountEffect';
import type { Book, ButtonStateInfo, SimilarBook } from '../types';
import { isMetadataBook } from '../types';
import { bookSupportsTargets } from '../utils/bookTargetLoader';
import {
  getLoadedCoverImage,
  isCoverLoaded,
  markCoverLoaded,
  preloadCovers,
} from '../utils/coverCache';
import { isUserCancelledError } from '../utils/errors';
import { prefersReducedMotion } from '../utils/prefersReducedMotion';
import type { PendingRequestKeys } from '../utils/requestedBooks';
import { NO_PENDING_REQUESTS, requestedFormats } from '../utils/requestedBooks';
import {
  fadeOutModalOverlay,
  modalOverlayFor,
  restoreModalOverlay,
  setModalOverlaySwipeProgress,
} from '../utils/swipeOverlay';
import { BookTargetDropdown } from './BookTargetDropdown';
import { LibraryBadges, RequestedBadges, ownedFormats } from './shared';
import { SwipeDownGrabber } from './SwipeDownGrabber';

interface DetailsModalProps {
  book: Book | null;
  onClose: () => void;
  closeRequest?: number;
  onDownload: (book: Book) => Promise<void>;
  onFindDownloads?: (book: Book) => void; // For Universal mode
  onSearchSeries?: (seriesName: string, seriesId?: string) => void; // Callback to search for series
  onSearchAuthor?: (authorName: string) => void; // Callback to search for an author
  onOpenSimilarBook?: (providerId: string) => Promise<void> | void;
  onBack?: () => void;
  transitionDirection?: 'forward' | 'back' | null;
  buttonState: ButtonStateInfo;
  suppressEscape?: boolean;
  showReleaseSourceLinks?: boolean;
  onShowToast?: (message: string, type: 'success' | 'error' | 'info') => void;
  pendingRequests?: PendingRequestKeys;
}

interface DetailsModalAutoCloseProps {
  clearQueuing: () => void;
  closeModal: () => void;
}

const DetailsModalAutoClose = ({ clearQueuing, closeModal }: DetailsModalAutoCloseProps) => {
  useMountEffect(() => {
    clearQueuing();
    const timer = window.setTimeout(closeModal, 500);
    return () => window.clearTimeout(timer);
  });

  return null;
};

const hasValue = (value: string | undefined): value is string =>
  Boolean(value && value.trim() && value.trim() !== '-');

const isElementOverflowing = (element: HTMLElement): boolean =>
  element.scrollHeight > element.clientHeight + 1 || element.scrollWidth > element.clientWidth + 1;

interface AuthorSegment {
  key: string;
  text: string;
  isSeparator: boolean;
}

const splitAuthorSegments = (author: string): AuthorSegment[] => {
  const segments: AuthorSegment[] = [];
  let offset = 0;
  for (const [position, text] of author.split(/(\s*,\s*|\s+&\s+|\s+and\s+)/).entries()) {
    segments.push({ key: `${offset}:${text}`, text, isSeparator: position % 2 === 1 });
    offset += text.length;
  }
  return segments;
};

const buildAuthorSegments = (author: string, authors?: string[]): AuthorSegment[] => {
  const names = (authors ?? []).map((name) => name.trim()).filter(Boolean);
  if (names.length === 0) {
    return splitAuthorSegments(author);
  }
  const segments: AuthorSegment[] = [];
  let offset = 0;
  for (const [position, name] of names.entries()) {
    if (position > 0) {
      const separator = ', ';
      segments.push({ key: `${offset}:sep`, text: separator, isSeparator: true });
      offset += separator.length;
    }
    segments.push({ key: `${offset}:${name}`, text: name, isSeparator: false });
    offset += name.length;
  }
  return segments;
};

const formatPublicationDate = (value: string): string => {
  const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(value);
  if (!match) {
    return value;
  }
  const date = new Date(Date.UTC(Number(match[1]), Number(match[2]) - 1, Number(match[3])));
  return date.toLocaleDateString(undefined, {
    year: 'numeric',
    month: 'short',
    day: 'numeric',
    timeZone: 'UTC',
  });
};

const detailSectionHeadingClass =
  'text-[10px] font-semibold tracking-wider text-gray-500 uppercase sm:text-[11px] dark:text-gray-400';
const chipClassName =
  'shrink-0 rounded-md border border-(--border-muted) bg-(--bg-soft) px-2 py-0.5 text-[11px] font-medium text-gray-700 dark:text-gray-300';
const chipToggleClassName =
  'shrink-0 rounded-md border border-(--border-muted) bg-(--bg-soft) px-2 py-0.5 text-[11px] font-medium text-emerald-600 dark:text-emerald-400';

const ExpandableChipRow = ({
  label,
  values,
  expanded,
  compactToggle = false,
  onToggle,
}: {
  label: string;
  values: string[];
  expanded: boolean;
  compactToggle?: boolean;
  onToggle: () => void;
}) => {
  const containerRef = useRef<HTMLDivElement>(null);
  const measureRef = useRef<HTMLDivElement>(null);
  const [visibleCount, setVisibleCount] = useState(values.length);
  const [canToggle, setCanToggle] = useState(false);

  useLayoutEffect(() => {
    const container = containerRef.current;
    const measure = measureRef.current;
    if (!container || !measure) {
      return undefined;
    }
    const compute = () => {
      const available = container.clientWidth;
      const heading = measure.querySelector<HTMLElement>('[data-chip-heading]');
      const chips = Array.from(measure.querySelectorAll<HTMLElement>('[data-chip-item]'));
      const toggle = measure.querySelector<HTMLElement>('[data-chip-toggle]');
      if (!heading || !toggle || available <= 0 || chips.length === 0) {
        return;
      }
      const gap = 6;
      const headingWidth = heading.getBoundingClientRect().width;
      const toggleWidth = toggle.getBoundingClientRect().width;
      const chipWidths = chips.map((chip) => chip.getBoundingClientRect().width);
      const totalWidth = headingWidth + chipWidths.reduce((total, width) => total + gap + width, 0);
      if (totalWidth <= available) {
        setCanToggle(false);
        setVisibleCount(values.length);
        return;
      }
      let used = headingWidth;
      let count = 0;
      for (const width of chipWidths) {
        if (used + gap + width + gap + toggleWidth > available) {
          break;
        }
        used += gap + width;
        count += 1;
      }
      setCanToggle(true);
      setVisibleCount(Math.max(1, count));
    };
    compute();
    if (typeof ResizeObserver === 'undefined') {
      return undefined;
    }
    const observer = new ResizeObserver(compute);
    observer.observe(container);
    return () => observer.disconnect();
  }, [values]);

  const visibleValues = expanded ? values : values.slice(0, visibleCount);
  const showToggle = expanded || canToggle;
  let toggleLabel = 'Show more';
  if (expanded) {
    toggleLabel = 'Show less';
  } else if (compactToggle) {
    toggleLabel = `+${values.length - visibleValues.length}`;
  }
  const rowClass = `flex items-center gap-1.5 ${expanded ? 'flex-wrap' : 'flex-nowrap'}`;
  const content = (
    <>
      <span className={`${detailSectionHeadingClass} shrink-0`}>{label}</span>
      {visibleValues.map((value) => (
        <span key={value} className={chipClassName}>
          {value}
        </span>
      ))}
      {showToggle && <span className={chipToggleClassName}>{toggleLabel}</span>}
    </>
  );
  return (
    <div ref={containerRef} className="relative w-full">
      <div
        ref={measureRef}
        aria-hidden="true"
        className="pointer-events-none invisible absolute inset-x-0 top-0 flex flex-nowrap items-center gap-1.5"
      >
        <span data-chip-heading className={`${detailSectionHeadingClass} shrink-0`}>
          {label}
        </span>
        {values.map((value) => (
          <span key={value} data-chip-item className={chipClassName}>
            {value}
          </span>
        ))}
        <span data-chip-toggle className={chipToggleClassName}>
          {compactToggle ? '+99' : 'Show more'}
        </span>
      </div>
      {showToggle ? (
        <button
          type="button"
          onClick={onToggle}
          aria-expanded={expanded}
          className={`${rowClass} relative w-full p-0 text-left after:absolute after:-inset-y-2.5 after:content-[''] focus:outline-hidden focus-visible:ring-2 focus-visible:ring-emerald-500/50`}
        >
          {content}
        </button>
      ) : (
        <div className={rowClass}>{content}</div>
      )}
    </div>
  );
};

const setLayerStyle = (element: HTMLElement, styles: Record<string, string>) => {
  for (const [name, value] of Object.entries(styles)) {
    element.style.setProperty(name, value);
  }
};

const DetailsCover = ({
  preview,
  onError,
  width,
  height,
}: {
  preview?: string;
  onError: () => void;
  width: string;
  height: string;
}) => {
  const [loaded, setLoaded] = useState(() => isCoverLoaded(preview));
  const coverLoaded = loaded || isCoverLoaded(preview);
  const [aspectRatio, setAspectRatio] = useState<number | null>(() => {
    const cached = getLoadedCoverImage(preview);
    return cached && cached.naturalWidth > 0 && cached.naturalHeight > 0
      ? cached.naturalWidth / cached.naturalHeight
      : null;
  });
  const imageRef = useRef<HTMLImageElement>(null);
  const frameRef = useRef<HTMLDivElement>(null);

  useLayoutEffect(() => {
    const image = imageRef.current;
    if (image?.complete && image.naturalWidth > 0 && image.naturalHeight > 0) {
      markCoverLoaded(preview);
      setLoaded(true);
      setAspectRatio(image.naturalWidth / image.naturalHeight);
    }
  }, [preview]);

  useLayoutEffect(() => {
    const frame = frameRef.current;
    if (!frame || !preview) {
      return undefined;
    }
    const cached = getLoadedCoverImage(preview);
    if (!cached) {
      return undefined;
    }
    const sourceImage = imageRef.current;
    const borderRadius = sourceImage ? window.getComputedStyle(sourceImage).borderRadius : '';
    const boxShadow = sourceImage ? window.getComputedStyle(sourceImage).boxShadow : '';
    cached.alt = '';
    cached.setAttribute('aria-hidden', 'true');
    cached.style.cssText = `position:absolute;inset:0;width:100%;height:100%;object-fit:contain;opacity:1;transition:none;pointer-events:none;border-radius:${borderRadius};box-shadow:${boxShadow};`;
    frame.appendChild(cached);
    return () => {
      if (cached.parentElement === frame) {
        frame.removeChild(cached);
      }
    };
  }, [preview]);

  const heightUnit = height.replace(/^[0-9.]+/, '');
  const parsedHeight = Number.parseFloat(height);
  const frameWidth =
    aspectRatio && Number.isFinite(parsedHeight) && heightUnit
      ? `${(parsedHeight * aspectRatio).toFixed(4)}${heightUnit}`
      : width;

  if (!preview) {
    return (
      <div
        className="flex items-center justify-center rounded-lg border border-dashed border-(--border-muted) bg-(--panel-bg)/60 p-2 text-xs text-gray-500 sm:rounded-xl sm:p-6 sm:text-sm"
        style={{ width, height }}
      >
        No cover
      </div>
    );
  }

  return (
    <div ref={frameRef} className="relative" style={{ width: frameWidth, height }}>
      {!coverLoaded && (
        <div
          className="absolute inset-0 animate-pulse rounded-lg bg-(--bg-soft) sm:rounded-xl"
          aria-hidden="true"
        />
      )}
      <img
        ref={imageRef}
        src={preview}
        onError={onError}
        onLoad={(event) => {
          const image = event.currentTarget;
          markCoverLoaded(preview);
          setLoaded(true);
          if (image.naturalWidth > 0 && image.naturalHeight > 0) {
            setAspectRatio(image.naturalWidth / image.naturalHeight);
          }
        }}
        loading="eager"
        decoding="sync"
        alt="Book cover"
        className="absolute inset-0 h-full w-full rounded-lg object-contain shadow-lg sm:rounded-xl"
      />
    </div>
  );
};

const SimilarBookCover = ({ src, isLoading }: { src?: string; isLoading: boolean }) => {
  const [failedSrc, setFailedSrc] = useState<string | null>(null);
  const failed = failedSrc === src;
  const [ratioState, setRatioState] = useState<{ src: string; ratio: number } | null>(null);
  const [loadedSrc, setLoadedSrc] = useState<string | null>(() =>
    src && isCoverLoaded(src) ? src : null,
  );
  const imageRef = useRef<HTMLImageElement>(null);
  const ratio = src && ratioState?.src === src ? ratioState.ratio : null;
  const loaded = Boolean(src && (loadedSrc === src || isCoverLoaded(src)));

  useLayoutEffect(() => {
    const image = imageRef.current;
    if (src && image?.complete && image.naturalWidth > 0 && image.naturalHeight > 0) {
      markCoverLoaded(src);
      setLoadedSrc(src);
      setRatioState({ src, ratio: image.naturalWidth / image.naturalHeight });
    }
  }, [src]);

  if (!src || failed) {
    return (
      <div className="flex aspect-[2/3] w-full items-center justify-center rounded-md border border-(--border-muted) bg-(--panel-bg) p-1 text-center text-[9px] text-gray-500">
        No cover
      </div>
    );
  }
  let imageOpacity = 1;
  if (isLoading) {
    imageOpacity = 0.4;
  }
  return (
    <div
      className="relative w-full overflow-hidden rounded-md border border-(--border-muted) bg-(--panel-bg)"
      style={{ aspectRatio: ratio ?? '2 / 3' }}
    >
      {!loaded && <div className="skeleton-shimmer absolute inset-0 animate-pulse" />}
      <img
        ref={imageRef}
        src={src}
        alt=""
        loading="eager"
        decoding="sync"
        onError={() => {
          setFailedSrc(src);
          setLoadedSrc(null);
        }}
        onLoad={(event) => {
          const image = event.currentTarget;
          markCoverLoaded(src);
          setLoadedSrc(src);
          if (image.naturalWidth > 0 && image.naturalHeight > 0) {
            setRatioState({ src, ratio: image.naturalWidth / image.naturalHeight });
          }
        }}
        style={{ opacity: imageOpacity }}
        className="h-full w-full object-contain"
      />
      {isLoading && (
        <div className="absolute inset-0 flex items-center justify-center text-[10px] font-medium text-gray-600 dark:text-gray-300">
          Loading…
        </div>
      )}
    </div>
  );
};

export const DetailsModal = ({
  book,
  onClose,
  closeRequest = 0,
  onDownload,
  onFindDownloads,
  onSearchSeries,
  onSearchAuthor,
  onOpenSimilarBook,
  onBack,
  transitionDirection,
  buttonState,
  suppressEscape = false,
  showReleaseSourceLinks = true,
  onShowToast,
  pendingRequests = NO_PENDING_REQUESTS,
}: DetailsModalProps) => {
  const [isQueuing, setIsQueuing] = useState(false);
  const [isClosing, setIsClosing] = useState(false);
  const skipBackOnCloseRef = useRef(false);
  const lastCloseRequestRef = useRef(closeRequest);
  const { coverPreview, onCoverError } = useCoverPreview(book?.preview);
  const isMobile = useMediaQuery('(max-width: 639px)');
  const surfaceRef = useRef<HTMLDivElement>(null);
  const scrollContentRef = useRef<HTMLDivElement>(null);
  const dismissSwipeRef = useRef<{ x: number; y: number; time: number } | null>(null);
  const dismissAxisRef = useRef<'none' | 'x' | 'y'>('none');
  const dismissStartedInHeaderRef = useRef(false);
  const dismissClosingRef = useRef(false);
  const suppressDismissClickRef = useRef(false);
  const swipeBackTimerRef = useRef<number | null>(null);
  const swipeBackExitedRef = useRef(false);
  const layerSnapshotsRef = useRef<HTMLElement[]>([]);
  const pendingForwardSnapshotRef = useRef<HTMLElement | null>(null);
  const snapshotScrollRef = useRef<WeakMap<HTMLElement, number[][]>>(new WeakMap());
  const savedBookScrollRef = useRef<Map<string, number>>(new Map());
  const layerTimerRef = useRef<number | null>(null);
  const snapshotsHiddenRef = useRef(false);
  const [descriptionExpandedBookId, setDescriptionExpandedBookId] = useState<string | null>(null);
  const [descriptionMaxHeightState, setDescriptionMaxHeightState] = useState<{
    bookId: string | null;
    value: number | null;
  }>({ bookId: null, value: null });
  const [genresExpandedBookId, setGenresExpandedBookId] = useState<string | null>(null);
  const [moodsExpandedBookId, setMoodsExpandedBookId] = useState<string | null>(null);
  const [headerExpandedBookId, setHeaderExpandedBookId] = useState<string | null>(null);
  const [headerNeedsClamp, setHeaderNeedsClamp] = useState(false);
  const [headerCanToggle, setHeaderCanToggle] = useState(false);
  const [authorsExpandedBookId, setAuthorsExpandedBookId] = useState<string | null>(null);
  const [authorNeedsClamp, setAuthorNeedsClamp] = useState(false);
  const authorMeasureRef = useRef<HTMLSpanElement>(null);
  const titleRef = useRef<HTMLHeadingElement>(null);
  const subtitleRef = useRef<HTMLParagraphElement>(null);
  const headingAreaRef = useRef<HTMLDivElement>(null);
  const headingMeasureRef = useRef<HTMLDivElement>(null);
  const textColumnRef = useRef<HTMLDivElement>(null);
  const bookId = book?.id ?? null;
  const descriptionExpanded = bookId !== null && descriptionExpandedBookId === bookId;
  const headerExpanded = bookId !== null && headerExpandedBookId === bookId;
  const authorsExpanded = bookId !== null && authorsExpandedBookId === bookId;
  const descriptionMaxHeight =
    bookId !== null && descriptionMaxHeightState.bookId === bookId
      ? descriptionMaxHeightState.value
      : null;
  const genresExpanded = bookId !== null && genresExpandedBookId === bookId;
  const moodsExpanded = bookId !== null && moodsExpandedBookId === bookId;
  const setDescriptionMaxHeight = useCallback(
    (value: number | null) => setDescriptionMaxHeightState({ bookId, value }),
    [bookId],
  );
  const [similarLoadingId, setSimilarLoadingId] = useState<string | null>(null);
  const [similarExpandedBookIds, setSimilarExpandedBookIds] = useState<Set<string>>(
    () => new Set(),
  );
  const [showAllSimilarBookIds, setShowAllSimilarBookIds] = useState<Set<string>>(() => new Set());
  const descriptionRef = useRef<HTMLParagraphElement>(null);
  const extraSimilarRef = useRef<HTMLDivElement>(null);
  const similarSectionRef = useRef<HTMLElement>(null);
  const closeTimeoutRef = useRef<number | null>(null);
  const descriptionOverflows = useDescriptionOverflow({
    descriptionRef,
    descriptionExpanded,
    descriptionKey: book?.description,
  });
  const toggleHeading = useCallback(() => {
    setHeaderExpandedBookId((current) => (current === bookId ? null : bookId));
  }, [bookId]);

  useLayoutEffect(() => {
    const area = headingAreaRef.current;
    if (!area || !headerCanToggle) {
      return undefined;
    }
    const handleHeadingAreaClick = (event: MouseEvent) => {
      const selection = typeof window !== 'undefined' ? window.getSelection?.() : null;
      if (selection && selection.toString().length > 0) {
        return;
      }
      const target = event.target;
      if (target instanceof Element && target.closest('button, a')) {
        return;
      }
      toggleHeading();
    };
    area.addEventListener('click', handleHeadingAreaClick);
    return () => area.removeEventListener('click', handleHeadingAreaClick);
  }, [headerCanToggle, toggleHeading]);

  useLayoutEffect(() => {
    const title = titleRef.current;
    const subtitle = subtitleRef.current;
    const headingArea = headingAreaRef.current;
    const headingMeasure = headingMeasureRef.current;
    const textColumn = textColumnRef.current;
    if (!title || !headingArea || !headingMeasure || !textColumn) {
      setHeaderNeedsClamp(false);
      setHeaderCanToggle(false);
      return undefined;
    }
    const updateOverflow = () => {
      const posterHeight = Number.parseFloat(window.getComputedStyle(textColumn).minHeight) || 0;
      const inner = headingArea.parentElement;
      if (!inner) {
        return;
      }
      const columnChildren = Array.from(textColumn.children).filter(
        (child): child is HTMLElement => child instanceof HTMLElement,
      );
      const rowGap = Number.parseFloat(window.getComputedStyle(textColumn).rowGap) || 0;
      const otherChildrenHeight = columnChildren.reduce(
        (total, child) => (child === inner ? total : total + child.offsetHeight),
        0,
      );
      const naturalContentHeight =
        inner.offsetHeight -
        headingArea.offsetHeight +
        headingMeasure.offsetHeight +
        otherChildrenHeight +
        rowGap * Math.max(0, columnChildren.length - 1);
      const shouldClamp = posterHeight > 0 && naturalContentHeight > posterHeight + 1;
      setHeaderNeedsClamp(shouldClamp);
      if (headerExpanded) {
        return;
      }
      setHeaderCanToggle(
        shouldClamp &&
          (isElementOverflowing(title) || (subtitle ? isElementOverflowing(subtitle) : false)),
      );
    };
    updateOverflow();
    if (typeof ResizeObserver === 'undefined') {
      window.addEventListener('resize', updateOverflow);
      return () => {
        window.removeEventListener('resize', updateOverflow);
      };
    }
    const observer = new ResizeObserver(updateOverflow);
    observer.observe(textColumn);
    observer.observe(title);
    observer.observe(headingMeasure);
    if (subtitle) {
      observer.observe(subtitle);
    }
    return () => observer.disconnect();
    // The book text is the trigger for re-measuring when the element is reused for a new book.
    // oxlint-disable-next-line react/exhaustive-effect-dependencies
  }, [book?.id, book?.title, book?.subtitle, headerExpanded, headerNeedsClamp]);

  useLayoutEffect(() => {
    const measurement = authorMeasureRef.current;
    const authorCount = buildAuthorSegments(book?.author ?? '', book?.authors).filter(
      (segment) => !segment.isSeparator && segment.text.trim(),
    ).length;
    if (!measurement || !book?.author || authorCount < 2) {
      setAuthorNeedsClamp(false);
      return undefined;
    }
    if (authorsExpanded) {
      return undefined;
    }
    const measure = () =>
      setAuthorNeedsClamp(measurement.scrollWidth > measurement.clientWidth + 1);
    measure();
    if (typeof ResizeObserver === 'undefined') {
      window.addEventListener('resize', measure);
      return () => window.removeEventListener('resize', measure);
    }
    const observer = new ResizeObserver(measure);
    observer.observe(measurement);
    return () => observer.disconnect();
    // The book text is the trigger for re-measuring when the element is reused for a new book.
    // oxlint-disable-next-line react/exhaustive-effect-dependencies
  }, [book?.id, book?.author, book?.authors, authorsExpanded, authorNeedsClamp]);

  const toggleDescription = useCallback(() => {
    const element = descriptionRef.current;
    if (!element) {
      return;
    }
    if (descriptionExpanded) {
      const start = element.clientHeight;
      const lineHeight = Number.parseFloat(window.getComputedStyle(element).lineHeight) || 21;
      const target = Math.round(lineHeight * (isMobile ? 4 : 5));
      setDescriptionMaxHeight(start);
      setDescriptionExpandedBookId(null);
      window.requestAnimationFrame(() => {
        setDescriptionMaxHeight(target);
        window.setTimeout(() => setDescriptionMaxHeight(null), 220);
      });
    } else {
      const start = element.clientHeight;
      setDescriptionMaxHeight(start);
      setDescriptionExpandedBookId(bookId);
      window.requestAnimationFrame(() => {
        setDescriptionMaxHeight(element.scrollHeight);
        window.setTimeout(() => setDescriptionMaxHeight(null), 220);
      });
    }
  }, [bookId, descriptionExpanded, isMobile, setDescriptionMaxHeight]);
  useLayoutEffect(() => {
    const scroll = scrollContentRef.current;
    if (!scroll) {
      return;
    }
    const saved = book?.id ? savedBookScrollRef.current.get(book.id) : undefined;
    scroll.scrollTop = saved ?? 0;
    // oxlint-disable-next-line react/exhaustive-effect-dependencies
  }, [book?.id]);

  useLayoutEffect(() => {
    const covers = book?.similar_books ?? [];
    void preloadCovers(
      covers.map((similar) => similar.cover_url),
      2500,
    );
  }, [book]);

  useLayoutEffect(() => {
    const description = descriptionRef.current;
    if (!description || !descriptionOverflows) {
      return undefined;
    }
    const handleDescriptionClick = (event: MouseEvent) => {
      const selection = typeof window !== 'undefined' ? window.getSelection?.() : null;
      if (selection && selection.toString().length > 0) {
        return;
      }
      const target = event.target;
      if (target instanceof Element && target.closest('a, button')) {
        return;
      }
      toggleDescription();
    };
    description.addEventListener('click', handleDescriptionClick);
    return () => description.removeEventListener('click', handleDescriptionClick);
  }, [descriptionOverflows, toggleDescription]);

  const saveCurrentScroll = useCallback(() => {
    if (book?.id) {
      savedBookScrollRef.current.set(book.id, scrollContentRef.current?.scrollTop ?? 0);
    }
  }, [book]);

  const applySnapshotScroll = useCallback((clone: HTMLElement) => {
    const positions = snapshotScrollRef.current.get(clone);
    if (!positions) {
      return;
    }
    const targets = [clone, ...clone.querySelectorAll<HTMLElement>('*')];
    for (const [index, top, left] of positions) {
      const element = targets[index];
      if (element) {
        element.scrollTop = top;
        element.scrollLeft = left;
      }
    }
  }, []);

  const createLayerSnapshot = useCallback((): HTMLElement | null => {
    const surface = surfaceRef.current;
    if (!surface) {
      return null;
    }
    const rect = surface.getBoundingClientRect();
    const cloned = surface.cloneNode(true);
    if (!(cloned instanceof HTMLElement)) {
      return null;
    }
    const clone = cloned;
    clone.removeAttribute('data-details-modal-surface');
    clone.setAttribute('aria-hidden', 'true');
    clone.setAttribute('data-details-layer-snapshot', 'true');
    if (book?.id) {
      clone.dataset.snapshotBookId = book.id;
    }
    (clone as HTMLElement & { inert?: boolean }).inert = true;
    clone.tabIndex = -1;
    const computed = window.getComputedStyle(surface);
    clone.style.position = 'fixed';
    clone.style.left = `${rect.left}px`;
    clone.style.top = `${rect.top}px`;
    clone.style.width = `${rect.width}px`;
    clone.style.height = `${rect.height}px`;
    clone.style.maxWidth = 'none';
    clone.style.maxHeight = 'none';
    clone.style.margin = '0';
    clone.style.zIndex = '9';
    clone.style.pointerEvents = 'none';
    clone.style.animation = 'none';
    clone.style.transition = 'none';
    clone.style.transform = 'translate3d(0, 0, 0)';
    clone.style.borderRadius = computed.borderRadius;
    clone.querySelectorAll('img').forEach((image) => {
      image.loading = 'eager';
      image.decoding = 'sync';
    });
    const source = [surface, ...surface.querySelectorAll<HTMLElement>('*')];
    const positions: number[][] = [];
    source.forEach((element, index) => {
      if (element.scrollTop || element.scrollLeft) {
        positions.push([index, element.scrollTop, element.scrollLeft]);
      }
    });
    snapshotScrollRef.current.set(clone, positions);
    return clone;
  }, [book]);

  const mountLayerSnapshotBehind = useCallback(
    (clone: HTMLElement) => {
      const surface = surfaceRef.current;
      const parent = surface?.parentElement;
      if (!surface || !parent) {
        clone.remove();
        return;
      }
      parent.insertBefore(clone, surface);
      clone.style.zIndex = String(9 + layerSnapshotsRef.current.length);
      layerSnapshotsRef.current.push(clone);
      applySnapshotScroll(clone);
      surface.style.zIndex = '20';
    },
    [applySnapshotScroll],
  );

  const getTopLayerSnapshot = useCallback(
    () => layerSnapshotsRef.current[layerSnapshotsRef.current.length - 1] ?? null,
    [],
  );

  const clearLayerSnapshots = useCallback(() => {
    pendingForwardSnapshotRef.current?.remove();
    pendingForwardSnapshotRef.current = null;
    for (const clone of layerSnapshotsRef.current) {
      clone.remove();
    }
    layerSnapshotsRef.current = [];
    snapshotsHiddenRef.current = false;
  }, []);

  const setSnapshotDisclosureOpen = useCallback((clone: HTMLElement, open: boolean) => {
    const reveals = clone.querySelectorAll<HTMLElement>('.details-reveal');
    for (const reveal of reveals) {
      if (open) {
        if (reveal.dataset.snapshotWasOpen === 'true') {
          reveal.classList.add('is-open');
          reveal.removeAttribute('aria-hidden');
          (reveal as HTMLElement & { inert?: boolean }).inert = false;
        }
      } else if (reveal.classList.contains('is-open')) {
        reveal.dataset.snapshotWasOpen = 'true';
        reveal.style.transition = 'none';
        reveal.classList.remove('is-open');
        reveal.setAttribute('aria-hidden', 'true');
        (reveal as HTMLElement & { inert?: boolean }).inert = true;
      }
    }
    const toggles = clone.querySelectorAll<HTMLElement>('button[aria-expanded]');
    for (const toggle of toggles) {
      if (open) {
        if (toggle.dataset.snapshotWasExpanded === 'true') {
          toggle.setAttribute('aria-expanded', 'true');
        }
      } else if (toggle.getAttribute('aria-expanded') === 'true') {
        toggle.dataset.snapshotWasExpanded = 'true';
        toggle.setAttribute('aria-expanded', 'false');
      }
    }
  }, []);

  const completeBackWithLayer = useCallback(
    (clone: HTMLElement | null) => {
      saveCurrentScroll();
      if (clone) {
        layerSnapshotsRef.current = layerSnapshotsRef.current.filter((entry) => entry !== clone);
        clone.style.zIndex = '30';
      }
      swipeBackExitedRef.current = true;
      dismissClosingRef.current = false;
      onBack?.();
      if (clone) {
        let removed = false;
        let timer: number | null = null;
        const removeClone = () => {
          if (removed) {
            return;
          }
          removed = true;
          if (timer !== null) {
            window.clearTimeout(timer);
          }
          window.removeEventListener('touchstart', removeClone, true);
          window.removeEventListener('pointerdown', removeClone, true);
          window.removeEventListener('wheel', removeClone, true);
          clone.remove();
        };
        timer = window.setTimeout(removeClone, 280);
        window.addEventListener('touchstart', removeClone, { capture: true, passive: true });
        window.addEventListener('pointerdown', removeClone, { capture: true });
        window.addEventListener('wheel', removeClone, { capture: true, passive: true });
      }
    },
    [onBack, saveCurrentScroll],
  );

  const resetDismissSwipe = useCallback((animate: boolean) => {
    const surface = surfaceRef.current;
    if (!surface) {
      return;
    }
    const canAnimate = animate && !prefersReducedMotion();
    if (canAnimate) {
      surface.style.transition = 'none';
      surface.getBoundingClientRect();
      surface.style.transition = 'transform 240ms cubic-bezier(0.32, 0.72, 0, 1)';
    } else {
      surface.style.transition = '';
    }
    surface.style.transform = '';
    surface.style.willChange = '';
    surface.style.pointerEvents = '';
    restoreModalOverlay(modalOverlayFor(surface), animate);
    if (snapshotsHiddenRef.current) {
      for (const clone of layerSnapshotsRef.current) {
        setLayerStyle(clone, { display: '' });
      }
      snapshotsHiddenRef.current = false;
    }
  }, []);

  const getDismissOffset = useCallback((deltaY: number) => {
    const fromHeader = dismissStartedInHeaderRef.current;
    const adjusted = Math.max(0, deltaY - (fromHeader ? 0 : 12));
    const resisted = adjusted * (fromHeader ? 1 : 0.55);
    return Math.min(window.innerHeight || 1, resisted);
  }, []);

  const handleClose = useCallback(() => {
    const surface =
      isMobile && typeof document !== 'undefined'
        ? document.querySelector<HTMLElement>('[data-details-modal-surface]')
        : null;
    if (closeTimeoutRef.current !== null) {
      window.clearTimeout(closeTimeoutRef.current);
      closeTimeoutRef.current = null;
    }
    if (onBack && !skipBackOnCloseRef.current) {
      const clone = isMobile ? getTopLayerSnapshot() : null;
      if (isMobile && surface && clone) {
        if (!prefersReducedMotion()) {
          dismissClosingRef.current = true;
          saveCurrentScroll();
          surface.style.pointerEvents = 'none';
          surface.style.animation = 'none';
          surface.style.willChange = 'transform';
          surface.style.transition = 'none';
          surface.getBoundingClientRect();
          surface.style.transition = 'transform 340ms cubic-bezier(0.32, 0.72, 0, 1)';
          surface.style.transform = 'translate3d(100%, 0, 0)';
          if (layerTimerRef.current !== null) {
            window.clearTimeout(layerTimerRef.current);
          }
          layerTimerRef.current = window.setTimeout(() => {
            layerTimerRef.current = null;
            completeBackWithLayer(clone);
            suppressDismissClickRef.current = false;
          }, 360);
          return;
        }
        completeBackWithLayer(clone);
        suppressDismissClickRef.current = false;
        return;
      }
      if (surface) {
        if (!prefersReducedMotion()) {
          surface.style.transition = 'none';
          surface.getBoundingClientRect();
          surface.style.transition = 'transform 200ms cubic-bezier(0.2, 0, 0, 1)';
          surface.style.transform = '';
        } else {
          surface.style.transition = '';
          surface.style.transform = '';
        }
        surface.style.willChange = '';
        restoreModalOverlay(modalOverlayFor(surface), !prefersReducedMotion());
      }
      saveCurrentScroll();
      onBack();
      dismissClosingRef.current = false;
      suppressDismissClickRef.current = false;
      return;
    }
    clearLayerSnapshots();
    if (surface && !prefersReducedMotion()) {
      surface.style.pointerEvents = 'none';
      surface.style.animation = 'none';
      surface.style.willChange = 'transform';
      surface.style.transition = 'none';
      surface.getBoundingClientRect();
      surface.style.transition = 'transform 240ms cubic-bezier(0.32, 0.72, 0, 1)';
      surface.style.transform = 'translate3d(0, 100%, 0)';
      fadeOutModalOverlay(modalOverlayFor(surface));
      closeTimeoutRef.current = window.setTimeout(() => {
        closeTimeoutRef.current = null;
        onClose();
      }, 240);
      return;
    }
    setIsClosing(true);
    setTimeout(() => {
      onClose();
      setIsClosing(false);
    }, 220);
  }, [
    clearLayerSnapshots,
    completeBackWithLayer,
    getTopLayerSnapshot,
    isMobile,
    onBack,
    onClose,
    saveCurrentScroll,
  ]);

  // Swipe-down / grabber dismisses the whole panel with the down-slide animation, even
  // from a nested Similar Book, while the back control still returns to the previous book.
  const handleDismiss = useCallback(() => {
    if (onBack) {
      skipBackOnCloseRef.current = true;
    }
    handleClose();
  }, [handleClose, onBack]);

  // Smoothly dismiss Info when a View series / Author search finishes, while skipping
  // nested Similar Book Back handling so the whole stack closes onto the loaded results.
  useDependencyEffect(() => {
    if (closeRequest === lastCloseRequestRef.current) {
      return;
    }
    lastCloseRequestRef.current = closeRequest;
    skipBackOnCloseRef.current = true;
    handleClose();
  }, [closeRequest, handleClose]);

  useMountEffect(() => {
    return () => {
      if (closeTimeoutRef.current !== null) {
        window.clearTimeout(closeTimeoutRef.current);
      }
      if (swipeBackTimerRef.current !== null) {
        window.clearTimeout(swipeBackTimerRef.current);
      }
      if (layerTimerRef.current !== null) {
        window.clearTimeout(layerTimerRef.current);
      }
      pendingForwardSnapshotRef.current?.remove();
      pendingForwardSnapshotRef.current = null;
      for (const clone of layerSnapshotsRef.current) {
        clone.remove();
      }
      layerSnapshotsRef.current = [];
    };
  });

  const layerBookId = book?.id;
  useLayoutEffect(() => {
    if (!layerBookId || !isMobile) {
      return;
    }
    const surface = surfaceRef.current;
    if (!surface) {
      return;
    }
    if (transitionDirection === 'forward' && pendingForwardSnapshotRef.current) {
      const clone = pendingForwardSnapshotRef.current;
      pendingForwardSnapshotRef.current = null;
      mountLayerSnapshotBehind(clone);
      surface.style.animation = 'none';
      surface.style.transition = 'none';
      surface.style.willChange = 'transform';
      surface.style.transform = 'translate3d(100%, 0, 0)';
      surface.style.pointerEvents = 'none';
      surface.getBoundingClientRect();
      window.requestAnimationFrame(() => {
        window.requestAnimationFrame(() => {
          if (!surface.isConnected) {
            return;
          }
          surface.style.transition = 'transform 340ms cubic-bezier(0.32, 0.72, 0, 1)';
          surface.style.transform = 'translate3d(0, 0, 0)';
          if (layerTimerRef.current !== null) {
            window.clearTimeout(layerTimerRef.current);
          }
          layerTimerRef.current = window.setTimeout(() => {
            layerTimerRef.current = null;
            setSnapshotDisclosureOpen(clone, false);
            for (const element of clone.querySelectorAll<HTMLElement>('*')) {
              if (element.scrollTop || element.scrollLeft) {
                element.scrollTop = 0;
                element.scrollLeft = 0;
              }
            }
            snapshotScrollRef.current.set(clone, []);
            const leavingBookId = clone.dataset.snapshotBookId ?? '';
            if (leavingBookId) {
              savedBookScrollRef.current.set(leavingBookId, 0);
              setSimilarExpandedBookIds((current) => {
                if (!current.has(leavingBookId)) {
                  return current;
                }
                const updated = new Set(current);
                updated.delete(leavingBookId);
                return updated;
              });
              setShowAllSimilarBookIds((current) => {
                if (!current.has(leavingBookId)) {
                  return current;
                }
                const updated = new Set(current);
                updated.delete(leavingBookId);
                return updated;
              });
            }
            surface.style.transition = '';
            surface.style.transform = '';
            surface.style.willChange = '';
            surface.style.pointerEvents = '';
          }, 360);
        });
      });
      return;
    }
    if (transitionDirection === 'back' && swipeBackExitedRef.current) {
      swipeBackExitedRef.current = false;
      dismissClosingRef.current = false;
      surface.style.transition = '';
      surface.style.transform = '';
      surface.style.animation = 'none';
      surface.style.willChange = '';
      surface.style.pointerEvents = '';
      restoreModalOverlay(modalOverlayFor(surface), false);
    }
  }, [
    isMobile,
    layerBookId,
    mountLayerSnapshotBehind,
    setSnapshotDisclosureOpen,
    transitionDirection,
  ]);

  useBodyScrollLock(Boolean(book));
  useEscapeKey(Boolean(book) && !suppressEscape, handleClose);
  useBackButtonHandler(Boolean(book), 1000, handleClose);
  const dialogFocus = useDialogFocus();
  const dialogFocusRef = dialogFocus.ref;
  const setSurfaceRef = useCallback(
    (element: HTMLDivElement | null) => {
      surfaceRef.current = element;
      return dialogFocusRef(element);
    },
    [dialogFocusRef],
  );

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
        const scroll = scrollContentRef.current;
        if (scroll && scroll.scrollTop > 0 && !dismissStartedInHeaderRef.current) {
          dismissSwipeRef.current = null;
          return;
        }
        dismissAxisRef.current = 'y';
        suppressDismissClickRef.current = true;
      } else if (
        onBack &&
        deltaX > 0 &&
        deltaX > Math.abs(deltaY) * 1.2 &&
        start.x > 28 &&
        start.x < (window.innerWidth || 0) - 28
      ) {
        // Horizontal back gesture matches Settings detail swipe-back: edge-guarded,
        // rightward only, and driven from the middle of the panel.
        dismissAxisRef.current = 'x';
        suppressDismissClickRef.current = true;
      } else {
        dismissAxisRef.current = 'none';
        dismissSwipeRef.current = null;
        return;
      }
    }
    if (dismissAxisRef.current === 'x') {
      if (!onBack) {
        return;
      }
      const surface = surfaceRef.current;
      if (!surface) {
        return;
      }
      const width = window.innerWidth || 1;
      const offset = Math.max(0, Math.min(width, deltaX));
      surface.style.animation = 'none';
      surface.style.transition = 'none';
      surface.style.willChange = 'transform';
      surface.style.transform = `translate3d(${offset}px, 0, 0)`;
      return;
    }
    if (dismissAxisRef.current !== 'y') {
      return;
    }
    const surface = surfaceRef.current;
    if (!surface) {
      return;
    }
    if (!snapshotsHiddenRef.current && layerSnapshotsRef.current.length > 0) {
      snapshotsHiddenRef.current = true;
      for (const clone of layerSnapshotsRef.current) {
        setLayerStyle(clone, { display: 'none' });
      }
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
    if (!start) {
      return;
    }
    if (axis === 'x') {
      if (!onBack) {
        return;
      }
      const touch = event.changedTouches[0];
      if (!touch) {
        resetDismissSwipe(true);
        return;
      }
      const deltaX = touch.clientX - start.x;
      const deltaY = touch.clientY - start.y;
      const elapsed = Math.max(performance.now() - start.time, 1);
      const horizontal = deltaX > 0 && deltaX >= Math.abs(deltaY) * 1.2;
      const flick = deltaX >= 20 && deltaX / elapsed > 0.5;
      const passed =
        horizontal &&
        elapsed <= 800 &&
        (deltaX >= Math.min(90, (window.innerWidth || 1) * 0.25) || flick);
      if (!passed) {
        resetDismissSwipe(true);
        return;
      }
      dismissClosingRef.current = true;
      suppressDismissClickRef.current = true;
      const clone = getTopLayerSnapshot();
      if (prefersReducedMotion()) {
        resetDismissSwipe(false);
        completeBackWithLayer(clone);
        return;
      }
      const surface = surfaceRef.current;
      if (!surface) {
        dismissClosingRef.current = false;
        completeBackWithLayer(clone);
        return;
      }
      saveCurrentScroll();
      surface.style.pointerEvents = 'none';
      surface.style.animation = 'none';
      surface.style.transition = 'none';
      surface.style.willChange = 'transform';
      surface.getBoundingClientRect();
      surface.style.transition = 'transform 340ms cubic-bezier(0.32, 0.72, 0, 1)';
      surface.style.transform = 'translate3d(100%, 0, 0)';
      if (swipeBackTimerRef.current !== null) {
        window.clearTimeout(swipeBackTimerRef.current);
      }
      swipeBackTimerRef.current = window.setTimeout(() => {
        swipeBackTimerRef.current = null;
        completeBackWithLayer(clone);
      }, 360);
      return;
    }
    if (axis !== 'y') {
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
      handleDismiss();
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

  useLayoutEffect(() => {
    const surface = surfaceRef.current;
    if (!surface || !isMobile || !book) {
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
        const scroll = scrollContentRef.current;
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
  }, [isMobile, book]);

  const hasBookTargets = Boolean(book && isMetadataBook(book) && bookSupportsTargets(book));

  if (!book && !isClosing) return null;
  if (!book) return null;
  const trimmedAuthor = book.author.trim();
  const canSearchAuthor = Boolean(
    onSearchAuthor && trimmedAuthor && trimmedAuthor.toLowerCase() !== 'unknown author',
  );
  const authorSegments = buildAuthorSegments(book.author, book.authors);
  const authorCount = authorSegments.filter(
    (segment) => !segment.isSeparator && segment.text.trim(),
  ).length;
  const canClampAuthors = canSearchAuthor && authorCount > 1;

  const titleId = `book-details-title-${book.id}`;

  const handleDownload = async () => {
    setIsQueuing(true);
    try {
      await onDownload(book);
      // Don't close here - wait for button state to change
    } catch (error) {
      setIsQueuing(false);
      if (isUserCancelledError(error)) {
        return;
      }
      // Close on error
      setTimeout(handleClose, 300);
    }
  };

  // Determine if this is a metadata book (Universal mode) vs a release (Direct Download)
  const isMetadata = isMetadataBook(book);
  const showBookSourceLink = Boolean(book.source_url) && (isMetadata || showReleaseSourceLinks);
  const metadataActionText =
    isMetadata && buttonState.state === 'download' && buttonState.text === 'Get'
      ? 'Find Downloads'
      : buttonState.text;
  const downloadButtonClassName = (() => {
    if (buttonState.state === 'blocked') {
      return 'bg-gray-500';
    }
    return isMetadata
      ? 'release-primary-control bg-emerald-600'
      : 'release-sky-primary-control bg-sky-700';
  })();
  const bookProvider = book.provider;
  const bookProviderId = book.provider_id;

  // Build metadata cards based on mode
  const downloadCount = book.info?.Downloads?.[0];
  const metadata = isMetadata
    ? [{ label: 'Year', value: book.year || '-' }]
    : [
        { label: 'Year', value: book.year || '-' },
        { label: 'Language', value: book.language || '-' },
        { label: 'Format', value: book.format || '-' },
        { label: 'Size', value: book.size || '-' },
        ...(downloadCount
          ? [{ label: 'Downloads', value: Number(downloadCount).toLocaleString() }]
          : []),
      ];
  const ratingField = isMetadata && book.display_fields?.find((f) => f.icon === 'star');
  const readersField = isMetadata && book.display_fields?.find((f) => f.icon === 'users');
  const otherDisplayFields =
    isMetadata && book.display_fields?.filter((f) => f.icon !== 'star' && f.icon !== 'users');
  let seriesValue: string | undefined;
  if (isMetadata && book.series_name) {
    if (book.series_position != null) {
      const countText = book.series_count ? ` of ${book.series_count}` : '';
      seriesValue = `#${book.series_position}${countText} in ${book.series_name}`;
    } else {
      seriesValue = book.series_name;
    }
  }
  type MetadataCard = { label: string; value: string; icon?: 'rating' | 'readers' | 'series' };
  let metadataCards: MetadataCard[];
  if (isMetadata) {
    const yearCard: MetadataCard = { label: 'Year', value: book.year || '-' };
    const ratingCard: MetadataCard | null = ratingField
      ? { label: ratingField.label, value: ratingField.value, icon: 'rating' }
      : null;
    const readersCard: MetadataCard | null = readersField
      ? { label: readersField.label, value: readersField.value, icon: 'readers' }
      : null;
    const seriesCard: MetadataCard | null = seriesValue
      ? { label: 'Series', value: seriesValue, icon: 'series' }
      : null;
    const rest: MetadataCard[] = [
      ...(book.genres && book.genres.length > 0
        ? [{ label: 'Genres', value: book.genres.slice(0, 3).join(', ') }]
        : []),
      ...(otherDisplayFields
        ? otherDisplayFields.map((field) => ({ label: field.label, value: field.value }))
        : []),
    ];
    const head: MetadataCard[] = [];
    if (readersCard && seriesCard) {
      if (ratingCard) {
        head.push(yearCard, ratingCard, readersCard, seriesCard);
      } else {
        head.push(readersCard, seriesCard, yearCard);
      }
    } else {
      head.push(yearCard);
      if (ratingCard) head.push(ratingCard);
      if (readersCard) head.push(readersCard);
      if (seriesCard) head.push(seriesCard);
    }
    metadataCards = [...head, ...rest];
  } else {
    metadataCards = metadata;
  }

  const providerDisplay =
    book.provider_display_name ||
    (book.provider ? book.provider.charAt(0).toUpperCase() + book.provider.slice(1) : '');
  const heroPosterWidth = isMobile ? '5.5rem' : '9rem';
  const heroPosterHeight = isMobile ? '8.25rem' : '13.5rem';
  const infoLabelClass =
    'text-[10px] tracking-wide text-gray-500 uppercase sm:text-[11px] dark:text-gray-400';
  const infoValueClass = 'break-words text-gray-900 dark:text-gray-100';

  const visibleMetadataCards = metadataCards.filter((item) => hasValue(item.value));
  const directReleaseCards: MetadataCard[] = [
    { label: 'Year', value: book.year || '' },
    { label: 'Language', value: book.language || '' },
    { label: 'Format', value: book.format || '' },
    { label: 'Size', value: book.size || '' },
    ...(downloadCount
      ? [{ label: 'Downloads', value: Number(downloadCount).toLocaleString() }]
      : []),
  ].filter((item) => hasValue(item.value));
  const detailInfoCards = isMetadata
    ? visibleMetadataCards.filter((item) => item.label !== 'Series' && item.label !== 'Genres')
    : directReleaseCards;
  const genreLabels =
    isMetadata && book.genres
      ? Array.from(
          new Map(
            book.genres
              .map((genre) => genre.trim())
              .filter(Boolean)
              .map((genre) => [genre.toLowerCase(), genre]),
          ).values(),
        )
      : [];
  const moodLabels = book.moods ?? [];
  const ratingCounts = isMetadata && book.rating_counts?.length === 5 ? book.rating_counts : [];
  const ratingTotal = ratingCounts.reduce((sum, count) => sum + count, 0);
  const ratingMax = Math.max(...ratingCounts, 1);
  const ratingBars = ratingCounts.map((count, index) => ({
    stars: index + 1,
    count,
  }));
  const ratingAverage = ratingField ? ratingField.value.split(' ')[0] : undefined;
  const ratingSummary = `${ratingTotal.toLocaleString()} ratings${ratingAverage ? ` · Average ${ratingAverage} ★` : ''}`;
  const moreInfoRows: Array<{ label: string; value: string }> = [];
  if (isMetadata) {
    if (book.publisher) {
      moreInfoRows.push({ label: 'Publisher', value: book.publisher });
    }
    if (book.language) {
      moreInfoRows.push({ label: 'Language', value: book.language });
    }
    if (book.publication_date) {
      moreInfoRows.push({
        label: 'Published',
        value: formatPublicationDate(book.publication_date),
      });
    }
    if (book.literary_type) {
      moreInfoRows.push({ label: 'Type', value: book.literary_type });
    }
    if (book.edition_count) {
      moreInfoRows.push({ label: 'Editions', value: book.edition_count.toLocaleString() });
    }
    if (book.isbn_10) {
      moreInfoRows.push({ label: 'ISBN-10', value: book.isbn_10 });
    }
    if (book.isbn_13) {
      moreInfoRows.push({ label: 'ISBN-13', value: book.isbn_13 });
    }
  } else if (book.info) {
    if (hasValue(book.publisher)) {
      moreInfoRows.push({ label: 'Publisher', value: book.publisher });
    }
    const skipInfoKeys = new Set(['language', 'year', 'downloads']);
    const seenLabels = new Set(moreInfoRows.map((row) => row.label.toLowerCase()));
    for (const [label, rawValue] of Object.entries(book.info)) {
      if (skipInfoKeys.has(label.toLowerCase()) || seenLabels.has(label.toLowerCase())) {
        continue;
      }
      const value = Array.isArray(rawValue) ? rawValue.join(', ') : rawValue;
      if (hasValue(value)) {
        moreInfoRows.push({ label, value });
        seenLabels.add(label.toLowerCase());
      }
    }
  }
  const showMoreInfo = !isMobile && moreInfoRows.length > 0;
  const detailAvailabilityCards = isMetadata
    ? {
        hasLibrary: ownedFormats(book.library).length > 0,
        hasRequests: requestedFormats(book, pendingRequests).length > 0,
      }
    : { hasLibrary: false, hasRequests: requestedFormats(book, pendingRequests).length > 0 };
  const showAvailabilitySection =
    detailAvailabilityCards.hasLibrary || detailAvailabilityCards.hasRequests;
  let availabilitySummary = 'Request awaiting a decision';
  if (detailAvailabilityCards.hasLibrary && detailAvailabilityCards.hasRequests) {
    availabilitySummary = 'In your library · request pending';
  } else if (detailAvailabilityCards.hasLibrary) {
    availabilitySummary = 'Already in your library';
  }

  const similarBooks = isMetadata ? (book.similar_books ?? []) : [];
  const similarExpanded = similarExpandedBookIds.has(book.id);
  const showAllSimilar = showAllSimilarBookIds.has(book.id);
  const handleSimilarBookClick = async (providerId: string) => {
    if (!onOpenSimilarBook || similarLoadingId) {
      return;
    }
    saveCurrentScroll();
    pendingForwardSnapshotRef.current?.remove();
    pendingForwardSnapshotRef.current = isMobile ? createLayerSnapshot() : null;
    setSimilarLoadingId(providerId);
    try {
      await onOpenSimilarBook(providerId);
      window.setTimeout(() => {
        if (pendingForwardSnapshotRef.current) {
          pendingForwardSnapshotRef.current.remove();
          pendingForwardSnapshotRef.current = null;
        }
      }, 600);
    } finally {
      setSimilarLoadingId(null);
    }
  };

  const renderSimilarCard = (similar: SimilarBook) => {
    const isLoadingSimilar = similarLoadingId === similar.provider_id;
    const similarAuthor = similar.authors?.join(', ') || 'Unknown author';
    return (
      <button
        key={`${book.id}:${similar.provider_id}`}
        type="button"
        onClick={() => {
          void handleSimilarBookClick(similar.provider_id);
        }}
        disabled={Boolean(similarLoadingId)}
        aria-label={`Open details for ${similar.title}`}
        aria-busy={isLoadingSimilar}
        className="release-secondary-control group flex w-28 shrink-0 flex-col gap-1 rounded-lg border-0 p-1.5 text-left transition-none focus:outline-hidden focus-visible:ring-2 focus-visible:ring-emerald-500/50 disabled:cursor-wait sm:w-auto"
      >
        <SimilarBookCover src={similar.cover_url} isLoading={isLoadingSimilar} />
        <span className="line-clamp-2 text-xs leading-snug font-medium break-words text-gray-900 dark:text-gray-100">
          {similar.title}
        </span>
        <span className="line-clamp-1 text-[11px] leading-snug text-gray-500 dark:text-gray-400">
          {similarAuthor}
        </span>
      </button>
    );
  };

  let descriptionClampClass = '';
  if (!descriptionExpanded) {
    descriptionClampClass = isMobile ? 'line-clamp-4' : 'line-clamp-5';
  }

  let contentTransitionClass = '';
  if (!isMobile && transitionDirection === 'forward') {
    contentTransitionClass = 'details-enter-right';
  } else if (!isMobile && transitionDirection === 'back') {
    contentTransitionClass = 'details-enter-left';
  }

  let modalAnimationClassName = isMobile ? 'mobile-modal-enter' : 'settings-modal-enter';
  if (isClosing) {
    modalAnimationClassName = 'settings-modal-exit';
  }

  const modal = (
    <div
      className={`modal-overlay active sm:px-6 sm:py-6 ${isClosing ? 'modal-overlay-exit' : 'modal-overlay-enter'}`}
      style={{ zIndex: 1010 }}
    >
      {isQueuing && buttonState.state !== 'download' && (
        <DetailsModalAutoClose clearQueuing={() => setIsQueuing(false)} closeModal={handleClose} />
      )}
      <button
        type="button"
        className="absolute inset-0 border-0 bg-transparent p-0"
        onClick={handleClose}
        tabIndex={-1}
        aria-label="Close book info"
      />
      <div
        ref={setSurfaceRef}
        tabIndex={dialogFocus.tabIndex}
        data-details-modal-surface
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
        <div className="flex h-full flex-col overflow-hidden rounded-none border-0 border-(--border-muted) bg-(--panel-bg) text-(--text) shadow-none sm:h-auto sm:max-h-[90vh] sm:rounded-2xl sm:border sm:shadow-2xl">
          <header className="relative flex shrink-0 items-center justify-between gap-3 border-b border-(--border-muted) bg-(--panel-bg) px-4 py-2.5 sm:px-5 sm:py-3">
            <SwipeDownGrabber label="Dismiss book info" onDismiss={handleDismiss} />
            <div className="flex min-w-0 items-center gap-2">
              <p className="text-[10px] font-semibold tracking-wider text-gray-500 uppercase sm:text-xs dark:text-gray-400">
                Book Info
              </p>
            </div>
            {onBack ? (
              <button
                type="button"
                onClick={handleClose}
                className="release-icon-control -my-1 inline-flex h-11 w-11 shrink-0 items-center justify-center rounded-full text-gray-500 transition-none focus:outline-hidden focus-visible:ring-2 focus-visible:ring-sky-500/50 sm:h-10 sm:w-10 dark:text-gray-400"
                aria-label="Back to previous book"
              >
                <svg
                  className="h-5 w-5"
                  fill="none"
                  stroke="currentColor"
                  viewBox="0 0 24 24"
                  strokeWidth={1.5}
                >
                  <path strokeLinecap="round" strokeLinejoin="round" d="m9 5 7 7-7 7" />
                </svg>
              </button>
            ) : (
              <button
                type="button"
                onClick={handleClose}
                className="release-icon-control -my-1 inline-flex h-11 w-11 items-center justify-center rounded-full text-gray-500 transition-none focus:outline-hidden focus-visible:ring-2 focus-visible:ring-sky-500/50 sm:h-10 sm:w-10 dark:text-gray-400"
                aria-label="Close book info"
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
            )}
          </header>

          <div
            ref={scrollContentRef}
            className="min-h-0 flex-1 overflow-x-hidden overflow-y-auto overscroll-contain px-4 py-3 sm:flex-initial sm:px-5 sm:py-5"
          >
            <div
              key={`${book.id}-${transitionDirection ?? 'root'}`}
              className={`flex flex-col gap-3 sm:gap-5 ${contentTransitionClass}`}
            >
              <section className="flex items-stretch gap-4 border-b border-(--border-muted) pb-3 sm:gap-6 sm:pb-5">
                <div className="flex shrink-0 items-start justify-center">
                  <DetailsCover
                    key={`${book.id}:${coverPreview ?? 'none'}`}
                    preview={coverPreview}
                    onError={onCoverError}
                    width={heroPosterWidth}
                    height={heroPosterHeight}
                  />
                </div>

                <div
                  ref={textColumnRef}
                  className="flex min-w-0 flex-1 flex-col justify-center gap-2.5"
                  style={{ minHeight: heroPosterHeight }}
                >
                  <div className="relative min-w-0">
                    <div
                      ref={headingMeasureRef}
                      aria-hidden="true"
                      className="pointer-events-none invisible absolute inset-x-0 top-0 min-w-0"
                    >
                      <div className="flex min-w-0 items-start gap-1.5">
                        <h3 className="min-w-0 text-xl leading-tight font-semibold break-words sm:text-2xl">
                          {book.title || 'Untitled'}
                        </h3>
                      </div>
                      {book.subtitle && (
                        <div className="mt-0.5 min-w-0">
                          <p className="min-w-0 text-xs leading-snug text-gray-500 sm:text-sm dark:text-gray-400">
                            {book.subtitle}
                          </p>
                        </div>
                      )}
                    </div>
                    <div
                      ref={headingAreaRef}
                      className={`min-w-0 ${headerCanToggle ? 'press-bounce cursor-pointer' : ''}`}
                    >
                      <div className="flex min-w-0 items-start gap-1.5">
                        <h3
                          id={titleId}
                          ref={titleRef}
                          title={book.title || undefined}
                          className={`min-w-0 text-xl leading-tight font-semibold break-words sm:text-2xl ${
                            headerExpanded || !headerNeedsClamp ? '' : 'line-clamp-1'
                          }`}
                        >
                          {book.title || 'Untitled'}
                        </h3>
                        {headerCanToggle && (
                          <button
                            type="button"
                            onClick={toggleHeading}
                            aria-expanded={headerExpanded}
                            aria-label={headerExpanded ? 'Collapse title' : 'Expand title'}
                            className={`${chipToggleClassName} press-bounce ml-auto shrink-0 self-start focus:outline-hidden focus-visible:ring-2 focus-visible:ring-emerald-500/50`}
                          >
                            {headerExpanded ? 'Less' : 'More'}
                          </button>
                        )}
                      </div>
                      {book.subtitle && (
                        <div className="relative mt-0.5 min-w-0">
                          <p
                            ref={subtitleRef}
                            title={book.subtitle}
                            className={`min-w-0 text-xs leading-snug text-gray-500 sm:text-sm dark:text-gray-400 ${
                              headerExpanded || !headerNeedsClamp ? '' : 'line-clamp-1'
                            }`}
                          >
                            {book.subtitle}
                          </p>
                        </div>
                      )}
                    </div>
                    <p className="mt-1 text-sm text-gray-600 sm:text-base dark:text-gray-300">
                      {canSearchAuthor ? (
                        <span className="relative block">
                          <span
                            ref={authorMeasureRef}
                            aria-hidden="true"
                            className="pointer-events-none invisible absolute inset-x-0 top-0 overflow-hidden text-sm whitespace-nowrap sm:text-base"
                          >
                            {authorSegments.map((segment) => (
                              <span key={`measure-${segment.key}`}>{segment.text}</span>
                            ))}
                          </span>
                          <span
                            className={`break-words ${canClampAuthors && authorNeedsClamp && !authorsExpanded ? 'line-clamp-1 pr-14' : 'block'}`}
                          >
                            {authorSegments.map((segment) => {
                              if (segment.isSeparator) {
                                return <span key={segment.key}>{segment.text}</span>;
                              }
                              const authorName = segment.text.trim();
                              if (!authorName) {
                                return null;
                              }
                              return (
                                <button
                                  key={segment.key}
                                  type="button"
                                  onClick={() => {
                                    onSearchAuthor?.(authorName);
                                  }}
                                  aria-label={`Search books by author ${authorName}`}
                                  className="release-link-control press-link relative inline max-w-full text-left text-emerald-600 underline decoration-emerald-600/40 underline-offset-2 transition-none after:absolute after:inset-x-0 after:-inset-y-2 after:content-[''] focus:outline-hidden focus-visible:ring-2 focus-visible:ring-emerald-500/50 dark:text-emerald-400 dark:decoration-emerald-400/40"
                                >
                                  {segment.text}
                                </button>
                              );
                            })}
                            {canClampAuthors && authorNeedsClamp && authorsExpanded && (
                              <button
                                type="button"
                                onClick={() => setAuthorsExpandedBookId(null)}
                                aria-expanded={true}
                                aria-label="Collapse authors"
                                className={`${chipToggleClassName} press-bounce ml-1 inline-flex align-middle focus:outline-hidden focus-visible:ring-2 focus-visible:ring-emerald-500/50`}
                              >
                                Less
                              </button>
                            )}
                          </span>
                          {canClampAuthors && authorNeedsClamp && !authorsExpanded && (
                            <button
                              type="button"
                              onClick={() => setAuthorsExpandedBookId(book.id)}
                              aria-expanded={false}
                              aria-label="Expand authors"
                              className={`${chipToggleClassName} press-bounce absolute right-0 bottom-0 z-10 focus:outline-hidden focus-visible:ring-2 focus-visible:ring-emerald-500/50`}
                            >
                              More
                            </button>
                          )}
                        </span>
                      ) : (
                        book.author || 'Unknown author'
                      )}
                    </p>
                    {isMetadata && book.series_name && (
                      <div className="mt-1 flex min-w-0 items-center gap-x-2 gap-y-0.5 text-xs text-gray-500 sm:flex-wrap sm:text-sm dark:text-gray-400">
                        <span className="min-w-0 max-sm:truncate">
                          {book.series_position != null ? (
                            <>
                              #
                              {Number.isInteger(book.series_position)
                                ? book.series_position
                                : book.series_position}
                              {book.series_count ? ` of ${book.series_count}` : ''} in{' '}
                              {book.series_name}
                            </>
                          ) : (
                            <>Part of {book.series_name}</>
                          )}
                        </span>
                        {onSearchSeries && (
                          <button
                            type="button"
                            onClick={() => {
                              const seriesName = book.series_name;
                              if (!seriesName) {
                                return;
                              }
                              onSearchSeries(seriesName, book.series_id);
                            }}
                            className="release-link-control press-link relative inline-flex shrink-0 items-center gap-0.5 font-medium text-emerald-600 underline decoration-emerald-600/40 underline-offset-2 transition-none after:absolute after:-inset-x-1 after:-inset-y-2 after:content-[''] focus:outline-hidden focus-visible:ring-2 focus-visible:ring-emerald-500/50 dark:text-emerald-400 dark:decoration-emerald-400/40"
                          >
                            View series →
                          </button>
                        )}
                      </div>
                    )}

                    {detailInfoCards.length > 0 && (
                      <div className="mt-2.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-gray-600 sm:gap-x-4 sm:text-sm dark:text-gray-400">
                        {detailInfoCards.map((item) => (
                          <span
                            key={item.label}
                            className="inline-flex items-center gap-1"
                            title={item.label}
                          >
                            {item.icon === 'rating' && (
                              <svg
                                className="h-3.5 w-3.5 text-amber-500"
                                fill="currentColor"
                                viewBox="0 0 20 20"
                              >
                                <path d="M9.049 2.927c.3-.921 1.603-.921 1.902 0l1.07 3.292a1 1 0 00.95.69h3.462c.969 0 1.371 1.24.588 1.81l-2.8 2.034a1 1 0 00-.364 1.118l1.07 3.292c.3.921-.755 1.688-1.54 1.118l-2.8-2.034a1 1 0 00-1.175 0l-2.8 2.034c-.784.57-1.838-.197-1.539-1.118l1.07-3.292a1 1 0 00-.364-1.118L2.98 8.72c-.783-.57-.38-1.81.588-1.81h3.461a1 1 0 00.951-.69l1.07-3.292z" />
                              </svg>
                            )}
                            {item.icon === 'readers' && (
                              <svg
                                className="h-3.5 w-3.5 text-gray-400"
                                fill="none"
                                stroke="currentColor"
                                viewBox="0 0 24 24"
                                strokeWidth={1.5}
                              >
                                <path
                                  strokeLinecap="round"
                                  strokeLinejoin="round"
                                  d="M15 19.128a9.38 9.38 0 0 0 2.625.372 9.337 9.337 0 0 0 4.121-.952 4.125 4.125 0 0 0-7.533-2.493M15 19.128v-.003c0-1.113-.285-2.16-.786-3.07M15 19.128v.106A12.318 12.318 0 0 1 8.624 21c-2.331 0-4.512-.645-6.374-1.766l-.001-.109a6.375 6.375 0 0 1 11.964-3.07M12 6.375a3.375 3.375 0 1 1-6.75 0 3.375 3.375 0 0 1 6.75 0Zm8.25 2.25a2.625 2.625 0 1 1-5.25 0 2.625 2.625 0 0 1 5.25 0Z"
                                />
                              </svg>
                            )}
                            <span className="font-medium text-gray-900 dark:text-gray-100">
                              {item.value}
                            </span>
                            {item.icon === 'readers' && (
                              <span className="text-gray-500 dark:text-gray-400">readers</span>
                            )}
                            {!item.icon && item.label !== 'Year' && (
                              <span className="text-gray-500 dark:text-gray-400">
                                {item.label.toLowerCase()}
                              </span>
                            )}
                          </span>
                        ))}
                      </div>
                    )}
                  </div>
                  {!isMobile && genreLabels.length > 0 && (
                    <ExpandableChipRow
                      label="Genres"
                      values={genreLabels}
                      expanded={genresExpanded}
                      onToggle={() =>
                        setGenresExpandedBookId((current) => (current === bookId ? null : bookId))
                      }
                    />
                  )}
                  {!isMobile && moodLabels.length > 0 && (
                    <ExpandableChipRow
                      label="Moods"
                      values={moodLabels}
                      expanded={moodsExpanded}
                      onToggle={() =>
                        setMoodsExpandedBookId((current) => (current === bookId ? null : bookId))
                      }
                    />
                  )}
                </div>
              </section>

              {isMobile && genreLabels.length > 0 && (
                <ExpandableChipRow
                  label="Genres"
                  values={genreLabels}
                  expanded={genresExpanded}
                  compactToggle
                  onToggle={() =>
                    setGenresExpandedBookId((current) => (current === bookId ? null : bookId))
                  }
                />
              )}

              <div
                className={`grid gap-3 sm:gap-5 lg:gap-6 ${ratingTotal > 0 || showMoreInfo || showAvailabilitySection || showBookSourceLink ? 'lg:grid-cols-[minmax(0,1.65fr)_minmax(15rem,1fr)]' : 'lg:grid-cols-1'}`}
              >
                <div className="flex min-w-0 flex-col gap-3 sm:gap-5">
                  {book.description && (
                    <section className="min-w-0 space-y-1 rounded-xl border border-(--border-muted) bg-(--bg-soft) px-3 py-2.5 sm:space-y-2 sm:px-4 sm:py-3.5">
                      <h4 className={detailSectionHeadingClass}>About this book</h4>
                      <div className="relative text-[13px] leading-relaxed text-gray-900 sm:text-sm dark:text-gray-100">
                        <div
                          className="overflow-hidden transition-[max-height] duration-[220ms] ease-[cubic-bezier(0.2,0,0,1)]"
                          style={
                            descriptionMaxHeight !== null
                              ? { maxHeight: descriptionMaxHeight }
                              : undefined
                          }
                        >
                          <p
                            ref={descriptionRef}
                            className={`${infoValueClass} text-[13px] leading-relaxed whitespace-pre-line sm:text-sm sm:leading-normal ${descriptionClampClass} ${descriptionOverflows ? 'cursor-pointer' : ''}`}
                          >
                            {book.description}
                          </p>
                        </div>
                        {descriptionOverflows && (
                          <button
                            type="button"
                            onClick={toggleDescription}
                            aria-expanded={descriptionExpanded}
                            className="release-link-control mt-1 inline-flex items-center gap-0.5 text-xs font-medium text-emerald-600 focus:outline-hidden focus-visible:ring-2 focus-visible:ring-emerald-500/50 dark:text-emerald-400"
                          >
                            {descriptionExpanded ? 'Show less' : 'Show more'}
                            <svg
                              className={`h-3 w-3 transition-transform duration-200 ${descriptionExpanded ? 'rotate-180' : ''}`}
                              fill="none"
                              stroke="currentColor"
                              viewBox="0 0 24 24"
                              aria-hidden="true"
                            >
                              <path
                                strokeLinecap="round"
                                strokeLinejoin="round"
                                strokeWidth={2}
                                d="m6 9 6 6 6-6"
                              />
                            </svg>
                          </button>
                        )}
                      </div>
                    </section>
                  )}

                  {similarBooks.length > 0 && (
                    <section
                      ref={similarSectionRef}
                      className="min-w-0 rounded-xl border border-(--border-muted) bg-(--bg-soft) px-3 py-1.5 sm:space-y-2 sm:px-4 sm:py-3.5"
                    >
                      {isMobile ? (
                        <>
                          <button
                            type="button"
                            onClick={() => {
                              const next = !similarExpanded;
                              setSimilarExpandedBookIds((current) => {
                                const updated = new Set(current);
                                if (updated.has(book.id)) {
                                  updated.delete(book.id);
                                } else {
                                  updated.add(book.id);
                                }
                                return updated;
                              });
                              if (!next) {
                                return;
                              }
                              window.requestAnimationFrame(() => {
                                const scroll = scrollContentRef.current;
                                if (!scroll) {
                                  return;
                                }
                                if (prefersReducedMotion()) {
                                  scroll.scrollTop = scroll.scrollHeight - scroll.clientHeight;
                                  return;
                                }
                                const startedAt = performance.now();
                                const duration = 280;
                                const trackBottom = (now: number) => {
                                  const currentScroll = scrollContentRef.current;
                                  if (currentScroll) {
                                    currentScroll.scrollTop =
                                      currentScroll.scrollHeight - currentScroll.clientHeight;
                                  }
                                  if (now - startedAt < duration) {
                                    window.requestAnimationFrame(trackBottom);
                                  }
                                };
                                window.requestAnimationFrame(trackBottom);
                              });
                            }}
                            aria-expanded={similarExpanded}
                            className="relative flex min-h-8 w-full items-center gap-2 py-0 text-left after:absolute after:-inset-y-1.5 after:content-[''] focus:outline-hidden focus-visible:ring-2 focus-visible:ring-emerald-500/50"
                          >
                            <span className={detailSectionHeadingClass}>Similar books</span>
                            <span className="rounded-full border border-(--border-muted) px-1.5 text-[10px] font-medium text-gray-500 dark:text-gray-400">
                              {similarBooks.length}
                            </span>
                            <svg
                              className={`ml-auto h-4 w-4 shrink-0 text-gray-500 transition-transform duration-150 ${similarExpanded ? 'rotate-180' : ''}`}
                              fill="none"
                              stroke="currentColor"
                              viewBox="0 0 24 24"
                            >
                              <path
                                strokeLinecap="round"
                                strokeLinejoin="round"
                                strokeWidth={1.5}
                                d="m6 9 6 6 6-6"
                              />
                            </svg>
                          </button>
                          <div
                            className={`details-reveal ${similarExpanded ? 'is-open' : ''}`}
                            aria-hidden={!similarExpanded}
                            inert={!similarExpanded}
                          >
                            <div className="details-reveal-inner">
                              <div
                                data-no-swipe
                                className="-mx-3 flex [scrollbar-width:none] gap-2 overflow-x-auto px-3 pt-1 pb-2 [&::-webkit-scrollbar]:hidden"
                              >
                                {similarBooks.map(renderSimilarCard)}
                              </div>
                            </div>
                          </div>
                        </>
                      ) : (
                        <>
                          <h4 className={detailSectionHeadingClass}>Similar books</h4>
                          <div className="grid grid-cols-4 gap-3">
                            {similarBooks.slice(0, 4).map(renderSimilarCard)}
                          </div>
                          {similarBooks.length > 4 && (
                            <>
                              <div
                                className={`details-reveal ${showAllSimilar ? 'is-open' : ''}`}
                                aria-hidden={!showAllSimilar}
                                inert={!showAllSimilar}
                              >
                                <div className="details-reveal-inner">
                                  <div
                                    ref={extraSimilarRef}
                                    className="grid grid-cols-4 gap-3 pt-3"
                                  >
                                    {similarBooks.slice(4).map(renderSimilarCard)}
                                  </div>
                                </div>
                              </div>
                              <div className="-mx-3 -mb-2.5 border-t border-(--border-muted) sm:-mx-4 sm:-mb-3.5">
                                <button
                                  type="button"
                                  onClick={() => {
                                    const next = !showAllSimilar;
                                    setShowAllSimilarBookIds((current) => {
                                      const updated = new Set(current);
                                      if (updated.has(book.id)) {
                                        updated.delete(book.id);
                                      } else {
                                        updated.add(book.id);
                                      }
                                      return updated;
                                    });
                                    window.requestAnimationFrame(() => {
                                      const scroll = scrollContentRef.current;
                                      if (!scroll) {
                                        return;
                                      }
                                      if (!next) {
                                        similarSectionRef.current?.scrollIntoView({
                                          behavior: prefersReducedMotion() ? 'auto' : 'smooth',
                                          block: 'nearest',
                                        });
                                        return;
                                      }
                                      if (prefersReducedMotion()) {
                                        scroll.scrollTop =
                                          scroll.scrollHeight - scroll.clientHeight;
                                        return;
                                      }
                                      const startedAt = performance.now();
                                      const duration = 340;
                                      const trackBottom = (now: number) => {
                                        const currentScroll = scrollContentRef.current;
                                        if (currentScroll) {
                                          currentScroll.scrollTop =
                                            currentScroll.scrollHeight - currentScroll.clientHeight;
                                        }
                                        if (now - startedAt < duration) {
                                          window.requestAnimationFrame(trackBottom);
                                        }
                                      };
                                      window.requestAnimationFrame(trackBottom);
                                    });
                                  }}
                                  aria-expanded={showAllSimilar}
                                  className="release-link-control hover-surface flex min-h-11 w-full items-center justify-center rounded-b-xl px-2 text-xs font-medium text-emerald-600 focus:outline-hidden focus-visible:ring-2 focus-visible:ring-emerald-500/50 sm:min-h-9 dark:text-emerald-400"
                                >
                                  {showAllSimilar
                                    ? 'Show less'
                                    : `Show more (${similarBooks.length - 4})`}
                                </button>
                              </div>
                            </>
                          )}
                        </>
                      )}
                    </section>
                  )}
                </div>

                <aside className="flex min-w-0 flex-col gap-3 sm:gap-5 lg:border-l lg:border-(--border-muted) lg:pl-6">
                  {ratingTotal > 0 && (
                    <section className="min-w-0 rounded-xl border border-(--border-muted) bg-(--bg-soft) px-3 py-2.5 sm:px-4 sm:py-3.5">
                      <div className="flex flex-wrap items-center justify-between gap-x-2 gap-y-0.5">
                        <h4 className={detailSectionHeadingClass}>Ratings</h4>
                        <span className="text-[10px] text-gray-500 dark:text-gray-400">
                          {ratingSummary}
                        </span>
                      </div>
                      <div
                        className="mt-2 flex h-14 items-end gap-1"
                        role="img"
                        aria-label={`Rating distribution: ${ratingBars.map((bar) => `${bar.stars} stars ${bar.count}`).join(', ')}`}
                      >
                        {ratingBars.map((bar) => (
                          <div
                            key={bar.stars}
                            className="flex h-full flex-1 flex-col items-center justify-end gap-1"
                            title={`${bar.stars} star${bar.stars === 1 ? '' : 's'}: ${bar.count.toLocaleString()} rating${bar.count === 1 ? '' : 's'}`}
                          >
                            <div className="flex w-full flex-1 items-end">
                              <div
                                className="w-full rounded-t-md bg-emerald-500/70"
                                style={{
                                  height: `${bar.count > 0 ? Math.max(4, Math.round((bar.count / ratingMax) * 100)) : 0}%`,
                                }}
                              />
                            </div>
                            <span className="text-[9px] leading-none text-gray-500 dark:text-gray-400">
                              {bar.stars}★
                            </span>
                            <span className="text-[9px] leading-none text-gray-500 tabular-nums dark:text-gray-400">
                              {bar.count.toLocaleString()}
                            </span>
                          </div>
                        ))}
                      </div>
                    </section>
                  )}
                  {showMoreInfo && (
                    <section className="hidden min-w-0 rounded-xl border border-(--border-muted) bg-(--bg-soft) px-3 py-2.5 sm:px-4 sm:py-3.5 lg:block">
                      <h4 className={detailSectionHeadingClass}>More info</h4>
                      <dl className="mt-2 grid grid-cols-2 gap-x-3 gap-y-2">
                        {moreInfoRows.map((row) => (
                          <div key={row.label} className="min-w-0 space-y-0.5">
                            <dt className={infoLabelClass}>{row.label}</dt>
                            <dd className="m-0 text-xs break-words text-gray-900 dark:text-gray-100">
                              {row.value}
                            </dd>
                          </div>
                        ))}
                      </dl>
                    </section>
                  )}

                  {showAvailabilitySection && (
                    <section className="min-w-0 rounded-xl border border-(--border-muted) bg-(--bg-soft) px-3 py-2.5 sm:px-4 sm:py-3.5">
                      <h4 className={detailSectionHeadingClass}>Availability</h4>
                      <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1.5 text-xs">
                        <span className="font-medium text-emerald-700 dark:text-emerald-300">
                          {availabilitySummary}
                        </span>
                        {detailAvailabilityCards.hasLibrary && (
                          <span className="inline-flex flex-wrap items-center gap-1.5">
                            <span className={infoLabelClass}>Library</span>
                            <LibraryBadges library={book.library} />
                          </span>
                        )}
                        {detailAvailabilityCards.hasRequests && (
                          <span className="inline-flex flex-wrap items-center gap-1.5">
                            <span className={infoLabelClass}>Requests</span>
                            <RequestedBadges book={book} pendingRequests={pendingRequests} />
                          </span>
                        )}
                      </div>
                    </section>
                  )}

                  {showBookSourceLink && (
                    <section className="min-w-0 rounded-xl border border-(--border-muted) bg-(--bg-soft) px-3 py-2.5 sm:px-4 sm:py-3.5">
                      <div className="flex items-center justify-between gap-2">
                        <h4 className={detailSectionHeadingClass}>External</h4>
                        <a
                          href={book.source_url}
                          target="_blank"
                          rel="noopener noreferrer"
                          aria-label={`View on ${isMetadata ? providerDisplay : 'Source'}`}
                          title={`View on ${isMetadata ? providerDisplay : 'Source'}`}
                          className="release-secondary-control relative inline-flex h-7 shrink-0 items-center justify-center gap-1 rounded-md border border-(--border-muted) bg-(--bg-soft) px-2 text-[11px] font-medium whitespace-nowrap text-emerald-700 transition-none after:absolute after:-inset-y-2 after:content-[''] focus:outline-hidden focus-visible:ring-2 focus-visible:ring-emerald-500/50 dark:text-emerald-300"
                        >
                          <span>View on {isMetadata ? providerDisplay : 'Source'}</span>
                          <svg
                            className="h-3 w-3 shrink-0 opacity-70"
                            fill="none"
                            stroke="currentColor"
                            viewBox="0 0 24 24"
                            aria-hidden="true"
                          >
                            <path
                              strokeLinecap="round"
                              strokeLinejoin="round"
                              strokeWidth={2}
                              d="M10 6H6a2 2 0 00-2 2v10a2 2 0 002 2h10a2 2 0 002-2v-4M14 4h6m0 0v6m0-6L10 14"
                            />
                          </svg>
                        </a>
                      </div>
                    </section>
                  )}
                </aside>
              </div>
            </div>
          </div>

          <footer className="shrink-0 border-t border-(--border-muted) bg-(--panel-bg) px-4 py-3 sm:px-5 sm:py-4">
            <div className="flex w-full items-center justify-end gap-2">
              {hasBookTargets && bookProvider && bookProviderId && (
                <BookTargetDropdown
                  provider={bookProvider}
                  bookId={bookProviderId}
                  onShowToast={onShowToast}
                  variant="pill"
                  widthClassName="shrink-0"
                />
              )}
              <button
                type="button"
                onClick={() => {
                  if (isMetadata) {
                    onFindDownloads?.(book);
                    return;
                  }
                  void handleDownload();
                }}
                disabled={
                  isMetadata ? buttonState.state === 'blocked' : buttonState.state !== 'download'
                }
                className={`release-primary-control relative inline-flex h-9 w-52 shrink-0 items-center justify-center gap-1.5 rounded-lg px-3 text-xs font-semibold text-white transition-none after:absolute after:-inset-y-1 after:content-[''] focus:outline-hidden focus-visible:ring-2 disabled:cursor-not-allowed disabled:opacity-50 sm:w-64 sm:text-sm ${
                  isMetadata ? 'focus-visible:ring-emerald-500/50' : 'focus-visible:ring-sky-500/50'
                } ${downloadButtonClassName}`}
              >
                <span className="truncate">
                  {isMetadata ? metadataActionText : buttonState.text}
                </span>
              </button>
            </div>
          </footer>
        </div>
      </div>
    </div>
  );

  if (typeof document === 'undefined') {
    return modal;
  }

  return createPortal(modal, document.body);
};
