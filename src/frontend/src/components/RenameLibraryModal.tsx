import { useRef, useState } from 'react';

import { useBodyScrollLock } from '../hooks/useBodyScrollLock';
import { useDialogFocus } from '../hooks/useDialogFocus';
import { useEscapeKey } from '../hooks/useEscapeKey';
import {
  applyLibraryRename,
  previewLibraryRename,
  type LibraryRenameItem,
  type LibraryRenameResponse,
} from '../services/api';

interface RenameLibraryModalProps {
  onClose: () => void;
}

const STATUS_STYLES: Record<LibraryRenameItem['status'], string> = {
  rename: 'border-sky-500/40 text-sky-600 dark:text-sky-400',
  unchanged: 'border-(--border-muted) text-slate-500 dark:text-slate-400',
  conflict: 'border-amber-500/40 text-amber-600 dark:text-amber-400',
  unreadable: 'border-(--border-muted) text-slate-400 dark:text-slate-500',
};

const STATUS_LABELS: Record<LibraryRenameItem['status'], string> = {
  rename: 'rename',
  unchanged: 'already matches',
  conflict: 'skipped',
  unreadable: 'no metadata',
};

const describe = (item: LibraryRenameItem): string => {
  if (item.status === 'rename') return `${item.source} → ${item.target}`;
  if (item.status === 'unchanged') return item.source;
  return item.detail ? `${item.source} — ${item.detail}` : item.source;
};

/**
 * Rename a folder that was downloaded before the naming template existed.
 *
 * Two steps on purpose: the preview is the list the user agrees to, and the apply is a
 * second call that plans again from disk. A rename cannot be undone from here, so the
 * button says how many files it will move rather than just "Rename".
 */
