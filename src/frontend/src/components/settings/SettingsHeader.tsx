interface SettingsHeaderProps {
  title: string;
  showBack?: boolean;
  showClose?: boolean;
  onBack?: () => void;
  onClose: () => void;
}

export const SettingsHeader = ({
  title,
  showBack = false,
  showClose = true,
  onBack,
  onClose,
}: SettingsHeaderProps) => (
  <header
    className="flex shrink-0 items-center gap-3 border-b border-(--border-muted) px-5 py-4"
    style={{ paddingTop: 'calc(1rem + env(safe-area-inset-top))' }}
  >
    {showBack && (
      <button
        type="button"
        onClick={onBack}
        className="-ml-2 inline-flex h-11 w-11 items-center justify-center rounded-full transition-none hover:bg-(--hover-action) sm:h-10 sm:w-10"
        aria-label="Go back"
      >
        <svg
          className="h-5 w-5"
          xmlns="http://www.w3.org/2000/svg"
          fill="none"
          viewBox="0 0 24 24"
          strokeWidth={1.5}
          stroke="currentColor"
        >
          <path strokeLinecap="round" strokeLinejoin="round" d="M15.75 19.5L8.25 12l7.5-7.5" />
        </svg>
      </button>
    )}
    <h2 className="flex-1 text-lg font-semibold">{title}</h2>
    {showClose && (
      <button
        type="button"
        onClick={onClose}
        className="inline-flex h-11 w-11 items-center justify-center rounded-full transition-none hover:bg-(--hover-action) sm:h-10 sm:w-10"
        aria-label="Close settings"
      >
        <svg
          className="h-5 w-5"
          xmlns="http://www.w3.org/2000/svg"
          fill="none"
          viewBox="0 0 24 24"
          strokeWidth={1.5}
          stroke="currentColor"
        >
          <path strokeLinecap="round" strokeLinejoin="round" d="M6 18L18 6M6 6l12 12" />
        </svg>
      </button>
    )}
  </header>
);
