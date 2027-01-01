import type { ComponentType, InputHTMLAttributes, ReactNode } from 'react';
import {
  forwardRef,
  useId,
  useImperativeHandle,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from 'react';

import { useSearchMode } from '../contexts/SearchModeContext';
import { useSearchBarAutocomplete } from '../hooks/searchBar/useSearchBarAutocomplete';
import { useBackButtonHandler } from '../hooks/useBackButton';
import { useDismiss } from '../hooks/useDismiss';
import { useLatestCallback } from '../hooks/useLatestCallback';
import { useMediaQuery } from '../hooks/useMediaQuery';
import { useMountEffect } from '../hooks/useMountEffect';
import type { DynamicFieldOption } from '../services/api';
import type {
  ContentType,
  MetadataProviderSummary,
  MetadataSearchField,
  QueryTargetOption,
  SearchMode,
  SortOption,
} from '../types';
import { prefersReducedMotion } from '../utils/prefersReducedMotion';
import { SearchBarAutocompleteSession } from './SearchBarAutocompleteSession';
import { SearchBarDynamicOptionsSession } from './SearchBarDynamicOptionsSession';
import type { SearchOptionsSheetHandle } from './SearchOptionsSheet';
import { SearchOptionsSheet } from './SearchOptionsSheet';
import { ToggleSwitch } from './shared/ToggleSwitch';

type SearchOptionsLayout = 'popover' | 'inline';

interface SearchBarProps {
  value: string | number | boolean;
  valueLabel?: string;
  /** The shared typed query, kept visible for series picks (e.g. typing `red rising`, then picking a series). */
  typedQuery?: string;
  onChange: (value: string | number | boolean, label?: string) => void;
  onSubmit: () => void;
  isLoading?: boolean;
  isAdmin?: boolean;
  /** Advanced search settings (search mode + metadata provider) in the options menu (admin only). */
  onSearchModeChange?: (mode: SearchMode) => void;
  metadataProviders?: MetadataProviderSummary[];
  activeMetadataProvider?: string | null;
  onMetadataProviderChange?: (provider: string) => void;
  /** Direct-mode filters rendered in the options menu's Filters section. */
  filtersContent?: ReactNode;
  placeholder?: string;
  inputAriaLabel?: string;
  className?: string;
  inputClassName?: string;
  controlsClassName?: string;
  clearButtonLabel?: string;
  clearButtonTitle?: string;
  searchButtonLabel?: string;
  searchButtonTitle?: string;
  autoComplete?: string;
  enterKeyHint?: InputHTMLAttributes<HTMLInputElement>['enterKeyHint'];
  contentType?: ContentType;
  onContentTypeChange?: (type: ContentType) => void;
  allowedContentTypes?: ContentType[];
  combinedMode?: boolean;
  combinedModeLocked?: boolean;
  onCombinedModeChange?: (enabled: boolean) => void;
  queryTargets?: QueryTargetOption[];
  activeQueryTarget?: string;
  onQueryTargetChange?: (target: string) => void;
  activeQueryField?: MetadataSearchField | null;
  disabled?: boolean;
  optionsLayout: SearchOptionsLayout;
}

export interface SearchBarHandle {
  submit: () => void;
  openOptions: () => void;
}

const EMPTY_SORT_OPTIONS: SortOption[] = [];
const EMPTY_AUTOCOMPLETE_OPTIONS: DynamicFieldOption[] = [];
const EMPTY_QUERY_TARGETS: QueryTargetOption[] = [];

const OPTIONS_LAYOUT_CLASSES: Record<
  SearchOptionsLayout | 'sheet',
  { panel: string; group: string; options: string; option: string }
> = {
  popover: {
    panel: 'flex flex-col divide-y divide-(--border-muted)',
    group: 'flex flex-col gap-2 py-3 first:pt-0 last:pb-0',
    options: 'grid grid-cols-2 gap-2',
    option: '',
  },
  inline: {
    panel:
      'dropdown-panel-enter flex flex-col gap-3 px-1 pt-2 sm:flex-row sm:flex-wrap sm:items-start sm:gap-x-8 sm:gap-y-2',
    group: 'flex min-w-0 flex-col gap-2',
    // Phones: compact 2-column grid chips (same density as the results dropdown) so the
    // expanded menu fits without scrolling; from sm up: single flex row as before.
    options: 'grid grid-cols-2 gap-2 sm:flex sm:flex-row sm:flex-wrap',
    option: '',
  },
  // Phone bottom sheet: no internal rules (groups use spacing + uppercase labels like
  // Settings), 20px lateral insets and 44px chips for comfortable touch targets.
  sheet: {
    panel: 'flex flex-col',
    group: 'flex flex-col gap-2 py-2 first:pt-0 last:pb-0',
    options: 'grid grid-cols-2 gap-2',
    option: 'min-h-10 px-3',
  },
};

const BookIcon = () => (
  <svg
    className="h-5 w-5 shrink-0"
    fill="none"
    viewBox="0 0 24 24"
    strokeWidth="1.5"
    stroke="currentColor"
    aria-hidden="true"
  >
    <path
      strokeLinecap="round"
      strokeLinejoin="round"
      d="M12 6.042A8.967 8.967 0 0 0 6 3.75c-1.052 0-2.062.18-3 .512v14.25A8.987 8.987 0 0 1 6 18c2.305 0 4.408.867 6 2.292m0-14.25a8.966 8.966 0 0 1 6-2.292c1.052 0 2.062.18 3 .512v14.25A8.987 8.987 0 0 0 18 18a8.967 8.967 0 0 0-6 2.292m0-14.25v14.25"
    />
  </svg>
);

const AudiobookIcon = () => (
  <svg
    className="h-5 w-5 shrink-0"
    fill="none"
    viewBox="0 0 24 24"
    strokeWidth="1.5"
    stroke="currentColor"
    aria-hidden="true"
  >
    <path
      strokeLinecap="round"
      strokeLinejoin="round"
      d="M19.114 5.636a9 9 0 0 1 0 12.728M16.463 8.288a5.25 5.25 0 0 1 0 7.424M6.75 8.25l4.72-4.72a.75.75 0 0 1 1.28.53v15.88a.75.75 0 0 1-1.28.53l-4.72-4.72H4.51c-.88 0-1.704-.507-1.938-1.354A9.009 9.009 0 0 1 2.25 12c0-.83.112-1.633.322-2.396C2.806 8.756 3.63 8.25 4.51 8.25H6.75Z"
    />
  </svg>
);

const BothIcon = () => (
  <svg
    className="h-5 w-5"
    fill="none"
    viewBox="0 0 24 24"
    strokeWidth="1.5"
    stroke="currentColor"
    aria-hidden="true"
  >
    <path
      strokeLinecap="round"
      strokeLinejoin="round"
      d="M13.19 8.688a4.5 4.5 0 0 1 1.242 7.244l-4.5 4.5a4.5 4.5 0 0 1-6.364-6.364l1.757-1.757m13.35-.622 1.757-1.757a4.5 4.5 0 0 0-6.364-6.364l-4.5 4.5a4.5 4.5 0 0 0 1.242 7.244"
    />
  </svg>
);

const CheckIcon = ({ className = 'w-3.5 h-3.5' }: { className?: string }) => (
  <svg
    className={className}
    fill="none"
    viewBox="0 0 24 24"
    strokeWidth="2.5"
    stroke="currentColor"
    aria-hidden="true"
  >
    <path strokeLinecap="round" strokeLinejoin="round" d="m4.5 12.75 6 6 9-13.5" />
  </svg>
);

const AdvancedSettingsIcon = () => (
  <svg
    className="h-4 w-4 shrink-0"
    fill="none"
    viewBox="0 0 24 24"
    strokeWidth="1.5"
    stroke="currentColor"
    aria-hidden="true"
  >
    <path
      strokeLinecap="round"
      strokeLinejoin="round"
      d="M10.5 6h9.75M10.5 6a1.5 1.5 0 1 1-3 0m3 0a1.5 1.5 0 1 0-3 0M3.75 6H7.5m3 12h9.75m-9.75 0a1.5 1.5 0 0 1-3 0m3 0a1.5 1.5 0 0 0-3 0m-3.75 0H7.5m9-6h3.75m-3.75 0a1.5 1.5 0 0 1-3 0m3 0a1.5 1.5 0 0 0-3 0m-9.75 0h9.75"
    />
  </svg>
);

const CONTENT_TYPE_OPTIONS: { type: ContentType; label: string; Icon: ComponentType }[] = [
  { type: 'ebook', label: 'Books', Icon: BookIcon },
  { type: 'audiobook', label: 'Audiobooks', Icon: AudiobookIcon },
];

const SEARCH_MODE_OPTIONS: { value: SearchMode; label: string; description: string }[] = [
  {
    value: 'universal',
    label: 'Universal',
    description:
      'Metadata-based search with downloads from all sources. Book and Audiobook support.',
  },
  {
    value: 'direct',
    label: 'Direct',
    description: 'Search web sources for books and download directly. Works out of the box.',
  },
];

const OptionsGroupHeader = ({ label }: { label: string }) => (
  <div className="flex min-h-6 items-center px-1">
    <span className="text-xs font-semibold tracking-wider uppercase opacity-70">{label}</span>
  </div>
);

const getDefaultPlaceholder = (
  contentType: ContentType,
  activeQueryTarget: QueryTargetOption | undefined,
  fallback?: string,
  isCombinedMode?: boolean,
): string => {
  if (fallback) return fallback;

  if (!activeQueryTarget || activeQueryTarget.source === 'general') {
    if (isCombinedMode) return 'Search Books & Audiobooks';
    return contentType === 'ebook' ? 'Search Books' : 'Search Audiobooks';
  }

  if (activeQueryTarget.source === 'manual') {
    return 'Search releases directly…';
  }

  const field = activeQueryTarget.field;
  if (field?.placeholder) {
    return field.placeholder;
  }

  return `Search by ${activeQueryTarget.label.toLowerCase()}…`;
};

const hasActiveValue = (value: string | number | boolean): boolean => {
  if (typeof value === 'string') {
    return value.trim().length > 0;
  }
  if (typeof value === 'number') {
    return true;
  }
  return value;
};

const getClearedValue = (field?: MetadataSearchField | null): string | boolean => {
  if (field?.type === 'CheckboxSearchField') {
    return false;
  }
  return '';
};

export const SearchBar = forwardRef<SearchBarHandle, SearchBarProps>(
  (
    {
      value,
      valueLabel,
      typedQuery = '',
      onChange,
      onSubmit,
      isLoading = false,
      isAdmin = false,
      onSearchModeChange,
      metadataProviders,
      activeMetadataProvider,
      onMetadataProviderChange,
      filtersContent,
      placeholder,
      inputAriaLabel = 'Search books',
      className = '',
      inputClassName = '',
      controlsClassName = '',
      clearButtonLabel = 'Clear search input',
      clearButtonTitle = 'Clear search',
      searchButtonLabel = 'Search books',
      searchButtonTitle = 'Search',
      autoComplete = 'off',
      enterKeyHint = 'search',
      contentType = 'ebook',
      onContentTypeChange,
      allowedContentTypes,
      combinedMode = false,
      combinedModeLocked = false,
      onCombinedModeChange,
      queryTargets = EMPTY_QUERY_TARGETS,
      activeQueryTarget = 'general',
      onQueryTargetChange,
      activeQueryField,
      disabled = false,
      optionsLayout,
    },
    ref,
  ) => {
    const { searchMode } = useSearchMode();
    const inputRef = useRef<HTMLInputElement>(null);
    const searchFocusScrollYRef = useRef<number | null>(null);
    const searchFocusScrollUserScrolledRef = useRef(false);
    const searchFocusScrollCleanupRef = useRef<(() => void) | null>(null);
    const scrollRestoreTimerRef = useRef<number | null>(null);

    const stopTrackingSearchFocusScroll = useLatestCallback(() => {
      searchFocusScrollCleanupRef.current?.();
      searchFocusScrollCleanupRef.current = null;
    });

    const rememberSearchFocusScroll = useLatestCallback(() => {
      if (scrollRestoreTimerRef.current !== null) {
        window.clearTimeout(scrollRestoreTimerRef.current);
        scrollRestoreTimerRef.current = null;
      }
      if (searchFocusScrollYRef.current !== null) {
        return;
      }
      searchFocusScrollYRef.current = window.scrollY;
      searchFocusScrollUserScrolledRef.current = false;
      stopTrackingSearchFocusScroll();
      const markUserScroll = () => {
        searchFocusScrollUserScrolledRef.current = true;
      };
      window.addEventListener('touchmove', markUserScroll, { passive: true });
      window.addEventListener('wheel', markUserScroll, { passive: true });
      searchFocusScrollCleanupRef.current = () => {
        window.removeEventListener('touchmove', markUserScroll);
        window.removeEventListener('wheel', markUserScroll);
      };
    });

    const restoreSearchFocusScroll = useLatestCallback(() => {
      stopTrackingSearchFocusScroll();
      const savedY = searchFocusScrollYRef.current;
      const userScrolled = searchFocusScrollUserScrolledRef.current;
      searchFocusScrollYRef.current = null;
      searchFocusScrollUserScrolledRef.current = false;
      if (savedY === null || userScrolled) {
        return;
      }
      const restore = () => {
        if (Math.abs(window.scrollY - savedY) > 1) {
          window.scrollTo(0, savedY);
        }
      };
      requestAnimationFrame(restore);
      scrollRestoreTimerRef.current = window.setTimeout(() => {
        scrollRestoreTimerRef.current = null;
        restore();
      }, 260);
    });

    useMountEffect(() => () => {
      stopTrackingSearchFocusScroll();
      if (scrollRestoreTimerRef.current !== null) {
        window.clearTimeout(scrollRestoreTimerRef.current);
        scrollRestoreTimerRef.current = null;
      }
    });
    const buttonRef = useRef<HTMLButtonElement>(null);
    // Deferred submits below run from a timeout, not an Effect, so this is a latest-value
    // callback rather than an Effect Event. See useLatestCallback.
    const submitLatest = useLatestCallback(() => onSubmit());
    const selectorRef = useRef<HTMLDivElement>(null);
    const hasSearchQuery = hasActiveValue(value);
    const [isSelectOpen, setIsSelectOpen] = useState(false);
    const [isSearchFocused, setIsSearchFocused] = useState(false);
    const [isAutocompleteOpen, setIsAutocompleteOpen] = useState(false);
    const selectTriggerRef = useRef<HTMLButtonElement>(null);
    const selectPanelRef = useRef<HTMLDivElement>(null);
    const autocompletePanelRef = useRef<HTMLDivElement>(null);
    const autocompleteContentRef = useRef<HTMLDivElement>(null);
    const autocompletePanelHeightRef = useRef<number | null>(null);
    const seriesToggleRef = useRef<HTMLButtonElement>(null);
    const optionsPanelId = useId();
    const optionsPanelRef = useRef<HTMLDivElement>(null);
    const optionsBodyRef = useRef<HTMLDivElement>(null);
    const isPopover = optionsLayout === 'popover';
    // Phones present the same groups in a modal bottom sheet (see SearchOptionsSheet)
    // so the search layout never shifts when the menu opens. The sheet uses its own
    // compact layout variant (divider-separated groups, smaller chips) so the expanded
    // Advanced section still fits a phone viewport in two columns.
    const isMobileViewport = useMediaQuery('(max-width: 639px)');
    const layoutClasses = isMobileViewport
      ? OPTIONS_LAYOUT_CLASSES.sheet
      : OPTIONS_LAYOUT_CLASSES[optionsLayout];
    const [isOptionsOpen, setIsOptionsOpen] = useState(false);
    const [isSearchSettingsExpanded, setIsSearchSettingsExpanded] = useState(false);
    const [popoverMaxHeight, setPopoverMaxHeight] = useState<number | null>(null);
    const searchOptionsSheetRef = useRef<SearchOptionsSheetHandle>(null);
    const finalizeCloseOptions = () => {
      setIsOptionsOpen(false);
      setIsSearchSettingsExpanded(false);
    };
    const closeOptions = () => {
      if (isMobileViewport && isOptionsOpen && searchOptionsSheetRef.current) {
        searchOptionsSheetRef.current.requestClose();
        return;
      }
      finalizeCloseOptions();
    };
    const handleDesktopOptionsBack = useLatestCallback(() => {
      if (isSearchSettingsExpanded) {
        setIsSearchSettingsExpanded(false);
        return;
      }
      closeOptions();
    });
    // Desktop inline/popover Search settings: Back collapses Advanced first, then closes the panel.
    useBackButtonHandler(!isMobileViewport && isOptionsOpen, 70, handleDesktopOptionsBack);

    const hasMultipleContentTypes = !allowedContentTypes || allowedContentTypes.length !== 1;
    const showContentTypeSelector =
      searchMode !== 'direct' && !!onContentTypeChange && hasMultipleContentTypes;
    // Keep the selector reachable whenever the menu holds something to offer: the
    // admin settings row and (direct mode) filters must not depend on having a content
    // or query-target choice, otherwise a single-content-type server would hide the
    // only route to Search mode / provider settings.
    const showSearchSettingsSection = isAdmin && Boolean(onSearchModeChange);
    const hasDirectFilters = searchMode === 'direct' && Boolean(filtersContent);
    const showQueryTargetSelector =
      showContentTypeSelector ||
      queryTargets.length > 1 ||
      showSearchSettingsSection ||
      hasDirectFilters;
    const inputPaddingClass = showQueryTargetSelector ? 'pl-3 rounded-r-full' : 'pl-4 rounded-full';
    const searchInputClass = [
      'w-full min-w-0 py-3 border-0 outline-hidden search-input bg-transparent',
      inputPaddingClass,
    ].join(' ');

    const activeTarget = useMemo(
      () => queryTargets.find((target) => target.key === activeQueryTarget) ?? queryTargets[0],
      [queryTargets, activeQueryTarget],
    );
    const showActiveTargetLabel = queryTargets.length > 0 && activeTarget?.source !== 'general';

    // Manual search browses release sources directly, one media type at a time — the
    // combined ("both") flow doesn't apply. Present a plain, switchable Books/Audiobooks
    // choice for it, even when combined search is forced on for metadata targets.
    const isManualTarget = activeTarget?.source === 'manual';
    const combinedSelectionActive = combinedMode && !isManualTarget;
    const combinedSelectorLocked = combinedModeLocked && !isManualTarget;
    const combinedToggleAvailable = !!onCombinedModeChange && !isManualTarget;

    // The inline panel renders below the bar, outside selectorRef. On phones the sheet
    // handles dismissal itself (backdrop, Close, Done, Escape), so outside-click
    // dismissal only applies to the desktop panels.
    useDismiss(
      isOptionsOpen && !isMobileViewport,
      [selectorRef, optionsPanelRef],
      closeOptions,
      '[data-focus-scope="floating"]',
    );
    useDismiss(isSelectOpen, [selectPanelRef, selectTriggerRef], () => setIsSelectOpen(false));
    useDismiss(
      isAutocompleteOpen,
      [autocompletePanelRef, inputRef, seriesToggleRef, buttonRef],
      () => setIsAutocompleteOpen(false),
    );

    // Fit the popover menu into the space below the search bar (the start-screen bar sits
    // mid-page, so a fixed max-height could push the menu off-screen).
    useLayoutEffect(() => {
      if (!isPopover || !isOptionsOpen || isMobileViewport) {
        return undefined;
      }
      const updateMaxHeight = () => {
        const anchor = selectorRef.current;
        if (!anchor) {
          return;
        }
        const available = window.innerHeight - anchor.getBoundingClientRect().bottom - 16;
        setPopoverMaxHeight(Math.max(0, Math.min(608, Math.floor(available))));
      };
      updateMaxHeight();
      window.addEventListener('resize', updateMaxHeight);
      window.addEventListener('scroll', updateMaxHeight, true);
      return () => {
        window.removeEventListener('resize', updateMaxHeight);
        window.removeEventListener('scroll', updateMaxHeight, true);
      };
    }, [isPopover, isOptionsOpen, isMobileViewport]);

    // Keep the expanded settings visible in the scrolling menu body when the groups above
    // them change height (e.g. switching content type while Advanced is open). The
    // Advanced row itself must not move, so we never scroll the body on expand — only
    // re-pin if the user had already scrolled the body to the bottom.
    useLayoutEffect(() => {
      const body =
        isPopover && isOptionsOpen && isSearchSettingsExpanded && !isMobileViewport
          ? optionsBodyRef.current
          : null;
      if (!body) {
        return undefined;
      }
      let wasAtBottom = body.scrollHeight - body.scrollTop - body.clientHeight < 2;
      const onScroll = () => {
        wasAtBottom = body.scrollHeight - body.scrollTop - body.clientHeight < 2;
      };
      body.addEventListener('scroll', onScroll, { passive: true });
      const pinIfAtBottom = () => {
        if (wasAtBottom) {
          body.scrollTop = body.scrollHeight;
        }
      };
      if (typeof ResizeObserver === 'undefined') {
        return () => body.removeEventListener('scroll', onScroll);
      }
      const observer = new ResizeObserver(pinIfAtBottom);
      const content = body.firstElementChild;
      if (content) {
        observer.observe(content);
      }
      return () => {
        observer.disconnect();
        body.removeEventListener('scroll', onScroll);
      };
    }, [isPopover, isOptionsOpen, isSearchSettingsExpanded, isMobileViewport]);

    const dynamicEndpoint =
      activeQueryField?.type === 'DynamicSelectSearchField'
        ? activeQueryField.options_endpoint
        : null;
    const [dynamicOptionsState, setDynamicOptionsState] = useState<{
      endpoint: string;
      options: SortOption[];
    } | null>(null);
    const [autocompleteRequestState, setAutocompleteRequestState] = useState<{
      requestKey: string;
      options: DynamicFieldOption[];
      isLoading: boolean;
    } | null>(null);
    const textSearchField = activeQueryField?.type === 'TextSearchField' ? activeQueryField : null;
    const {
      autocompleteEndpoint,
      autocompleteMinQueryLength,
      textInputValue: autocompleteTextInputValue,
      autocompleteQueryValue,
      autocompleteEmptyMessage,
      setAutocompleteDraftValue,
      setAutocompleteSelection,
      resetAutocomplete,
    } = useSearchBarAutocomplete({
      field: textSearchField,
      value,
      valueLabel,
      preserveQueryOnSelection:
        textSearchField?.key === 'series' || textSearchField?.key === 'author',
    });
    const dynamicOptions =
      dynamicEndpoint && dynamicOptionsState?.endpoint === dynamicEndpoint
        ? dynamicOptionsState.options
        : EMPTY_SORT_OPTIONS;
    const isDynamicLoading =
      dynamicEndpoint !== null && dynamicOptionsState?.endpoint !== dynamicEndpoint;
    const isSeriesField = activeQueryField?.key === 'series';
    const isAuthorField = activeQueryField?.key === 'author';
    const isAutocompleteMatchField = isSeriesField || isAuthorField;
    const hasSelectedSuggestion = Boolean(valueLabel);
    const preservedSeriesQuery =
      isAutocompleteMatchField && hasSelectedSuggestion && typedQuery.trim() !== ''
        ? typedQuery
        : '';
    let textInputValue = autocompleteTextInputValue;
    if (preservedSeriesQuery) {
      // Keep the user's original search (e.g. `red rising`) visible after a series or
      // author pick so they can switch matches without retyping.
      textInputValue = preservedSeriesQuery;
    } else if (!autocompleteEndpoint) {
      textInputValue = typeof value === 'string' ? value : String(value ?? '');
    }
    const normalizedAutocompleteQuery =
      preservedSeriesQuery.trim() ||
      (isAutocompleteMatchField && hasSelectedSuggestion && autocompleteQueryValue.trim()
        ? autocompleteQueryValue.trim()
        : textInputValue.trim());
    const autocompleteRequestKey =
      autocompleteEndpoint &&
      isAutocompleteOpen &&
      normalizedAutocompleteQuery.length >= autocompleteMinQueryLength
        ? `${autocompleteEndpoint}::${normalizedAutocompleteQuery.toLowerCase()}`
        : null;
    const autocompleteOptions =
      autocompleteRequestKey && autocompleteRequestState?.requestKey === autocompleteRequestKey
        ? autocompleteRequestState.options
        : EMPTY_AUTOCOMPLETE_OPTIONS;
    const isAutocompleteLoading =
      autocompleteRequestKey !== null &&
      (autocompleteRequestState?.requestKey !== autocompleteRequestKey ||
        autocompleteRequestState.isLoading);

    // Resolve options for any select-type field
    const selectOptions: SortOption[] = useMemo(() => {
      if (activeQueryField?.type === 'SelectSearchField') {
        return activeQueryField.options;
      }
      if (activeQueryField?.type === 'DynamicSelectSearchField') {
        return dynamicOptions;
      }
      return [];
    }, [activeQueryField, dynamicOptions]);

    const isSelectField =
      activeQueryField?.type === 'SelectSearchField' ||
      activeQueryField?.type === 'DynamicSelectSearchField';

    useImperativeHandle(ref, () => ({
      submit: () => {
        buttonRef.current?.click();
      },
      openOptions: () => {
        if (!isMobileViewport || !showQueryTargetSelector || isOptionsOpen) {
          return;
        }
        inputRef.current?.blur();
        setIsOptionsOpen(true);
        setIsSelectOpen(false);
        setIsAutocompleteOpen(false);
      },
    }));

    const handleClearSearch = () => {
      onChange(getClearedValue(activeQueryField));
      setIsSelectOpen(false);
      setIsAutocompleteOpen(false);
      resetAutocomplete();
      inputRef.current?.focus();
    };

    const handleContentTypeSelect = (type: ContentType) => {
      onContentTypeChange?.(type);
      onCombinedModeChange?.(false);
    };

    const handleCombinedModeToggle = (enabled: boolean) => {
      if (enabled) {
        onContentTypeChange?.('ebook');
      }
      onCombinedModeChange?.(enabled);
    };

    const handleQueryTargetSelect = (targetKey: string) => {
      const nextTarget = queryTargets.find((target) => target.key === targetKey);
      const nextField = nextTarget?.field;
      const shouldOpenSelect =
        nextField?.type === 'SelectSearchField' || nextField?.type === 'DynamicSelectSearchField';

      onQueryTargetChange?.(targetKey);
      setIsSelectOpen(shouldOpenSelect);
      setIsAutocompleteOpen(false);
      resetAutocomplete();
      if (shouldOpenSelect) {
        closeOptions();
      }
    };

    const handleKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
      if (e.key === 'Enter') {
        if (disabled) {
          e.preventDefault();
          return;
        }
        if (canShowMatches && !hasSelectedSuggestion) {
          e.preventDefault();
          setIsAutocompleteOpen(true);
          return;
        }
        onSubmit();
        e.currentTarget.blur();
      }
    };

    const effectivePlaceholder = getDefaultPlaceholder(
      contentType,
      activeTarget,
      placeholder,
      combinedSelectionActive,
    );
    const effectiveInputAriaLabel = activeTarget
      ? `${inputAriaLabel}: ${activeTarget.label}`
      : inputAriaLabel;

    const selectDropdownOpen = isSelectField && isSelectOpen && selectOptions.length > 0;
    const autocompleteDropdownOpen =
      Boolean(autocompleteEndpoint) &&
      isAutocompleteOpen &&
      textInputValue.trim().length >= autocompleteMinQueryLength;

    // Smoothly animate the suggestions panel height when loading resolves into options
    // (and as option counts change) instead of letting the panel jump down abruptly.
    useLayoutEffect(() => {
      const panel = autocompletePanelRef.current;
      const content = autocompleteContentRef.current;
      if (!panel || !content) {
        autocompletePanelHeightRef.current = null;
        return undefined;
      }
      const nextHeight = content.getBoundingClientRect().height;
      const previousHeight = autocompletePanelHeightRef.current;
      autocompletePanelHeightRef.current = nextHeight;
      if (
        previousHeight === null ||
        Math.abs(previousHeight - nextHeight) < 1 ||
        prefersReducedMotion()
      ) {
        panel.style.height = '';
        panel.style.transition = '';
        return undefined;
      }
      panel.style.transition = 'none';
      panel.style.height = `${previousHeight}px`;
      panel.getBoundingClientRect();
      panel.style.transition = 'height 240ms cubic-bezier(0.22, 1, 0.36, 1)';
      panel.style.height = `${nextHeight}px`;
      let finished = false;
      const finish = () => {
        if (finished) {
          return;
        }
        finished = true;
        panel.style.transition = '';
        panel.style.height = '';
      };
      const onTransitionEnd = (event: TransitionEvent) => {
        if (event.target === panel && event.propertyName === 'height') {
          finish();
        }
      };
      const timer = window.setTimeout(finish, 300);
      panel.addEventListener('transitionend', onTransitionEnd);
      return () => {
        window.clearTimeout(timer);
        panel.removeEventListener('transitionend', onTransitionEnd);
        if (!finished) {
          panel.style.transition = '';
          panel.style.height = '';
        }
      };
      // oxlint-disable-next-line react/exhaustive-effect-dependencies
    }, [autocompleteDropdownOpen, autocompleteRequestState, isAutocompleteLoading]);
    const canShowMatches = Boolean(
      isAutocompleteMatchField &&
      autocompleteEndpoint &&
      normalizedAutocompleteQuery.length >= autocompleteMinQueryLength,
    );
    const submitSearch = useLatestCallback(() => {
      // A raw series/author name is ambiguous: open the collapsible matches panel instead
      // of searching it by name. Selecting a suggestion (which carries its id) or using
      // "Search by name anyway" submits normally.
      if (canShowMatches && !hasSelectedSuggestion) {
        setIsAutocompleteOpen(true);
        return;
      }
      onSubmit();
    });
    const submitMatchesByName = useLatestCallback(() => {
      setIsAutocompleteOpen(false);
      window.setTimeout(() => submitLatest(), 0);
    });
    const wrapperClasses = [
      'relative flex items-center rounded-full border transition-none',
      isSearchFocused ? 'border-sky-500! ring-2 ring-sky-500/50' : '',
      className,
    ]
      .filter(Boolean)
      .join(' ')
      .trim();
    const controlsClasses = ['flex items-center gap-1 pr-2 shrink-0', controlsClassName]
      .filter(Boolean)
      .join(' ')
      .trim();

    const renderActiveInput = () => {
      if (!activeQueryField || activeQueryField.type === 'TextSearchField') {
        const inputName = activeQueryField ? `${activeQueryField.key}-search` : 'search-input';
        return (
          <input
            type="search"
            name={inputName}
            placeholder={effectivePlaceholder}
            aria-label={effectiveInputAriaLabel}
            disabled={disabled}
            autoComplete={autoComplete}
            enterKeyHint={enterKeyHint}
            className={[
              searchInputClass,
              'search-input',
              disabled ? 'opacity-60 cursor-not-allowed' : '',
              inputClassName,
            ]
              .filter(Boolean)
              .join(' ')}
            style={{ color: 'var(--text)' }}
            value={textInputValue}
            onChange={(e) => {
              const nextValue = e.target.value;
              if (autocompleteEndpoint) {
                setAutocompleteDraftValue(nextValue);
                setIsAutocompleteOpen(nextValue.trim().length >= autocompleteMinQueryLength);
                setIsSelectOpen(false);
                onChange(nextValue);
                return;
              }
              onChange(nextValue);
            }}
            onFocus={(e) => {
              setIsSearchFocused(true);
              rememberSearchFocusScroll();
              if (hasSelectedSuggestion) {
                // Make the picked label easy to replace: typing immediately starts a new
                // series instead of appending to (or locking onto) the selected name.
                e.currentTarget.select();
              }
              if (
                autocompleteEndpoint &&
                textInputValue.trim().length >= autocompleteMinQueryLength
              ) {
                setIsAutocompleteOpen(true);
              }
            }}
            onBlur={() => {
              setIsSearchFocused(false);
              restoreSearchFocusScroll();
            }}
            onKeyDown={handleKeyDown}
            ref={inputRef}
          />
        );
      }

      switch (activeQueryField.type) {
        case 'NumberSearchField':
          return (
            <input
              type="number"
              name={`${activeQueryField.key}-search`}
              placeholder={effectivePlaceholder}
              aria-label={effectiveInputAriaLabel}
              disabled={disabled}
              enterKeyHint={enterKeyHint}
              min={activeQueryField.min}
              max={activeQueryField.max}
              step={activeQueryField.step}
              className={[
                searchInputClass,
                disabled ? 'opacity-60 cursor-not-allowed' : '',
                inputClassName,
              ]
                .filter(Boolean)
                .join(' ')}
              style={{ color: 'var(--text)' }}
              value={typeof value === 'number' || typeof value === 'string' ? value : ''}
              onChange={(e) => {
                const raw = e.target.value;
                if (!raw) {
                  onChange('');
                  return;
                }
                const nextValue = Number.parseInt(raw, 10);
                if (!Number.isNaN(nextValue)) {
                  onChange(nextValue);
                }
              }}
              onFocus={() => {
                setIsSearchFocused(true);
                rememberSearchFocusScroll();
              }}
              onBlur={() => {
                setIsSearchFocused(false);
                restoreSearchFocusScroll();
              }}
              onKeyDown={handleKeyDown}
              ref={inputRef}
            />
          );

        case 'SelectSearchField':
        case 'DynamicSelectSearchField': {
          const currentValue = typeof value === 'string' ? value : String(value ?? '');
          const selectedOption = selectOptions.find((o) => o.value === currentValue);
          let selectTriggerContent = (
            <span className="truncate opacity-50">{effectivePlaceholder}</span>
          );
          if (isDynamicLoading) {
            selectTriggerContent = <span className="truncate opacity-50">Loading…</span>;
          } else if (selectedOption) {
            selectTriggerContent = <span className="truncate">{selectedOption.label}</span>;
          }
          return (
            <button
              ref={selectTriggerRef}
              type="button"
              onClick={() => {
                if (!disabled && !isDynamicLoading) {
                  setIsSelectOpen((prev) => !prev);
                  setIsAutocompleteOpen(false);
                }
              }}
              disabled={disabled}
              className={[
                'w-full text-left py-3 flex items-center gap-2',
                showQueryTargetSelector ? 'pl-3' : 'pl-4',
                'pr-2',
                disabled ? 'opacity-60 cursor-not-allowed' : 'cursor-pointer',
              ]
                .filter(Boolean)
                .join(' ')}
              style={{ color: 'var(--text)' }}
              aria-haspopup="listbox"
              aria-expanded={isSelectOpen}
            >
              {selectTriggerContent}
              <svg
                className={`h-3.5 w-3.5 shrink-0 opacity-40 transition-transform duration-200 ${isSelectOpen ? 'rotate-180' : ''}`}
                fill="none"
                stroke="currentColor"
                viewBox="0 0 24 24"
                strokeWidth="2"
                aria-hidden="true"
              >
                <path strokeLinecap="round" strokeLinejoin="round" d="m19.5 8.25-7.5 7.5-7.5-7.5" />
              </svg>
            </button>
          );
        }

        case 'CheckboxSearchField':
          return (
            <label className="flex min-w-0 items-center gap-3 px-4 py-3">
              <input
                type="checkbox"
                checked={Boolean(value)}
                onChange={(e) => onChange(e.target.checked)}
                aria-label={activeQueryField.label}
                className="h-4 w-4 rounded-sm border-(--border-muted) text-(--selection-bg) focus:ring-(--accent-soft-border)"
              />
              <span className="truncate text-sm" style={{ color: 'var(--text)' }}>
                {activeQueryField.label}
              </span>
            </label>
          );

        default:
          return null;
      }
    };

    let selectorContentTypeLabel = 'audiobooks';
    let selectorIcon = <AudiobookIcon />;
    if (combinedSelectionActive) {
      selectorContentTypeLabel = 'books and audiobooks';
      selectorIcon = <BothIcon />;
    } else if (contentType === 'ebook') {
      selectorContentTypeLabel = 'books';
      selectorIcon = <BookIcon />;
    }

    const activeOptionClasses =
      searchMode === 'direct'
        ? 'border-(--sky-selection-bg) bg-(--sky-selection-bg) text-(--sky-selection-fg)'
        : 'border-(--selection-bg) bg-(--selection-bg) text-(--selection-fg)';
    const selectedOptionClass =
      searchMode === 'direct'
        ? 'dropdown-option-selected dropdown-option-selected-sky'
        : 'dropdown-option-selected';
    const optionClasses = (isActive: boolean) =>
      `flex min-w-0 cursor-pointer items-center gap-2 rounded-lg border px-3 py-2 text-sm font-medium transition-none ${
        isActive ? activeOptionClasses : 'hover-surface border-(--border-muted) text-(--text)'
      } ${layoutClasses.option}`;

    const providerOptions = useMemo(
      () =>
        (metadataProviders ?? [])
          .filter((provider) => provider.enabled)
          .map((provider) => {
            const details: string[] = [];
            if (!provider.available) details.push('Not configured');
            if (provider.requires_auth) details.push('API key required');
            return {
              value: provider.name,
              label: provider.display_name,
              description: details.length > 0 ? details.join(' • ') : undefined,
              disabled: !provider.available,
            };
          }),
      [metadataProviders],
    );

    let metadataProviderLabel = 'Book Metadata Provider';
    if (combinedMode) {
      metadataProviderLabel = 'Combined Metadata Provider';
    } else if (contentType === 'audiobook') {
      metadataProviderLabel = 'Audiobook Metadata Provider';
    }

    const activeProviderOption = providerOptions.find(
      (provider) => provider.value === (activeMetadataProvider ?? ''),
    );
    let searchSettingsSummary = 'Direct';
    if (searchMode === 'universal') {
      const providerLabel = activeProviderOption?.label ?? activeMetadataProvider ?? null;
      searchSettingsSummary = providerLabel ? `Universal · ${providerLabel}` : 'Universal';
    }

    const contentTypeGroup = showContentTypeSelector ? (
      <div className={layoutClasses.group}>
        <OptionsGroupHeader label="Content" />
        <div className={layoutClasses.options}>
          {CONTENT_TYPE_OPTIONS.map(({ type, label, Icon }) => {
            const isActive = contentType === type || combinedSelectionActive;
            return (
              <button
                type="button"
                key={type}
                onClick={() => handleContentTypeSelect(type)}
                aria-pressed={isActive}
                className={optionClasses(isActive)}
              >
                <span className="flex w-4 justify-center">
                  {isActive ? <CheckIcon /> : <Icon />}
                </span>
                <span>{label}</span>
              </button>
            );
          })}
        </div>
        {combinedToggleAvailable && (
          <div className="flex items-center gap-3 px-1 py-1 text-sm font-medium">
            Combined
            <ToggleSwitch
              checked={combinedSelectionActive}
              onChange={handleCombinedModeToggle}
              disabled={combinedSelectorLocked}
              color="emerald"
              ariaLabel="Combined search"
            />
          </div>
        )}
      </div>
    ) : null;

    const searchByGroup =
      queryTargets.length > 1 ? (
        <div className={layoutClasses.group}>
          <OptionsGroupHeader label="Search by" />
          <div className={layoutClasses.options}>
            {queryTargets.map((target) => {
              const isActive = target.key === activeTarget?.key;
              return (
                <button
                  type="button"
                  key={target.key}
                  onClick={() => handleQueryTargetSelect(target.key)}
                  title={target.description || target.label}
                  aria-label={target.label}
                  aria-pressed={isActive}
                  className={optionClasses(isActive)}
                >
                  {isActive && <CheckIcon />}
                  <span className="block truncate">{target.label}</span>
                </button>
              );
            })}
          </div>
        </div>
      ) : null;

    const filtersGroup =
      searchMode === 'direct' && filtersContent ? (
        <div className={`${layoutClasses.group} @container`}>
          <OptionsGroupHeader label="Filters" />
          {filtersContent}
        </div>
      ) : null;

    const searchSettingsRow = showSearchSettingsSection ? (
      <button
        type="button"
        onClick={() => setIsSearchSettingsExpanded((prev) => !prev)}
        aria-expanded={isSearchSettingsExpanded}
        className="hover-surface flex min-h-11 w-full min-w-0 cursor-pointer items-center gap-1.5 rounded-lg px-2 text-left text-sm font-medium sm:min-h-9"
        style={{ color: 'var(--text)' }}
      >
        <AdvancedSettingsIcon />
        <span className="shrink-0 whitespace-nowrap">Advanced</span>
        <span className="min-w-0 flex-1 truncate text-right text-[11px] font-normal opacity-60">
          {searchSettingsSummary}
        </span>
        <svg
          className={`h-3 w-3 shrink-0 opacity-50 transition-transform duration-200 ${
            isSearchSettingsExpanded ? 'rotate-180' : ''
          }`}
          fill="none"
          viewBox="0 0 24 24"
          strokeWidth="2.5"
          stroke="currentColor"
          aria-hidden="true"
        >
          <path strokeLinecap="round" strokeLinejoin="round" d="m19.5 8.25-7.5 7.5-7.5-7.5" />
        </svg>
      </button>
    ) : null;

    // Advanced settings groups. Built whenever the section exists so the phone sheet
    // can animate them open/closed; desktop only mounts them while expanded.
    const searchSettingsSectionsBody = showSearchSettingsSection ? (
      <>
        <div className={layoutClasses.group}>
          <OptionsGroupHeader label="Search mode" />
          <div className={layoutClasses.options}>
            {SEARCH_MODE_OPTIONS.map(({ value: mode, label, description }) => {
              const isActive = searchMode === mode;
              return (
                <button
                  type="button"
                  key={mode}
                  onClick={() => {
                    if (!isActive) onSearchModeChange?.(mode);
                  }}
                  title={description}
                  aria-pressed={isActive}
                  className={optionClasses(isActive)}
                >
                  {isActive && <CheckIcon />}
                  <span className="block truncate">{label}</span>
                </button>
              );
            })}
          </div>
        </div>

        {searchMode === 'universal' && providerOptions.length > 0 && (
          <div className={layoutClasses.group}>
            <OptionsGroupHeader label={metadataProviderLabel} />
            <div className={layoutClasses.options}>
              {providerOptions.map((provider) => {
                const isActive = (activeMetadataProvider ?? '') === provider.value;
                return (
                  <button
                    type="button"
                    key={provider.value}
                    onClick={() => {
                      if (!isActive) onMetadataProviderChange?.(provider.value);
                    }}
                    disabled={provider.disabled}
                    title={provider.description ?? provider.label}
                    aria-pressed={isActive}
                    className={optionClasses(isActive)}
                    style={provider.disabled ? { cursor: 'not-allowed', opacity: 0.5 } : undefined}
                  >
                    {isActive && <CheckIcon />}
                    <span className="block truncate">{provider.label}</span>
                  </button>
                );
              })}
            </div>
          </div>
        )}
      </>
    ) : null;
    const searchSettingsSections = showSearchSettingsSection ? (
      <div className={`sheet-advanced-panel ${isSearchSettingsExpanded ? 'is-open' : ''}`}>
        <div className="sheet-advanced-panel-inner">
          <div className="pt-1.5">{searchSettingsSectionsBody}</div>
        </div>
      </div>
    ) : null;

    const optionsSectionsLead = (
      <>
        {contentTypeGroup}
        {searchByGroup}
        {filtersGroup}
      </>
    );

    // Desktop results popover: Advanced mounts its groups only while expanded (the
    // approved PR layout). Disclosure keeps the Advanced row in place under the finger.
    const stackedOptionsSections = (
      <>
        {optionsSectionsLead}
        {showSearchSettingsSection && (
          <div>
            <div className="py-1">{searchSettingsRow}</div>
            {searchSettingsSections}
          </div>
        )}
      </>
    );

    // Phone sheet: the same groups, but the Advanced content stays mounted inside a
    // collapsible grid so opening/closing it animates height + fade smoothly.
    const sheetOptionsSections = (
      <>
        {optionsSectionsLead}
        {showSearchSettingsSection && (
          <div>
            <div className="py-1">{searchSettingsRow}</div>
            <div className={`sheet-advanced-panel ${isSearchSettingsExpanded ? 'is-open' : ''}`}>
              <div className="sheet-advanced-panel-inner">
                <div className="pt-1.5">{searchSettingsSectionsBody}</div>
              </div>
            </div>
          </div>
        )}
      </>
    );

    // Inline menu: Content + Search by share one context row on wide screens; Search by
    // takes the remaining width and wraps its own chips, so changing provider (which
    // changes the number of targets) never makes the group jump to another row. The
    // filters and settings blocks always take their own full-width rows below.
    const inlineOptionsPanel = (
      <div id={optionsPanelId} ref={optionsPanelRef} className={layoutClasses.panel}>
        {(contentTypeGroup || searchByGroup) && (
          <div className="flex w-full min-w-0 flex-col gap-3 sm:flex-row sm:items-start sm:gap-8">
            {contentTypeGroup}
            {searchByGroup && <div className="min-w-0 flex-1">{searchByGroup}</div>}
          </div>
        )}
        {filtersGroup && <div className="w-full min-w-0 sm:basis-full">{filtersGroup}</div>}
        {showSearchSettingsSection && (
          <div className="flex w-full min-w-0 flex-col sm:basis-full">
            {searchSettingsRow}
            {searchSettingsSections}
          </div>
        )}
      </div>
    );

    const dynamicOptionsSession = dynamicEndpoint ? (
      <SearchBarDynamicOptionsSession
        key={dynamicEndpoint}
        dynamicEndpoint={dynamicEndpoint}
        onResolved={(options) => {
          setDynamicOptionsState({
            endpoint: dynamicEndpoint,
            options,
          });
        }}
      />
    ) : null;
    const autocompleteSession =
      autocompleteEndpoint && autocompleteRequestKey ? (
        <SearchBarAutocompleteSession
          key={autocompleteRequestKey}
          autocompleteEndpoint={autocompleteEndpoint}
          query={textInputValue}
          minQueryLength={autocompleteMinQueryLength}
          onLoading={(requestKey) => {
            setAutocompleteRequestState({
              requestKey,
              options: EMPTY_AUTOCOMPLETE_OPTIONS,
              isLoading: true,
            });
          }}
          onResolved={(requestKey, options) => {
            setAutocompleteRequestState({
              requestKey,
              options,
              isLoading: false,
            });
          }}
        />
      ) : null;

    return (
      <>
        {autocompleteSession}
        {dynamicOptionsSession}
        <div
          className={wrapperClasses}
          style={{
            background: disabled ? 'var(--bg)' : 'var(--bg-soft)',
            borderColor: 'var(--border-muted)',
          }}
        >
          {showQueryTargetSelector && (
            <div className="relative flex shrink-0 self-stretch" ref={selectorRef}>
              <button
                type="button"
                onClick={(event) => {
                  // Explicitly focus the trigger so the sheet's focus trap returns focus
                  // here on close (iOS Safari does not focus buttons on tap).
                  event.currentTarget.focus();
                  if (isOptionsOpen) {
                    closeOptions();
                  } else {
                    setIsOptionsOpen(true);
                  }
                  setIsSelectOpen(false);
                  setIsAutocompleteOpen(false);
                }}
                className="hover-action flex cursor-pointer items-center gap-1.5 rounded-l-full pr-2 pl-5 transition-colors"
                style={{ color: 'var(--text)' }}
                aria-label={`Searching ${selectorContentTypeLabel} by ${activeTarget?.label ?? 'general'}. ${isMobileViewport ? 'Tap' : 'Click'} to change.`}
                aria-expanded={isOptionsOpen}
                aria-controls={optionsPanelId}
                aria-haspopup={isPopover || isMobileViewport ? 'dialog' : undefined}
              >
                {selectorIcon}
                {showActiveTargetLabel && (
                  <span className="hidden max-w-24 truncate text-sm font-medium sm:inline">
                    {activeTarget?.label}
                  </span>
                )}
                <svg
                  className={`h-3 w-3 opacity-50 transition-transform duration-200 ${isOptionsOpen ? 'rotate-180' : ''}`}
                  fill="none"
                  stroke="currentColor"
                  viewBox="0 0 24 24"
                  strokeWidth="2.5"
                  aria-hidden="true"
                >
                  <path
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    d="m19.5 8.25-7.5 7.5-7.5-7.5"
                  />
                </svg>
              </button>
              <div
                className="absolute top-1/2 right-0 h-6 w-px -translate-y-1/2"
                style={{ background: 'var(--border-muted)' }}
              />

              {isPopover && isOptionsOpen && !isMobileViewport && (
                <div
                  id={optionsPanelId}
                  ref={optionsPanelRef}
                  role="dialog"
                  aria-label="Search context"
                  className="dropdown-panel-enter absolute top-full left-0 z-50 mt-2 flex max-h-[min(38rem,calc(100vh-8rem))] w-[min(20rem,calc(100vw-2rem))] flex-col overflow-hidden rounded-xl border border-(--border-muted) bg-(--panel-bg) shadow-2xl"
                  style={popoverMaxHeight !== null ? { maxHeight: popoverMaxHeight } : undefined}
                >
                  <div ref={optionsBodyRef} className="min-h-0 flex-1 overflow-y-auto p-3">
                    <div className={layoutClasses.panel}>{stackedOptionsSections}</div>
                  </div>
                </div>
              )}
            </div>
          )}

          <div className="min-w-0 flex-1">{renderActiveInput()}</div>

          <div className={controlsClasses}>
            {isAutocompleteMatchField && autocompleteEndpoint && (
              <button
                ref={seriesToggleRef}
                type="button"
                onClick={() => {
                  if (!canShowMatches) {
                    return;
                  }
                  if (isAutocompleteOpen) {
                    setIsAutocompleteOpen(false);
                    return;
                  }
                  setIsSelectOpen(false);
                  // Toggle the matches without summoning the keyboard: blur an already
                  // focused input instead of focusing/selecting it.
                  if (document.activeElement === inputRef.current) {
                    inputRef.current?.blur();
                  }
                  setIsAutocompleteOpen(true);
                }}
                disabled={disabled || !canShowMatches}
                className="hover-action flex h-9 w-9 shrink-0 items-center justify-center rounded-full transition-none disabled:cursor-not-allowed disabled:opacity-40"
                style={{ color: 'var(--text)' }}
                aria-label={
                  isAutocompleteOpen
                    ? `Hide ${isAuthorField ? 'author' : 'series'} matches`
                    : `Show ${isAuthorField ? 'author' : 'series'} matches`
                }
                aria-haspopup="listbox"
                aria-expanded={isAutocompleteOpen}
                title={
                  canShowMatches
                    ? `Toggle ${isAuthorField ? 'author' : 'series'} matches`
                    : `Type to search ${isAuthorField ? 'authors' : 'series'}`
                }
              >
                <svg
                  className={`h-4 w-4 transition-transform duration-200 ${isAutocompleteOpen ? 'rotate-180' : ''}`}
                  fill="none"
                  stroke="currentColor"
                  viewBox="0 0 24 24"
                  strokeWidth="2"
                  aria-hidden="true"
                >
                  <path
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    d="m19.5 8.25-7.5 7.5-7.5-7.5"
                  />
                </svg>
              </button>
            )}
            {hasSearchQuery && (
              <button
                type="button"
                onClick={handleClearSearch}
                className="hover-action flex items-center justify-center rounded-full p-2 transition-colors"
                aria-label={clearButtonLabel}
                title={clearButtonTitle}
              >
                <svg
                  xmlns="http://www.w3.org/2000/svg"
                  fill="none"
                  viewBox="0 0 24 24"
                  strokeWidth="1.5"
                  stroke="currentColor"
                  className="h-5 w-5"
                  style={{ color: 'var(--text)' }}
                  aria-hidden="true"
                >
                  <path strokeLinecap="round" strokeLinejoin="round" d="M6 18 18 6M6 6l12 12" />
                </svg>
              </button>
            )}
            <button
              ref={buttonRef}
              type="button"
              onClick={submitSearch}
              className={`search-bar-button my-2 flex items-center justify-center rounded-full p-2 text-white transition-none disabled:cursor-not-allowed disabled:opacity-60 ${
                searchMode === 'universal'
                  ? 'press-primary-emerald bg-emerald-600'
                  : 'press-primary-sky bg-sky-700'
              }`}
              aria-label={searchButtonLabel}
              title={searchButtonTitle}
              disabled={isLoading}
            >
              {!isLoading && (
                <svg
                  className="search-bar-icon h-5 w-5"
                  xmlns="http://www.w3.org/2000/svg"
                  fill="none"
                  viewBox="0 0 24 24"
                  strokeWidth="2"
                  stroke="currentColor"
                  aria-hidden="true"
                >
                  <path
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    d="m21 21-5.197-5.197m0 0A7.5 7.5 0 1 0 5.196 5.196a7.5 7.5 0 0 0 10.607 10.607Z"
                  />
                </svg>
              )}
              {isLoading && (
                <div className="spinner search-bar-spinner h-5 w-5 border-2 border-white border-t-transparent" />
              )}
            </button>
          </div>

          {selectDropdownOpen && (
            <div
              ref={selectPanelRef}
              className="dropdown-panel-enter absolute top-full right-0 left-0 z-50 mt-2 overflow-hidden rounded-xl border shadow-lg sm:mt-1"
              style={{ background: 'var(--panel-bg)', borderColor: 'var(--border-muted)' }}
              role="listbox"
              aria-label={effectiveInputAriaLabel}
            >
              <div className="max-h-[60dvh] overflow-y-auto p-1 sm:max-h-64">
                {selectOptions.map((option, index) => {
                  const currentValue = typeof value === 'string' ? value : String(value ?? '');
                  const isSelected = option.value === currentValue;
                  const showGroupHeader =
                    option.group != null &&
                    (index === 0 || option.group !== selectOptions[index - 1]?.group);
                  return (
                    <div key={option.value}>
                      {showGroupHeader && (
                        <div className="px-3 pt-2 pb-1 text-xs font-semibold tracking-wider uppercase opacity-70 select-none">
                          {option.group}
                        </div>
                      )}
                      <button
                        type="button"
                        role="option"
                        aria-selected={isSelected}
                        onClick={() => {
                          onChange(option.value, option.label);
                          setIsSelectOpen(false);
                          setTimeout(() => submitLatest(), 0);
                        }}
                        className={`flex min-h-10 w-full items-center gap-3 rounded-lg px-3 py-2 text-left text-sm transition-none md:min-h-0 md:py-2 ${
                          isSelected ? selectedOptionClass : 'hover-surface text-(--text)'
                        }`}
                      >
                        <span className={`flex-1 truncate ${isSelected ? 'font-medium' : ''}`}>
                          {option.label}
                        </span>
                        {isSelected && (
                          <span className="dropdown-option-check" aria-hidden="true">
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
            </div>
          )}

          {autocompleteDropdownOpen && (
            <div
              ref={autocompletePanelRef}
              className="dropdown-panel-enter absolute top-full right-0 left-0 z-50 mt-2 overflow-hidden rounded-xl border shadow-lg sm:mt-1"
              style={{ background: 'var(--panel-bg)', borderColor: 'var(--border-muted)' }}
              role="listbox"
              aria-label={`${effectiveInputAriaLabel} suggestions`}
            >
              <div
                ref={autocompleteContentRef}
                className="max-h-80 overflow-y-auto p-1 sm:max-h-[min(75dvh,40rem)]"
              >
                {isAutocompleteMatchField && (
                  <div className="px-3 pt-2 pb-1 text-xs font-semibold tracking-wider uppercase opacity-70 select-none">
                    {isAuthorField ? 'Matching authors' : 'Matching series'}
                  </div>
                )}
                {isAutocompleteLoading && (
                  <div className="px-3 py-3 text-sm opacity-70" style={{ color: 'var(--text)' }}>
                    Searching…
                  </div>
                )}

                {!isAutocompleteLoading && autocompleteOptions.length === 0 && (
                  <div className="px-3 py-3 text-sm opacity-70" style={{ color: 'var(--text)' }}>
                    {autocompleteEmptyMessage}
                  </div>
                )}

                {!isAutocompleteLoading &&
                  autocompleteOptions.map((option) => {
                    const currentValue = typeof value === 'string' ? value : String(value ?? '');
                    const isSelected =
                      option.value === currentValue ||
                      (Boolean(valueLabel) && option.label === valueLabel);

                    return (
                      <button
                        type="button"
                        key={option.value}
                        role="option"
                        aria-selected={isSelected}
                        onClick={() => {
                          setAutocompleteSelection(option.value, option.label);
                          onChange(option.value, option.label);
                          setIsAutocompleteOpen(false);
                          setTimeout(() => submitLatest(), 0);
                        }}
                        className={`flex min-h-10 w-full items-center gap-3 rounded-lg px-3 py-2 text-left text-sm transition-none md:min-h-0 md:py-2 ${
                          isSelected ? selectedOptionClass : 'hover-surface text-(--text)'
                        }`}
                      >
                        <span className="min-w-0 flex-1">
                          <div className="truncate font-medium">{option.label}</div>
                          {option.description && (
                            <div className="mt-0.5 truncate text-xs opacity-70">
                              {option.description}
                            </div>
                          )}
                        </span>
                        {isSelected && (
                          <span className="dropdown-option-check" aria-hidden="true">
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
                    );
                  })}
                {isAutocompleteMatchField &&
                  !isAutocompleteLoading &&
                  !hasSelectedSuggestion &&
                  normalizedAutocompleteQuery.length >= autocompleteMinQueryLength && (
                    <button
                      type="button"
                      onClick={submitMatchesByName}
                      className="hover-surface mt-1 flex min-h-10 w-full items-center rounded-lg px-3 py-2 text-left text-xs opacity-80 transition-none"
                      style={{ color: 'var(--text)' }}
                    >
                      Search “{normalizedAutocompleteQuery}” by name anyway
                    </button>
                  )}
              </div>
            </div>
          )}
        </div>

        {showQueryTargetSelector &&
          !isPopover &&
          isOptionsOpen &&
          !isMobileViewport &&
          inlineOptionsPanel}

        {showQueryTargetSelector && isMobileViewport && isOptionsOpen && (
          <SearchOptionsSheet
            ref={searchOptionsSheetRef}
            id={optionsPanelId}
            open
            onClose={finalizeCloseOptions}
            onSwipeUp={
              showSearchSettingsSection && !isSearchSettingsExpanded
                ? () => setIsSearchSettingsExpanded(true)
                : undefined
            }
            contentKey={`${searchMode}|${contentType}|${activeMetadataProvider ?? ''}|${combinedSelectionActive ? 'combined' : 'single'}|${queryTargets.map((target) => `${target.key}:${target.label}`).join(',')}`}
          >
            <div className={layoutClasses.panel}>{sheetOptionsSections}</div>
          </SearchOptionsSheet>
        )}
      </>
    );
  },
);
