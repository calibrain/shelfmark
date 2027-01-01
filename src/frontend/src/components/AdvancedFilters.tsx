import type { ReactNode } from 'react';

import { useSearchMode } from '../contexts/SearchModeContext';
import { CONTENT_OPTIONS } from '../data/filterOptions';
import type { AdvancedFilterState, Language } from '../types';
import { normalizeLanguageSelection } from '../utils/languageFilters';
import { DropdownList } from './DropdownList';
import { LanguageMultiSelect } from './LanguageMultiSelect';

const FORMAT_TYPES = [
  'pdf',
  'epub',
  'mobi',
  'azw3',
  'fb2',
  'djvu',
  'cbz',
  'cbr',
  'zip',
  'rar',
] as const;

interface AdvancedFiltersProps {
  visible: boolean;
  bookLanguages: Language[];
  defaultLanguage: string[];
  filters: AdvancedFilterState;
  onFiltersChange: (updates: Partial<AdvancedFilterState>) => void;
  formClassName?: string;
  renderWrapper?: (form: ReactNode) => ReactNode;
  /** Use 'fixed' inside a scrolling container so option lists are not clipped. */
  positionStrategy?: 'absolute' | 'fixed';
}

export const AdvancedFilters = ({
  visible,
  bookLanguages,
  defaultLanguage,
  filters,
  onFiltersChange,
  formClassName,
  renderWrapper,
  positionStrategy = 'absolute',
}: AdvancedFiltersProps) => {
  const { searchMode } = useSearchMode();
  const selectionTone = searchMode === 'direct' ? 'sky' : 'default';
  const { lang, content, formats } = filters;

  const handleLangChange = (next: string[]) => {
    const normalized = normalizeLanguageSelection(next);
    onFiltersChange({ lang: normalized });
  };

  const handleContentChange = (next: string[] | string) => {
    const value = Array.isArray(next) ? (next[0] ?? '') : next;
    onFiltersChange({ content: value });
  };

  const handleFormatsChange = (next: string[] | string) => {
    let nextFormats: string[] = [];
    if (Array.isArray(next)) {
      nextFormats = next;
    } else if (next) {
      nextFormats = [next];
    }
    onFiltersChange({ formats: nextFormats });
  };

  const formatOptions = FORMAT_TYPES.map((format) => ({
    value: format,
    label: format.toUpperCase(),
  }));

  if (!visible) return null;

  const wrapperClassName = formClassName ? '' : 'px-2 lg:ml-16 lg:w-[calc(50vw+4rem)]';

  const settingsForm = (
    <div className={wrapperClassName} role="presentation" onMouseDown={(e) => e.stopPropagation()}>
      <div className="space-y-4">
        <form
          id="search-filters"
          className={formClassName ?? 'grid grid-cols-1 gap-4 md:grid-cols-2 lg:grid-cols-3'}
        >
          <LanguageMultiSelect
            options={bookLanguages}
            value={lang}
            onChange={handleLangChange}
            defaultLanguageCodes={defaultLanguage}
            label="Language"
            positionStrategy={positionStrategy}
            detachedPanel
            selectionTone={selectionTone}
            panelRadius="0.5rem"
            triggerRadius="0.5rem"
            maxMenuHeight={200}
          />
          <DropdownList
            label="Content"
            options={CONTENT_OPTIONS}
            value={content}
            onChange={handleContentChange}
            placeholder="All"
            positionStrategy={positionStrategy}
            detachedPanel
            selectionTone={selectionTone}
            panelRadius="0.5rem"
            triggerRadius="0.5rem"
            maxMenuHeight={200}
          />
          <DropdownList
            label="Formats"
            placeholder="Any"
            options={formatOptions}
            value={formats}
            onChange={handleFormatsChange}
            multiple
            showCheckboxes
            keepOpenOnSelect
            positionStrategy={positionStrategy}
            detachedPanel
            selectionTone={selectionTone}
            panelRadius="0.5rem"
            triggerRadius="0.5rem"
            maxMenuHeight={200}
          />
        </form>
      </div>
    </div>
  );

  return renderWrapper ? (
    renderWrapper(settingsForm)
  ) : (
    <div className="mb-4 w-full border-b pt-6 pb-4" style={{ borderColor: 'var(--border-muted)' }}>
      <div className="w-full px-4 sm:px-6 lg:px-8">{settingsForm}</div>
    </div>
  );
};
