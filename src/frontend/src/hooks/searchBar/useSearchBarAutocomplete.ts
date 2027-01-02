import { useCallback, useMemo, useState } from 'react';

import type { TextSearchField } from '../../types';

interface AutocompleteTextState {
  draftValue: string;
  fieldKey: string | null;
  syncedValue: string;
  lastQuery: string;
}

interface UseSearchBarAutocompleteOptions {
  field: TextSearchField | null;
  value: string | number | boolean;
  valueLabel?: string;
  /** Keep the typed query in the input after picking a suggestion (series picker). */
  preserveQueryOnSelection?: boolean;
}

interface UseSearchBarAutocompleteReturn {
  autocompleteEndpoint: string | null;
  autocompleteMinQueryLength: number;
  textInputValue: string;
  /** The last text the user typed (or initial query), retained when picking a suggestion. */
  autocompleteQueryValue: string;
  autocompleteEmptyMessage: string;
  setAutocompleteDraftValue: (nextValue: string) => void;
  setAutocompleteSelection: (value: string, label: string) => void;
  resetAutocomplete: () => void;
}

const getAutocompleteDisplayValue = (
  value: string | number | boolean,
  valueLabel: string | undefined,
): string => {
  let nextValue = typeof value === 'string' ? value : String(value ?? '');
  if (valueLabel && typeof value === 'string' && value.trim() !== '') {
    nextValue = valueLabel;
  }
  return nextValue;
};

const getAutocompleteEmptyMessage = (fieldKey: string | null): string => {
  if (fieldKey === 'author') {
    return 'No authors found';
  }
  if (fieldKey === 'title') {
    return 'No titles found';
  }
  if (fieldKey === 'series') {
    return 'No series found';
  }
  return 'No suggestions found';
};

export const useSearchBarAutocomplete = ({
  field,
  value,
  valueLabel,
  preserveQueryOnSelection = false,
}: UseSearchBarAutocompleteOptions): UseSearchBarAutocompleteReturn => {
  const autocompleteEndpoint = field?.suggestions_endpoint ?? null;
  const autocompleteMinQueryLength = field?.suggestions_min_query_length ?? 2;
  const autocompleteFieldKey = autocompleteEndpoint ? (field?.key ?? null) : null;
  const externalAutocompleteValue = autocompleteEndpoint
    ? getAutocompleteDisplayValue(value, valueLabel)
    : '';

  const [autocompleteTextState, setAutocompleteTextState] = useState<AutocompleteTextState>(() => ({
    draftValue: externalAutocompleteValue,
    fieldKey: autocompleteFieldKey,
    syncedValue: externalAutocompleteValue,
    lastQuery: externalAutocompleteValue,
  }));

  if (
    autocompleteTextState.fieldKey !== autocompleteFieldKey ||
    (autocompleteFieldKey !== null &&
      autocompleteTextState.syncedValue !== externalAutocompleteValue)
  ) {
    setAutocompleteTextState({
      draftValue: externalAutocompleteValue,
      fieldKey: autocompleteFieldKey,
      syncedValue: externalAutocompleteValue,
      lastQuery: externalAutocompleteValue,
    });
  }

  const autocompleteEmptyMessage = useMemo(
    () => getAutocompleteEmptyMessage(autocompleteFieldKey),
    [autocompleteFieldKey],
  );

  const setAutocompleteDraftValue = useCallback((nextValue: string) => {
    setAutocompleteTextState((current) => ({
      ...current,
      draftValue: nextValue,
      syncedValue: nextValue,
      lastQuery: nextValue,
    }));
  }, []);

  const setAutocompleteSelection = useCallback(
    (_nextValue: string, label: string) => {
      setAutocompleteTextState((current) => ({
        draftValue: preserveQueryOnSelection ? current.draftValue : label,
        fieldKey: autocompleteFieldKey,
        // External display value is the label, so keep syncedValue in step with it while
        // retaining the user's typed query for subsequent suggestion lookups.
        syncedValue: label,
        lastQuery: current.lastQuery || label,
      }));
    },
    [autocompleteFieldKey, preserveQueryOnSelection],
  );

  const resetAutocomplete = useCallback(() => {
    setAutocompleteTextState((current) => ({
      ...current,
      draftValue: '',
      syncedValue: '',
      fieldKey: autocompleteFieldKey,
      lastQuery: '',
    }));
  }, [autocompleteFieldKey]);

  return {
    autocompleteEndpoint,
    autocompleteMinQueryLength,
    textInputValue: autocompleteTextState.draftValue,
    autocompleteQueryValue: autocompleteTextState.lastQuery,
    autocompleteEmptyMessage,
    setAutocompleteDraftValue,
    setAutocompleteSelection,
    resetAutocomplete,
  };
};