export function RenameLibraryModal({ onClose }: RenameLibraryModalProps) {
  const [folder, setFolder] = useState('');
  const [preview, setPreview] = useState<LibraryRenameResponse | null>(null);
  const [result, setResult] = useState<LibraryRenameResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [isChecking, setIsChecking] = useState(false);
  const [isRenaming, setIsRenaming] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);
  const dialogFocus = useDialogFocus(inputRef);

  const isBusy = isChecking || isRenaming;
  const shown = result ?? preview;
  const pending = preview?.counts.rename ?? 0;

  const handleClose = () => {
    if (isBusy) return;
    onClose();
  };

  useBodyScrollLock(true);
  useEscapeKey(true, handleClose);

  const runPreview = async () => {
    const target = folder.trim();
    if (!target || isBusy) return;

    setIsChecking(true);
    setError(null);
    setResult(null);
    try {
      setPreview(await previewLibraryRename(target));
    } catch (err) {
      setPreview(null);
      setError(err instanceof Error ? err.message : 'Could not read that folder');
    } finally {
      setIsChecking(false);
    }
  };

  const runApply = async () => {
    const target = folder.trim();
    if (!target || isBusy || pending === 0) return;

    setIsRenaming(true);
    setError(null);
    try {
      setResult(await applyLibraryRename(target));
      setPreview(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not rename those files');
    } finally {
      setIsRenaming(false);
    }
  };

  const summaryLine = (): string | null => {
    if (result) {
      const left = result.counts.conflict + result.counts.unreadable;
      return `${result.counts.rename} renamed, ${left} left alone`;
    }
    if (preview) {
      return `${preview.counts.rename} to rename, ${preview.counts.unchanged} already match`;
    }
    return null;
  };

  const titleId = 'rename-library-modal-title';

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4">
      <button
        type="button"
        className="absolute inset-0 bg-black/60"
        onClick={handleClose}
        tabIndex={-1}
        aria-label="Close rename dialog"
      />

      <div
        className="settings-modal-enter relative flex max-h-[85vh] w-full max-w-2xl flex-col rounded-xl border border-(--border-muted) shadow-2xl"
        style={{ background: 'var(--bg)' }}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        {...dialogFocus}
      >
        <header className="flex items-center justify-between border-b border-(--border-muted) px-6 py-4">
          <h3 id={titleId} className="text-lg font-semibold">
            Rename a folder
          </h3>
          <button
            type="button"
            onClick={handleClose}
            className="rounded-lg p-1.5 transition-colors hover:bg-(--hover-surface) disabled:cursor-not-allowed disabled:opacity-50"
            aria-label="Close rename dialog"
            disabled={isBusy}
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

        <div className="space-y-4 overflow-y-auto px-6 py-4">
          <p className="text-sm text-slate-600 dark:text-slate-300">
            Applies your naming template to the books already in a folder, using the metadata inside
            each file. Nothing outside that folder is touched, and a file whose metadata cannot be
            read is left alone.
          </p>

          <label className="block space-y-1.5">
            <span className="text-sm font-medium">Folder</span>
            <div className="flex gap-2">
              <input
                ref={inputRef}
                type="text"
                value={folder}
                onChange={(event) => {
                  setFolder(event.target.value);
                  setPreview(null);
                  setResult(null);
                }}
                onKeyDown={(event) => {
                  if (event.key === 'Enter') {
                    event.preventDefault();
                    void runPreview();
                  }
                }}
                placeholder="/books/unsorted"
                className="w-full rounded-lg border border-(--border-muted) bg-(--bg-soft) px-3 py-2 text-sm outline-none focus:border-sky-500"
                disabled={isBusy}
              />
              <button
                type="button"
                onClick={() => void runPreview()}
                disabled={isBusy || folder.trim() === ''}
                className="hover-action shrink-0 rounded-lg border border-(--border-muted) bg-(--bg-soft) px-4 py-2 text-sm font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-50"
              >
                {isChecking ? 'Reading…' : 'Check'}
              </button>
            </div>
          </label>

          {error ? (
            <p className="rounded-lg border border-red-500/40 px-3 py-2 text-sm text-red-600 dark:text-red-400">
              {error}
            </p>
          ) : null}

          {shown ? (
            <>
              <p className="text-xs text-slate-500 dark:text-slate-400">
                Template: <span className="font-mono">{shown.template}</span>
              </p>
              <ul className="space-y-1">
                {shown.items.map((item) => (
                  <li
                    key={`${item.source}-${item.target}-${item.status}`}
                    className="flex items-start gap-2 rounded-lg border border-(--border-muted) px-3 py-2 text-sm"
                  >
                    <span
                      className={`shrink-0 rounded-full border px-2 py-0.5 text-[0.65rem] tracking-wide uppercase ${STATUS_STYLES[item.status]}`}
                    >
                      {STATUS_LABELS[item.status]}
                    </span>
                    <span className="break-all">{describe(item)}</span>
                  </li>
                ))}
              </ul>
              {shown.items.length === 0 ? (
                <p className="text-sm text-slate-500 dark:text-slate-400">
                  No files in that folder.
                </p>
              ) : null}
            </>
          ) : null}
        </div>

        <footer className="flex items-center justify-between gap-3 border-t border-(--border-muted) px-6 py-4">
          <span className="text-sm text-slate-500 dark:text-slate-400">
            {summaryLine()}
          </span>
          <div className="flex gap-2">
            <button
              type="button"
              onClick={handleClose}
              className="hover-surface rounded-lg border border-(--border-muted) px-4 py-2 text-sm font-medium transition-colors"
            >
              {result ? 'Done' : 'Cancel'}
            </button>
            {pending > 0 && !result ? (
              <button
                type="button"
                onClick={() => void runApply()}
                disabled={isBusy}
                className="rounded-lg bg-sky-600 px-4 py-2 text-sm font-medium text-white transition-colors hover:bg-sky-700 disabled:cursor-not-allowed disabled:opacity-50"
              >
                {isRenaming ? 'Renaming…' : `Rename ${pending} file${pending === 1 ? '' : 's'}`}
              </button>
            ) : null}
          </div>
        </footer>
      </div>
    </div>
  );
}
