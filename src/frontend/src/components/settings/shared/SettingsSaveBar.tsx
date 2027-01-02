export const SETTINGS_PRIMARY_BUTTON_CLASS =
  'h-12 w-full rounded-xl bg-sky-700 text-[15px] font-semibold text-white transition-none press-primary-sky disabled:cursor-not-allowed disabled:opacity-50';

interface SettingsSaveBarProps {
  onSave: () => void | Promise<void>;
  isSaving: boolean;
}

export const SettingsSaveBar = ({ onSave, isSaving }: SettingsSaveBarProps) => (
  <div
    className="shrink-0 border-t border-(--border-muted) bg-(--panel-bg) px-5 pt-4 md:px-6"
    style={{ paddingBottom: 'calc(1rem + env(safe-area-inset-bottom))' }}
  >
    <button
      type="button"
      onClick={() => {
        void onSave();
      }}
      disabled={isSaving}
      className={SETTINGS_PRIMARY_BUTTON_CLASS}
    >
      {isSaving ? (
        <span className="flex items-center justify-center gap-2">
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
          Saving...
        </span>
      ) : (
        'Save Changes'
      )}
    </button>
  </div>
);
