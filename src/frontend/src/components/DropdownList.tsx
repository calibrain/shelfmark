import type { ReactNode } from 'react';

import { Dropdown } from './Dropdown';

export interface DropdownListOption {
  value: string;
  label: string;
  description?: string;
  disabled?: boolean;
  icon?: ReactNode;
  group?: string;
}

interface DropdownListProps {
  label?: string;
  placeholder?: string;
  options: DropdownListOption[];
  multiple?: boolean;
  showCheckboxes?: boolean;
  value: string[] | string | null | undefined;
  onChange: (value: string[] | string) => void;
  align?: 'left' | 'right' | 'auto';
  widthClassName?: string;
  buttonClassName?: string;
  optionClassName?: string;
  panelClassName?: string;
  panelRadius?: string;
  triggerRadius?: string;
  selectionTone?: 'default' | 'sky';
  summaryFormatter?: (selected: DropdownListOption[], placeholder: string) => ReactNode;
  keepOpenOnSelect?: boolean;
  triggerChrome?: 'default' | 'minimal';
  positionStrategy?: 'absolute' | 'fixed';
  /** Render the option panel in normal flow inside a containing panel instead of overlaying it. */
  inline?: boolean;
  detachedPanel?: boolean;
  maxMenuHeight?: number;
  renderTrigger?: (props: { isOpen: boolean; toggle: () => void }) => ReactNode;
  onOpenChange?: (isOpen: boolean) => void;
}

