import { useCallback, useMemo, useRef, useState } from 'react';

import { useBackButtonHandler } from '../hooks/useBackButton';
import { useBodyScrollLock } from '../hooks/useBodyScrollLock';
import { useCoverPreview } from '../hooks/useCoverPreview';
import { useDialogFocus } from '../hooks/useDialogFocus';
import { useEscapeKey } from '../hooks/useEscapeKey';
import { useMediaQuery } from '../hooks/useMediaQuery';
import { useMountEffect } from '../hooks/useMountEffect';
import { getMetadataBookInfo } from '../services/api';
import type { CreateRequestPayload } from '../types';
import type { RequestConfirmationPreview } from '../utils/requestConfirmation';
import {
  applyRequestNoteToPayload,
  buildRequestConfirmationPreview,
  enrichPreviewFromBook,
  MAX_REQUEST_NOTE_LENGTH,
  truncateRequestNote,
} from '../utils/requestConfirmation';
import { isSourceBackedRequestPayload } from '../utils/requestPayload';

interface RequestConfirmationModalProps {
  payload: CreateRequestPayload | null;
  extraPayloads?: CreateRequestPayload[];
  allowNotes: boolean;
  onConfirm: (
    payload: CreateRequestPayload,
    extraPayloads?: CreateRequestPayload[],
  ) => Promise<boolean>;
  onClose: () => void;
}

interface RequestConfirmationModalSessionProps {
  payload: CreateRequestPayload;
  extraPayloads?: CreateRequestPayload[];
  allowNotes: boolean;
  onConfirm: (
    payload: CreateRequestPayload,
    extraPayloads?: CreateRequestPayload[],
  ) => Promise<boolean>;
  onClose: () => void;
}

const getRequestConfirmationPreviewSignature = (
  preview: RequestConfirmationPreview,
  payload: CreateRequestPayload,
): string => {
  return [
    payload.context.request_level,
    payload.context.content_type,
    payload.context.source,
    preview.title,
    preview.author,
    preview.year,
    preview.seriesLine,
    preview.releaseLine,
  ].join('|');
};

const getRequestConfirmationSessionKey = (payload: CreateRequestPayload): string => {
  return [
    payload.context.source,
    payload.context.content_type,
    payload.context.request_level,
    JSON.stringify(payload.book_data),
    JSON.stringify(payload.release_data ?? null),
    String(payload.on_behalf_of_user_id ?? ''),
  ].join('|');
};

const EMPTY_PAYLOADS: CreateRequestPayload[] = [];

export function RequestConfirmationModal({
  payload,
  extraPayloads = EMPTY_PAYLOADS,
  allowNotes,
  onConfirm,
  onClose,
}: RequestConfirmationModalProps) {
  if (!payload) {
    return null;
  }

  return (
    <RequestConfirmationModalSession
      key={getRequestConfirmationSessionKey(payload)}
      payload={payload}
      extraPayloads={extraPayloads}
      allowNotes={allowNotes}
      onConfirm={onConfirm}
      onClose={onClose}
    />
  );
}

