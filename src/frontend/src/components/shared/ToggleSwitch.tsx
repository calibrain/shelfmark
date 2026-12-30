interface ToggleSwitchProps {
  checked: boolean;
  onChange: (checked: boolean) => void;
  disabled?: boolean;
  color?: 'sky' | 'emerald';
  ariaLabel?: string;
}

const colorClasses = {
  sky: { active: 'bg-sky-700', ring: 'focus-visible:ring-sky-500/50' },
  emerald: { active: 'bg-emerald-700', ring: 'focus-visible:ring-emerald-500/50' },
};

export const ToggleSwitch = ({
  checked,
  onChange,
  disabled = false,
  color = 'sky',
  ariaLabel = 'Toggle switch',
}: ToggleSwitchProps) => {
  const { active, ring } = colorClasses[color];

  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={ariaLabel}
      onClick={() => !disabled && onChange(!checked)}
      disabled={disabled}
      className={`relative inline-flex h-6 w-11 shrink-0 items-center rounded-full transition-none after:absolute after:-inset-x-2.5 after:-inset-y-2.5 after:content-[''] focus:outline-hidden focus-visible:ring-2 ${ring} disabled:cursor-not-allowed disabled:opacity-60 ${checked ? active : 'bg-(--text)/25'}`}
    >
      <span
        className={`inline-block h-4 w-4 transform rounded-full bg-white shadow-xs transition-transform duration-200 ${checked ? 'translate-x-6' : 'translate-x-1'}`}
      />
    </button>
  );
};
