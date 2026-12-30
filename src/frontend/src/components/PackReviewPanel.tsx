import { useLayoutEffect, useRef, useState } from 'react';

import type { PackBook, PackPlan, Release } from '../types';
import {
  applyIgnoredFiles,
  describePackPlan,
  parseSeriesPositionInput,
  setBookIgnored,
  toBookPlanPayload,
  updateReviewBook,
} from '../utils/packReview';
import { ToggleSwitch } from './shared/ToggleSwitch';

interface PackReviewPanelProps {
  release: Release;
  plan: PackPlan;
  books: PackBook[];
  onChange: (books: PackBook[]) => void;
  onBack: () => void;
  /** `null` means "treat the whole release as one book". */
  onConfirm: (books: PackBook[] | null, ignoredFiles?: string[]) => Promise<void>;
  isSubmitting: boolean;
}

const inputClassName =
  'w-full rounded-xl border border-(--border-muted) bg-(--bg) px-2 py-1 text-base text-(--text) md:text-sm focus:border-emerald-500 focus:outline-none';

const AutoGrowTitleTextarea = ({
  value,
  onChange,
  ariaLabel,
  disabled,
}: {
  value: string;
  onChange: (value: string) => void;
  ariaLabel: string;
  disabled: boolean;
}) => {
  const ref = useRef<HTMLTextAreaElement>(null);

  useLayoutEffect(() => {
    const element = ref.current;
    if (!element || element.value !== value) {
      return undefined;
    }
    const resizeToContent = () => {
      element.style.height = 'auto';
      element.style.height = `${element.scrollHeight}px`;
    };
    resizeToContent();
    let lastWidth = element.getBoundingClientRect().width;
    if (typeof ResizeObserver === 'undefined') {
      const handleWindowResize = () => {
        const nextWidth = element.getBoundingClientRect().width;
        if (Math.abs(nextWidth - lastWidth) < 0.5) {
          return;
        }
        lastWidth = nextWidth;
        resizeToContent();
      };
      window.addEventListener('resize', handleWindowResize);
      return () => window.removeEventListener('resize', handleWindowResize);
    }
    const observer = new ResizeObserver((entries) => {
      const entry = entries[0];
      if (!entry) {
        return;
      }
      const nextWidth = entry.contentRect.width;
      if (Math.abs(nextWidth - lastWidth) < 0.5) {
        return;
      }
      lastWidth = nextWidth;
      resizeToContent();
    });
    observer.observe(element);
    return () => observer.disconnect();
  }, [value]);

  return (
    <textarea
      ref={ref}
      rows={1}
      value={value}
      onChange={(event) => onChange(event.target.value.replace(/\s*\n+\s*/g, ' '))}
      onKeyDown={(event) => {
        if (event.key === 'Enter') {
          event.preventDefault();
        }
      }}
      aria-label={ariaLabel}
      disabled={disabled}
      className={`${inputClassName} block resize-none overflow-hidden leading-6`}
    />
  );
};
export const PackReviewPanel = ({
  release,
  plan,
  books,
  onChange,
  onBack,
  onConfirm,
  isSubmitting,
}: PackReviewPanelProps) => {
  const [singleBook, setSingleBook] = useState(false);
  const [expandedFiles, setExpandedFiles] = useState<number | null>(null);
  const [showIgnored, setShowIgnored] = useState(false);
  const [userIgnored, setUserIgnored] = useState<ReadonlySet<string>>(new Set());

  const toggleFile = (file: string) => {
    setUserIgnored((prev) => {
      const next = new Set(prev);
      if (next.has(file)) next.delete(file);
      else next.add(file);
      return next;
    });
  };

  const payloadBooks = toBookPlanPayload(applyIgnoredFiles(books, userIgnored));
  const canConfirm = !isSubmitting && (singleBook || payloadBooks.length > 0);
  const confirmLabel = singleBook
    ? 'Download as one book'
    : `Download ${payloadBooks.length} ${payloadBooks.length === 1 ? 'book' : 'books'}`;

  return (
    <div className="flex flex-col gap-4 px-5 py-4" data-testid="pack-review-panel">
      <div>
        <h3 className="text-base font-semibold text-(--text)">
          This release contains several books
        </h3>
        <p className="mt-1 text-sm text-zinc-500 dark:text-zinc-400">
          <span className="font-medium text-(--text)">{release.title}</span> ·{' '}
          {describePackPlan(applyIgnoredFiles(books, userIgnored), [
            ...plan.ignored,
            ...userIgnored,
          ])}
        </p>
        <p className="mt-1 text-xs text-zinc-500 dark:text-zinc-400">
          Each book below is filed separately with its own title. Fix any titles before downloading
          — the author and series come from the book you searched.
        </p>
      </div>

      <div className="flex items-center justify-between gap-3 rounded-xl border border-(--border-muted) px-3 py-2">
        <div className="min-w-0 flex-1">
          <p className="text-sm font-medium text-(--text)">Treat as a single book</p>
          <p className="text-xs text-zinc-500 dark:text-zinc-400">
            Use this if the split is wrong and the files are really one audiobook.
          </p>
        </div>
        <ToggleSwitch
          checked={singleBook}
          onChange={setSingleBook}
          color="emerald"
          ariaLabel="Treat as a single book"
          disabled={isSubmitting}
        />
      </div>

      <div
        className={`flex flex-col divide-y divide-[color-mix(in_srgb,var(--border-muted)_60%,transparent)] ${
          singleBook ? 'pointer-events-none opacity-40' : ''
        }`}
      >
        <div className="hidden grid-cols-[minmax(0,1fr)_44px_60px_76px_84px] gap-2 pb-1 text-xs font-medium tracking-wide text-zinc-500 uppercase sm:grid dark:text-zinc-400">
          <span>Title</span>
          <span>Series</span>
          <span>Year</span>
          <span className="text-right">Files</span>
          <span className="text-right">Skip</span>
        </div>
        {books.map((book, index) => {
          const skipped = book.files.every((file) => userIgnored.has(file));
          const ignoredCount = book.files.filter((file) => userIgnored.has(file)).length;
          const partiallyIgnored = !skipped && ignoredCount > 0;
          const fileNoun = book.files.length === 1 ? 'file' : 'files';
          return (
            <div
              key={book.files[0] ?? index}
              className={`py-2 ${skipped ? 'opacity-50' : ''}`}
              data-skipped={skipped}
            >
              <div className="flex flex-col gap-2 sm:grid sm:grid-cols-[minmax(0,1fr)_44px_60px_76px_84px] sm:items-start sm:gap-2">
                <AutoGrowTitleTextarea
                  value={book.title}
                  onChange={(nextTitle) =>
                    onChange(updateReviewBook(books, index, { title: nextTitle }))
                  }
                  ariaLabel={`Title for book ${index + 1}`}
                  disabled={isSubmitting}
                />
                <div className="flex items-end gap-2 sm:contents">
                  <label className="flex w-[44px] shrink-0 flex-col gap-0.5 text-[10px] font-medium tracking-wide text-zinc-500 uppercase sm:contents dark:text-zinc-400">
                    <span className="sm:hidden">Series</span>
                    <input
                      type="text"
                      inputMode="decimal"
                      value={book.series_position ?? ''}
                      onChange={(e) =>
                        onChange(
                          updateReviewBook(books, index, {
                            series_position: parseSeriesPositionInput(e.target.value),
                          }),
                        )
                      }
                      aria-label={`Series position for book ${index + 1}`}
                      className={inputClassName}
                      disabled={isSubmitting}
                    />
                  </label>
                  <label className="flex w-[60px] shrink-0 flex-col gap-0.5 text-[10px] font-medium tracking-wide text-zinc-500 uppercase sm:contents dark:text-zinc-400">
                    <span className="sm:hidden">Year</span>
                    <input
                      type="text"
                      inputMode="numeric"
                      value={book.year ?? ''}
                      onChange={(e) => {
                        const parsed = parseSeriesPositionInput(e.target.value);
                        onChange(
                          updateReviewBook(books, index, {
                            year: parsed === null ? null : Math.trunc(parsed),
                          }),
                        );
                      }}
                      aria-label={`Year for book ${index + 1}`}
                      className={inputClassName}
                      disabled={isSubmitting}
                    />
                  </label>
                  <div className="ml-auto flex items-center gap-2 sm:contents">
                    <button
                      type="button"
                      onClick={() => setExpandedFiles(expandedFiles === index ? null : index)}
                      className="hover-surface inline-flex h-9 items-center justify-self-end rounded-lg px-1 text-right text-sm whitespace-nowrap text-zinc-500 transition-colors focus:outline-hidden focus-visible:ring-2 focus-visible:ring-emerald-500/50 sm:h-auto sm:py-0.5 dark:text-zinc-400"
                      aria-expanded={expandedFiles === index}
                    >
                      {partiallyIgnored ? (
                        <span
                          className="text-amber-600 dark:text-amber-400"
                          title={`${ignoredCount} of ${book.files.length} ${fileNoun} skipped`}
                        >
                          {book.files.length - ignoredCount} of {book.files.length} {fileNoun}
                        </span>
                      ) : (
                        `${book.files.length} ${fileNoun}`
                      )}
                    </button>
                    <div
                      className="flex items-center gap-1 justify-self-end text-xs whitespace-nowrap text-zinc-500 dark:text-zinc-400"
                      title="Skip this book"
                    >
                      <ToggleSwitch
                        checked={skipped}
                        onChange={(checked) =>
                          setUserIgnored(setBookIgnored(userIgnored, book, checked))
                        }
                        color="emerald"
                        ariaLabel={`Skip book ${index + 1}`}
                        disabled={isSubmitting}
                      />
                      <span>Skip</span>
                    </div>
                  </div>
                </div>
              </div>
              {expandedFiles === index && (
                <ul
                  data-no-swipe
                  className="mt-2 max-h-40 overflow-y-auto rounded-lg bg-(--bg-soft) px-3 py-2 font-mono text-xs break-all text-zinc-600 dark:text-zinc-300"
                >
                  {book.files.map((file) => (
                    <li key={file}>
                      <div className="flex items-center gap-2 py-2">
                        <ToggleSwitch
                          checked={!userIgnored.has(file)}
                          onChange={() => toggleFile(file)}
                          color="emerald"
                          ariaLabel={`Include ${file}`}
                          disabled={isSubmitting}
                        />
                        <span className={userIgnored.has(file) ? 'line-through opacity-60' : ''}>
                          {file}
                        </span>
                      </div>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          );
        })}
      </div>

      {plan.ignored.length > 0 && (
        <div>
          <button
            type="button"
            onClick={() => setShowIgnored(!showIgnored)}
            className="press-link text-xs text-zinc-500 underline-offset-2 dark:text-zinc-400"
            aria-expanded={showIgnored}
          >
            {plan.ignored.length} {plan.ignored.length === 1 ? 'file' : 'files'} ignored (not a book
            format)
          </button>
          {showIgnored && (
            <ul
              data-no-swipe
              className="mt-2 max-h-32 overflow-y-auto rounded-lg bg-(--bg-soft) px-3 py-2 font-mono text-xs break-all text-zinc-600 dark:text-zinc-300"
            >
              {plan.ignored.map((file) => (
                <li key={file}>{file}</li>
              ))}
            </ul>
          )}
        </div>
      )}

      <div className="flex items-center justify-end gap-3 border-t border-(--border-muted) pt-4">
        <button
          type="button"
          onClick={onBack}
          disabled={isSubmitting}
          className="release-secondary-control inline-flex min-h-11 items-center justify-center rounded-lg border border-(--border-muted) bg-(--bg-soft) px-4 text-sm font-medium text-(--text) transition-none focus:outline-hidden focus-visible:ring-2 focus-visible:ring-emerald-500/50 disabled:opacity-50 sm:min-h-9"
        >
          &larr; Back
        </button>
        <button
          type="button"
          onClick={() => void onConfirm(singleBook ? null : payloadBooks, [...userIgnored])}
          disabled={!canConfirm}
          className="release-primary-control inline-flex min-h-11 items-center justify-center rounded-lg bg-emerald-700 px-4 text-sm font-semibold text-white transition-none focus:outline-hidden focus-visible:ring-2 focus-visible:ring-emerald-500/50 disabled:cursor-not-allowed disabled:opacity-60 sm:min-h-9"
        >
          {isSubmitting ? 'Queuing…' : confirmLabel}
        </button>
      </div>
    </div>
  );
};