/** The open confirmation dialog, mounted fresh per request so its form state starts empty. */
function RequestConfirmationModalSession({
  payload,
  extraPayloads = EMPTY_PAYLOADS,
  allowNotes,
  onConfirm,
  onClose,
}: RequestConfirmationModalSessionProps) {
  const [note, setNote] = useState('');
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [isClosing, setIsClosing] = useState(false);

  const handleClose = useCallback(() => {
    if (isSubmitting) {
      return;
    }
    setIsClosing(true);
    window.setTimeout(() => {
      onClose();
    }, 220);
  }, [isSubmitting, onClose]);

  useBodyScrollLock(Boolean(payload));
  useEscapeKey(Boolean(payload), handleClose);
  useBackButtonHandler(Boolean(payload), 1100, handleClose);
  // Focus the note on desktop, but keep phones/tablets from popping the keyboard on open.
  const isTouchOrCompact = useMediaQuery('(hover: none), (max-width: 767px)');
  const noteRef = useRef<HTMLTextAreaElement>(null);
  const dialogFocus = useDialogFocus(isTouchOrCompact ? undefined : noteRef);

  const basePreview = useMemo(() => {
    return payload ? buildRequestConfirmationPreview(payload) : null;
  }, [payload]);

  const extraPreviewEntries = useMemo(() => {
    const signatureCounts = new Map<string, number>();

    return extraPayloads.map((extraPayload) => {
      const preview = buildRequestConfirmationPreview(extraPayload);
      const signature = getRequestConfirmationPreviewSignature(preview, extraPayload);
      const nextCount = (signatureCounts.get(signature) ?? 0) + 1;
      signatureCounts.set(signature, nextCount);

      return {
        key: nextCount === 1 ? signature : `${signature}|${nextCount}`,
        payload: extraPayload,
        preview,
      };
    });
  }, [extraPayloads]);

  const [enriched, setEnriched] = useState<RequestConfirmationPreview | null>(null);
  const enrichRef = useRef(0);

  useMountEffect(() => {
    const bookData = payload.book_data || {};
    const currentBasePreview = basePreview;
    if (!currentBasePreview) {
      return;
    }
    const provider = bookData.provider;
    const providerId = bookData.provider_id;

    // Only fetch for metadata providers, and skip if series info is already present
    if (
      typeof provider !== 'string' ||
      !provider ||
      typeof providerId !== 'string' ||
      !providerId ||
      isSourceBackedRequestPayload(payload) ||
      bookData.series_name
    ) {
      return;
    }

    const id = ++enrichRef.current;
    getMetadataBookInfo(provider, providerId)
      .then((book) => {
        if (id !== enrichRef.current) return;
        if (book.series_name) {
          setEnriched((prev) => enrichPreviewFromBook(prev ?? currentBasePreview, book));
        }
      })
      .catch(() => {
        // Enrichment is best-effort; ignore failures
      });
  });

  const preview = enriched ?? basePreview;
  const { coverPreview, onCoverError } = useCoverPreview(preview?.preview);

  if (!preview) return null;

  const titleId = 'request-confirmation-modal-title';
  const confirmDisabled = isSubmitting || (allowNotes && note.length > MAX_REQUEST_NOTE_LENGTH);

  const submit = async () => {
    if (confirmDisabled) {
      return;
    }

    setIsSubmitting(true);
    try {
      const nextPayload = applyRequestNoteToPayload(payload, note, allowNotes);
      const success = await onConfirm(
        nextPayload,
        extraPayloads.length > 0 ? extraPayloads : undefined,
      );
      if (!success) {
        setIsSubmitting(false);
      }
    } catch {
      setIsSubmitting(false);
    }
  };

  return (
    <div className="fixed inset-0 z-[1100] flex items-center justify-center p-4">
      <button
        type="button"
        className={`absolute inset-0 bg-black/60 transition-opacity duration-[220ms] ${isClosing ? 'opacity-0' : 'opacity-100'}`}
        onClick={handleClose}
        tabIndex={-1}
        aria-label="Close request confirmation"
      />

      <div
        className={`relative w-full max-w-xl rounded-2xl border border-(--border-muted) shadow-2xl ${isClosing ? 'settings-modal-exit' : 'settings-modal-enter'}`}
        {...dialogFocus}
        style={{ background: 'var(--panel-bg)' }}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
      >
        <header className="flex items-center justify-between border-b border-(--border-muted) px-6 py-4">
          <h3 id={titleId} className="text-lg font-semibold">
            {extraPayloads.length > 0 ? 'Request Book & Audiobook' : 'Request Book'}
          </h3>
          <button
            type="button"
            onClick={handleClose}
            className="release-icon-control inline-flex h-11 w-11 items-center justify-center rounded-xl text-(--text) transition-none focus:outline-hidden focus-visible:ring-2 focus-visible:ring-sky-500/50 disabled:cursor-not-allowed disabled:opacity-50 sm:h-9 sm:w-9"
            aria-label="Close request confirmation"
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
        </header>

        <div className="space-y-4 px-6 py-5">
          <div className="rounded-xl border border-(--border-muted) bg-(--bg-soft) px-4 py-4">
            <div className="flex gap-4">
              <div className="h-24 w-16 shrink-0 overflow-hidden rounded-xl border border-(--border-muted) bg-(--bg)">
                {coverPreview ? (
                  <img
                    src={coverPreview}
                    alt={`${preview.title} cover`}
                    className="h-full w-full object-cover object-top"
                    onError={onCoverError}
                  />
                ) : (
                  <div className="flex h-full w-full items-center justify-center text-[10px] opacity-60">
                    No cover
                  </div>
                )}
              </div>
              <div className="min-w-0 flex-1">
                <p className="text-sm leading-snug font-semibold">{preview.title}</p>
                <p className="mt-1 text-sm opacity-80">{preview.author}</p>
                {(preview.year || preview.seriesLine) && (
                  <div className="mt-1.5 flex flex-wrap items-center gap-x-2 gap-y-0.5">
                    {preview.year && <span className="text-xs opacity-60">{preview.year}</span>}
                    {preview.year && preview.seriesLine && (
                      <span className="text-xs opacity-40">·</span>
                    )}
                    {preview.seriesLine && (
                      <span className="text-xs opacity-60">{preview.seriesLine}</span>
                    )}
                  </div>
                )}
                {/* Release lines — show all (primary + extras) with content type labels when combined */}
                {(preview.releaseLine || extraPreviewEntries.length > 0) && (
                  <div className="mt-1.5 space-y-0.5">
                    {preview.releaseLine && (
                      <p className="text-xs opacity-60">
                        {extraPreviewEntries.length > 0 && (
                          <span className="font-medium opacity-80">
                            {payload.context.content_type === 'ebook' ? 'Book: ' : 'Audiobook: '}
                          </span>
                        )}
                        {preview.releaseLine}
                      </p>
                    )}
                    {extraPreviewEntries.map(
                      ({ key, payload: extraPayload, preview: extraPreview }) =>
                        extraPreview.releaseLine && (
                          <p key={key} className="text-xs opacity-60">
                            <span className="font-medium opacity-80">
                              {extraPayload.context.content_type === 'ebook'
                                ? 'Book: '
                                : 'Audiobook: '}
                            </span>
                            {extraPreview.releaseLine}
                          </p>
                        ),
                    )}
                  </div>
                )}
              </div>
            </div>
          </div>

          {allowNotes && (
            <div className="space-y-1">
              <label htmlFor="request-note" className="text-sm font-medium">
                Note (optional)
              </label>
              <textarea
                ref={noteRef}
                id="request-note"
                aria-label="Note (optional)"
                value={note}
                onChange={(event) => setNote(truncateRequestNote(event.target.value))}
                maxLength={MAX_REQUEST_NOTE_LENGTH}
                rows={4}
                className="min-h-[96px] w-full resize-y rounded-xl border border-(--border-muted) bg-(--bg) px-3 py-2 text-base focus:border-sky-500 focus:ring-2 focus:ring-sky-500/50 focus:outline-hidden md:text-sm"
                placeholder="Add context for admins reviewing this request..."
                disabled={isSubmitting}
              />
              <p className="text-right text-xs opacity-60">
                {note.length}/{MAX_REQUEST_NOTE_LENGTH}
              </p>
            </div>
          )}
        </div>

        <footer className="flex items-center justify-end gap-3 border-t border-(--border-muted) px-6 py-4">
          <button
            type="button"
            onClick={handleClose}
            disabled={isSubmitting}
            className="release-secondary-control min-h-11 rounded-xl border border-(--border-muted) bg-(--bg-soft) px-4 py-2 text-sm font-medium text-(--text) transition-none focus:outline-hidden focus-visible:ring-2 focus-visible:ring-sky-500/50 disabled:cursor-not-allowed disabled:opacity-50 sm:min-h-10"
          >
            Cancel
          </button>
          <button
            type="button"
            onClick={() => {
              void submit();
            }}
            disabled={confirmDisabled}
            className="release-sky-primary-control inline-flex min-h-11 items-center gap-2 rounded-xl bg-sky-700 px-5 py-2 text-sm font-medium text-white transition-none focus:outline-hidden focus-visible:ring-2 focus-visible:ring-sky-500/50 disabled:cursor-not-allowed disabled:opacity-60 sm:min-h-10"
          >
            {isSubmitting ? (
              <>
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
                    d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4z"
                  />
                </svg>
                Requesting...
              </>
            ) : (
              'Request'
            )}
          </button>
        </footer>
      </div>
    </div>
  );
}
