import type { AudiobookDestination } from '../types';
import { DropdownList, type DropdownListOption } from './DropdownList';

interface AudiobookDestinationSelectProps {
  destinations?: AudiobookDestination[];
  value: string;
  onChange: (value: string) => void;
  disabled?: boolean;
  layout?: 'stacked' | 'inline';
}

export interface AudiobookDestinationDisplay {
  label: string;
  unavailable: boolean;
}

const EMPTY_DESTINATIONS: AudiobookDestination[] = [];

/** Format a request's audiobook library for display, or null when the feature is inactive. */
export function resolveAudiobookDestinationDisplay(
  destinationId: unknown,
  destinations: AudiobookDestination[] = EMPTY_DESTINATIONS,
): AudiobookDestinationDisplay | null {
  const id = typeof destinationId === 'string' ? destinationId.trim() : '';
  if (!id) {
    return destinations.length > 0 ? { label: 'Default', unavailable: false } : null;
  }
  const match = destinations.find((row) => row.id === id);
  if (match) {
    return { label: match.name, unavailable: false };
  }
  return { label: `Unavailable (${id})`, unavailable: true };
}

export function AudiobookDestinationSelect({
  destinations = EMPTY_DESTINATIONS,
  value,
  onChange,
  disabled = false,
  layout = 'stacked',
}: AudiobookDestinationSelectProps) {
  // Preserve a removed selection visibly so it cannot silently become Default.
  const unavailable = Boolean(value) && !destinations.some((row) => row.id === value);
  if (destinations.length === 0 && !unavailable) return null;

  const options: DropdownListOption[] = [
    { value: '', label: 'Default' },
    ...(unavailable
      ? [{ value, label: 'Unavailable library — choose another', disabled: true }]
      : []),
    ...destinations.map((destination) => ({
      value: destination.id,
      label: destination.name,
    })),
  ];

  const handleChange = (next: string[] | string) => {
    const selected = Array.isArray(next) ? (next[0] ?? '') : next;
    onChange(selected);
  };

  const buttonClassName = [
    layout === 'inline' ? 'py-1.5 text-xs sm:text-sm' : '',
    disabled ? 'cursor-not-allowed opacity-50' : '',
    unavailable ? 'border-amber-500/70 text-amber-700 dark:text-amber-300' : '',
  ]
    .filter(Boolean)
    .join(' ');

  if (layout === 'inline') {
    return (
      <div className="space-y-1">
        <div className="flex items-center justify-between gap-3">
          <span className="shrink-0 text-xs font-medium text-zinc-600 dark:text-zinc-400">
            Audiobook library
          </span>
          <DropdownList
            options={options}
            value={value}
            onChange={handleChange}
            disabled={disabled}
            align="right"
            widthClassName="min-w-0 max-w-[16rem] flex-1 sm:w-56 sm:flex-none"
            buttonClassName={buttonClassName}
            positionStrategy="fixed"
          />
        </div>
        {unavailable && (
          <p className="text-xs text-amber-600 dark:text-amber-400">
            The previously selected library is no longer configured. Choose another library or
            Default.
          </p>
        )}
      </div>
    );
  }

  return (
    <div className="space-y-1.5">
      <p className="text-sm font-medium">Audiobook library</p>
      <DropdownList
        options={options}
        value={value}
        onChange={handleChange}
        disabled={disabled}
        widthClassName="w-full"
        buttonClassName={buttonClassName}
        positionStrategy="fixed"
      />
      {unavailable && (
        <p className="text-xs text-amber-600 dark:text-amber-400">
          The previously selected library is no longer configured. Choose another library or
          Default.
        </p>
      )}
    </div>
  );
}