export const DropdownList = ({
  label,
  placeholder = 'Select an option',
  options,
  multiple = false,
  showCheckboxes,
  value,
  onChange,
  align,
  widthClassName,
  buttonClassName,
  optionClassName = '',
  panelClassName,
  panelRadius,
  triggerRadius,
  selectionTone = 'default',
  summaryFormatter,
  keepOpenOnSelect,
  triggerChrome = 'default',
  positionStrategy,
  inline,
  detachedPanel,
  maxMenuHeight,
  renderTrigger,
  onOpenChange,
}: DropdownListProps) => {
  const selectedValues = normalizeValue(value, multiple);
  const selectedOptions = options.filter((opt) => selectedValues.includes(opt.value));
  const checkboxEnabled = showCheckboxes ?? multiple;
  const stayOpenOnSelect = keepOpenOnSelect ?? multiple;

  const renderSummary = () => {
    if (summaryFormatter) {
      return summaryFormatter(selectedOptions, placeholder);
    }

    if (selectedOptions.length === 0) {
      // For single select with empty string value, find and show the empty value option label
      if (!multiple) {
        const emptyOption = options.find((opt) => opt.value === '');
        if (emptyOption) {
          return emptyOption.label;
        }
      }
      return <span className="opacity-60">{placeholder}</span>;
    }

    if (!multiple) {
      return selectedOptions[0]?.label ?? placeholder;
    }

    if (selectedOptions.length === 1) {
      return selectedOptions[0].label;
    }

    const [first, second, ...rest] = selectedOptions.map((opt) => opt.label);
    const suffix = rest.length > 0 ? ` +${rest.length}` : '';
    return `${first}, ${second ?? ''}${suffix}`.trim();
  };

  const handleOptionClick = (option: DropdownListOption, close: () => void) => {
    if (option.disabled) return;

    if (multiple) {
      const next = selectedValues.includes(option.value)
        ? selectedValues.filter((v) => v !== option.value)
        : [...selectedValues, option.value];
      onChange(next);
      if (!stayOpenOnSelect) {
        close();
      }
      return;
    }

    if (selectedValues[0] === option.value) {
      close();
      return;
    }

    onChange(option.value);
    close();
  };

  return (
    <Dropdown
      label={label}
      summary={renderSummary()}
      align={align}
      widthClassName={widthClassName}
      buttonClassName={buttonClassName}
      panelClassName={panelClassName}
      panelRadius={panelRadius}
      triggerRadius={triggerRadius}
      triggerChrome={triggerChrome}
      positionStrategy={positionStrategy}
      inline={inline}
      detachedPanel={detachedPanel}
      maxMenuHeight={maxMenuHeight}
      renderTrigger={renderTrigger}
      onOpenChange={onOpenChange}
      contentKey={options}
    >
      {({ close }) => {
        let lastGroup: string | undefined;
        return (
          <div role="listbox" aria-multiselectable={multiple} className="p-1">
            {options.map((option) => {
              const showGroupHeader = option.group != null && option.group !== lastGroup;
              if (option.group != null) lastGroup = option.group;
              const optionSelected = selectedValues.includes(option.value);
              const selectedRowClass =
                selectionTone === 'sky'
                  ? 'dropdown-option-selected dropdown-option-selected-sky'
                  : 'dropdown-option-selected';
              const optionStateClass =
                optionSelected && !multiple ? selectedRowClass : 'hover-surface';
              const checkboxSelectedClass =
                selectionTone === 'sky'
                  ? 'border-(--sky-selection-bg) bg-(--sky-selection-bg) text-(--sky-selection-fg)'
                  : 'border-(--selection-bg) bg-(--selection-bg) text-(--selection-fg)';
              return (
                <div key={option.value}>
                  {showGroupHeader && (
                    <div className="px-3 pt-2 pb-1 text-xs font-semibold tracking-wider uppercase opacity-70 select-none">
                      {option.group}
                    </div>
                  )}
                  <button
                    type="button"
                    className={`flex min-h-10 w-full items-center gap-2 ${panelRadius === '0.5rem' ? 'rounded' : 'rounded-lg'} px-3 py-2 text-left text-sm transition-none md:min-h-0 md:py-2 ${optionStateClass} ${option.disabled ? 'cursor-not-allowed opacity-50' : ''} ${optionClassName}`}
                    onClick={() => handleOptionClick(option, close)}
                    disabled={option.disabled}
                    role="option"
                    aria-selected={selectedValues.includes(option.value)}
                  >
                    {checkboxEnabled && (
                      <span
                        aria-hidden="true"
                        className={`flex h-4 w-4 shrink-0 items-center justify-center rounded-sm border ${
                          selectedValues.includes(option.value)
                            ? checkboxSelectedClass
                            : 'border-(--border-muted)'
                        }`}
                      >
                        {selectedValues.includes(option.value) && (
                          <svg
                            className="h-3 w-3"
                            fill="none"
                            stroke="currentColor"
                            viewBox="0 0 24 24"
                            strokeWidth="3"
                          >
                            <path
                              strokeLinecap="round"
                              strokeLinejoin="round"
                              d="m4.5 12.75 6 6 9-13.5"
                            />
                          </svg>
                        )}
                      </span>
                    )}
                    {option.icon}
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-col">
                        <span>{option.label}</span>
                        {option.description && (
                          <span className="text-xs opacity-70">{option.description}</span>
                        )}
                      </div>
                    </div>
                    {!multiple && selectedValues.includes(option.value) && (
                      <span className="dropdown-option-check ml-auto" aria-hidden="true">
                        <svg
                          className="h-3 w-3"
                          fill="none"
                          stroke="currentColor"
                          viewBox="0 0 24 24"
                          strokeWidth="3"
                        >
                          <path
                            strokeLinecap="round"
                            strokeLinejoin="round"
                            d="m4.5 12.75 6 6 9-13.5"
                          />
                        </svg>
                      </span>
                    )}
                  </button>
                </div>
              );
            })}
          </div>
        );
      }}
    </Dropdown>
  );
};

const normalizeValue = (
  value: string[] | string | null | undefined,
  multiple: boolean,
): string[] => {
  if (multiple) {
    if (Array.isArray(value)) {
      return value;
    }
    if (typeof value === 'string') {
      return [value];
    }
    return [];
  }

  if (Array.isArray(value)) {
    return value.length ? [value[0]] : [];
  }

  if (typeof value === 'string') {
    return [value];
  }

  return [];
};
