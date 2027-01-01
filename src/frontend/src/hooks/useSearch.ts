import { useState, useCallback, useRef } from 'react';
import { useNavigate } from 'react-router-dom';

import { DEFAULT_SUPPORTED_FORMATS } from '../data/languages';
import { searchBooks, searchMetadata, AuthenticationError } from '../services/api';
import type { Book, AppConfig, AdvancedFilterState, ContentType, SearchMode } from '../types';
import { preloadCovers } from '../utils/coverCache';
import { LANGUAGE_OPTION_DEFAULT } from '../utils/languageFilters';
import { describeSearchFailure } from '../utils/searchFailureMessage';

const DEFAULT_FORMAT_SELECTION = DEFAULT_SUPPORTED_FORMATS;
const RESULT_COVER_PRELOAD_BATCH = 12;
const RESULT_COVER_PRELOAD_BUDGET_MS = 1000;
const RESULT_COVER_BACKGROUND_BUDGET_MS = 2500;

/**
 * Preload the first visible batch before painting the results grid so above-the-fold
 * posters do not arrive late, then sweep the rest in the background. This bounds the
 * wait on a stalled cover instead of blocking the whole result set for several seconds.
 */
const preloadResultCovers = async (books: Book[]): Promise<void> => {
  const urls = [
    ...new Set(books.map((book) => book.preview).filter((url): url is string => Boolean(url))),
  ];
  if (urls.length === 0) {
    return;
  }
  const rest = urls.slice(RESULT_COVER_PRELOAD_BATCH);
  if (rest.length > 0) {
    void preloadCovers(rest, RESULT_COVER_BACKGROUND_BUDGET_MS);
  }
  await preloadCovers(urls.slice(0, RESULT_COVER_PRELOAD_BATCH), RESULT_COVER_PRELOAD_BUDGET_MS);
};

interface UseSearchOptions {
  showToast: (message: string, type: 'info' | 'success' | 'error') => void;
  setIsAuthenticated: (value: boolean) => void;
  authRequired: boolean;
  onSearchReset?: () => void;
  contentType?: ContentType;
}

// Search field values for universal mode (provider-specific fields)
export type SearchFieldValues = Record<string, string | number | boolean>;

export interface SearchPaginationState {
  params: {
    query: string;
    sort: string;
    fieldValues: SearchFieldValues;
    providerOverride?: string;
    contentType: ContentType;
  } | null;
  page: number;
}

interface UseSearchReturn {
  books: Book[];
  setBooks: React.Dispatch<React.SetStateAction<Book[]>>;
  extras: Book[];
  setExtras: React.Dispatch<React.SetStateAction<Book[]>>;
  editions: Book[];
  setEditions: React.Dispatch<React.SetStateAction<Book[]>>;
  isSearching: boolean;
  lastSearchQuery: string;
  searchInput: string;
  setSearchInput: (value: string) => void;
  advancedFilters: AdvancedFilterState;
  setAdvancedFilters: React.Dispatch<React.SetStateAction<AdvancedFilterState>>;
  updateAdvancedFilters: (updates: Partial<AdvancedFilterState>) => void;
  handleSearch: (params: {
    query: string;
    config: AppConfig | null;
    fieldValues?: Record<string, string | number | boolean>;
    contentTypeOverride?: ContentType;
    searchMode?: SearchMode;
    providerOverride?: string;
    sort?: string;
    silentFailure?: boolean;
  }) => Promise<boolean>;
  handleResetSearch: (config: AppConfig | null) => void;
  resetSortFilter: () => void;
  reSortByDownloads: () => void;
  // Universal mode search field values
  searchFieldValues: SearchFieldValues;
  setSearchFieldValues: React.Dispatch<React.SetStateAction<SearchFieldValues>>;
  updateSearchFieldValue: (key: string, value: string | number | boolean, label?: string) => void;
  searchFieldLabels: Record<string, string>;
  restoreSearchFields: (values: SearchFieldValues, labels: Record<string, string>) => void;
  // Pagination (universal mode only)
  hasMore: boolean;
  isLoadingMore: boolean;
  loadMore: (config: AppConfig | null, searchMode?: SearchMode) => Promise<void>;
  totalFound: number;
  // Direct mode: total result count from release sources (e.g., "500+" for capped)
  directTotalResults: number | string | null;
  // Source URL and title for the current result set (e.g. Hardcover list page)
  resultsSourceUrl: string | undefined;
  resultsSourceTitle: string | undefined;
  getPaginationState: () => SearchPaginationState;
  restoreResultsState: (snapshot: {
    books: Book[];
    extras?: Book[];
    editions?: Book[];
    hasMore: boolean;
    totalFound: number;
    directTotalResults: number | string | null;
    resultsSourceUrl: string | undefined;
    resultsSourceTitle: string | undefined;
    pagination?: SearchPaginationState;
  }) => void;
}

export function useSearch(options: UseSearchOptions): UseSearchReturn {
  const {
    showToast,
    setIsAuthenticated,
    authRequired,
    onSearchReset,
    contentType = 'ebook',
  } = options;
  const navigate = useNavigate();

  const [books, setBooks] = useState<Book[]>([]);
  const [extras, setExtras] = useState<Book[]>([]);
  const [editions, setEditions] = useState<Book[]>([]);
  const [isSearching, setIsSearching] = useState(false);
  const [lastSearchQuery, setLastSearchQuery] = useState('');
  const [searchInput, setSearchInput] = useState('');
  const [advancedFilters, setAdvancedFilters] = useState({
    isbn: '',
    author: '',
    title: '',
    lang: [LANGUAGE_OPTION_DEFAULT],
    sort: '',
    content: '',
    formats: DEFAULT_FORMAT_SELECTION,
  });

  // Universal mode: provider-specific search field values
  const [searchFieldValues, setSearchFieldValues] = useState<SearchFieldValues>({});
  const [searchFieldLabels, setSearchFieldLabels] = useState<Record<string, string>>({});

  // Pagination state (universal mode only)
  const [currentPage, setCurrentPage] = useState(1);
  const [hasMore, setHasMore] = useState(false);
  const [isLoadingMore, setIsLoadingMore] = useState(false);
  const [totalFound, setTotalFound] = useState(0);
  // Direct mode: total result count from release sources (e.g., Anna's Archive)
  const [directTotalResults, setDirectTotalResults] = useState<number | string | null>(null);
  const [resultsSourceUrl, setResultsSourceUrl] = useState<string | undefined>();
  const [resultsSourceTitle, setResultsSourceTitle] = useState<string | undefined>();

  // Store last search params for loadMore
  const lastSearchParamsRef = useRef<{
    query: string;
    sort: string;
    fieldValues: SearchFieldValues;
    providerOverride?: string;
    contentType: ContentType;
  } | null>(null);
  const searchRequestSeqRef = useRef(0);

  const updateAdvancedFilters = useCallback((updates: Partial<AdvancedFilterState>) => {
    setAdvancedFilters((prev) => ({ ...prev, ...updates }));
  }, []);

  const restoreSearchFields = useCallback(
    (values: SearchFieldValues, labels: Record<string, string>) => {
      setSearchFieldValues(values);
      setSearchFieldLabels(labels);
    },
    [],
  );

  // Sort books by downloads descending (no downloads go to the end)
  const sortBooksByDownloads = useCallback((bookList: Book[]): Book[] => {
    const sorted = bookList.toSorted((a, b) => {
      const aDownloads = a.downloads ?? 0;
      const bDownloads = b.downloads ?? 0;
      // Books with downloads come first, sorted by count descending
      if (aDownloads > 0 && bDownloads === 0) return -1;
      if (aDownloads === 0 && bDownloads > 0) return 1;
      return bDownloads - aDownloads;
    });
    return sorted;
  }, []);

  // Re-sort current books by downloads descending (client-side only, no search)
  const reSortByDownloads = useCallback(() => {
    setBooks((prev) => sortBooksByDownloads(prev));
  }, [sortBooksByDownloads]);

  const updateSearchFieldValue = useCallback(
    (key: string, value: string | number | boolean, label?: string) => {
      setSearchFieldValues((prev) => ({ ...prev, [key]: value }));
      setSearchFieldLabels((prev) => {
        const next = { ...prev };
        if (label !== undefined) {
          if (label) {
            next[key] = label;
          } else {
            delete next[key];
          }
          return next;
        }

        delete next[key];
        return next;
      });
    },
    [],
  );

  const resetSortFilter = useCallback(() => {
    setAdvancedFilters((prev) => ({ ...prev, sort: '' }));
  }, []);

  // Helper to handle authentication and other errors consistently
  const handleSearchError = useCallback(
    (error: unknown, context: string) => {
      if (error instanceof AuthenticationError) {
        setIsAuthenticated(false);
        if (authRequired) {
          void navigate('/login', { replace: true });
        }
        return;
      }

      console.error(`${context}:`, error);
      const message = error instanceof Error ? error.message : context;
      showToast(message, 'error');
    },
    [setIsAuthenticated, authRequired, navigate, showToast],
  );

  const handleSearch = useCallback(
    async ({
      query,
      config,
      fieldValues,
      contentTypeOverride,
      searchMode: searchModeOverride,
      providerOverride,
      sort,
      silentFailure = false,
    }: {
      query: string;
      config: AppConfig | null;
      fieldValues?: Record<string, string | number | boolean>;
      contentTypeOverride?: ContentType;
      searchMode?: SearchMode;
      providerOverride?: string;
      sort?: string;
      silentFailure?: boolean;
    }) => {
      const effectiveContentType = contentTypeOverride ?? contentType;
      const searchMode = (searchModeOverride ?? config?.search_mode) || 'universal';
      const requestSeq = searchRequestSeqRef.current + 1;
      searchRequestSeqRef.current = requestSeq;
      setIsSearching(false);
      setIsLoadingMore(false);

      // In universal mode, check if we have either a query or field values
      if (searchMode === 'universal') {
        const params = new URLSearchParams(query);
        const searchQuery = params.get('query') || '';
        // Use explicitly passed fieldValues if provided, otherwise fall back to state
        const effectiveFieldValues = fieldValues ?? searchFieldValues;
        const hasFieldValues = Object.values(effectiveFieldValues).some(
          (v) => v !== '' && v !== false,
        );
        const sortOrder = params.get('sort') || 'relevance';

        if (!searchQuery && !hasFieldValues) {
          setBooks([]);
          setExtras([]);
          setEditions([]);
          setLastSearchQuery('');
          setHasMore(false);
          setTotalFound(0);
          setDirectTotalResults(null);
          setCurrentPage(1);
          setResultsSourceUrl(undefined);
          setResultsSourceTitle(undefined);
          setIsSearching(false);
          setIsLoadingMore(false);
          lastSearchParamsRef.current = null;
          return true;
        }

        let succeeded = false;
        setIsSearching(true);
        setLastSearchQuery(query);
        // Reset pagination for new search. directTotalResults belongs to direct mode
        // and is never written here, so without clearing it a count from an earlier
        // direct search survives the mode switch and renders over these results.
        setCurrentPage(1);
        setHasMore(false);
        setTotalFound(0);
        setDirectTotalResults(null);

        try {
          const result = await searchMetadata(
            searchQuery,
            40,
            sortOrder,
            effectiveFieldValues,
            1,
            effectiveContentType,
            providerOverride,
          );
          if (requestSeq !== searchRequestSeqRef.current) {
            return true;
          }
          if (result.books.length > 0) {
            await preloadResultCovers(result.books);
            if (requestSeq !== searchRequestSeqRef.current) {
              return true;
            }
            setBooks(result.books);
            setExtras(result.extras ?? []);
            setEditions(result.editions ?? []);
            setHasMore(result.hasMore);
            setTotalFound(result.totalFound);
            setResultsSourceUrl(result.sourceUrl);
            setResultsSourceTitle(result.sourceTitle);
            // Replace URL in search input with list title for display
            if (result.sourceTitle && searchQuery) {
              setSearchInput(result.sourceTitle);
            }
            // Store params for loadMore
            lastSearchParamsRef.current = {
              query: searchQuery,
              sort: sortOrder,
              fieldValues: effectiveFieldValues,
              providerOverride,
              contentType: effectiveContentType,
            };
            succeeded = true;
          } else {
            setBooks([]);
            setExtras([]);
            setEditions([]);
            setHasMore(false);
            setTotalFound(0);
            setResultsSourceUrl(undefined);
            setResultsSourceTitle(undefined);
            if (!silentFailure) {
              showToast('No results found', 'error');
            }
          }
        } catch (error) {
          if (requestSeq !== searchRequestSeqRef.current) {
            return true;
          }
          if (error instanceof AuthenticationError) {
            handleSearchError(error, 'Search failed');
          } else if (!silentFailure) {
            handleSearchError(error, 'Search failed');
          } else {
            console.error('Search failed:', error);
          }
        } finally {
          if (requestSeq === searchRequestSeqRef.current) {
            setIsSearching(false);
          }
        }
        return succeeded;
      }

      // Direct mode: require a query
      if (!query) {
        setBooks([]);
        setExtras([]);
        setEditions([]);
        setLastSearchQuery('');
        setIsSearching(false);
        setIsLoadingMore(false);
        return true;
      }
      let succeeded = false;
      setIsSearching(true);
      setLastSearchQuery(query);

      try {
        const { books: results, totalResults } = await searchBooks(query);
        if (requestSeq !== searchRequestSeqRef.current) {
          return true;
        }

        if (results.length > 0) {
          // When no explicit server-side sort is selected (empty or "downloads"),
          // sort locally by downloads descending so the most popular results
          // appear first.
          const effectiveSort = sort ?? advancedFilters.sort;
          const isDownloadsSort = !effectiveSort || effectiveSort === 'downloads';
          const sorted = isDownloadsSort ? sortBooksByDownloads(results) : results;
          await preloadResultCovers(sorted);
          if (requestSeq !== searchRequestSeqRef.current) {
            return true;
          }
          setBooks(sorted);
          setExtras([]);
          setEditions([]);
          setDirectTotalResults(totalResults);
          succeeded = true;
        } else {
          if (!silentFailure) {
            showToast('No results found', 'error');
          }
          setDirectTotalResults(null);
        }
      } catch (error) {
        if (requestSeq !== searchRequestSeqRef.current) {
          return true;
        }
        if (error instanceof AuthenticationError) {
          handleSearchError(error, 'Search failed');
        } else {
          console.error('Search failed:', error);
          if (!silentFailure) {
            showToast(describeSearchFailure(error), 'error');
          }
        }
      } finally {
        if (requestSeq === searchRequestSeqRef.current) {
          setIsSearching(false);
        }
      }
      return succeeded;
    },
    [
      showToast,
      searchFieldValues,
      handleSearchError,
      contentType,
      advancedFilters,
      sortBooksByDownloads,
    ],
  );

  const handleResetSearch = useCallback(
    (config: AppConfig | null) => {
      searchRequestSeqRef.current += 1;
      setIsSearching(false);
      setIsLoadingMore(false);
      setBooks([]);
      setExtras([]);
      setEditions([]);
      setSearchInput('');
      setLastSearchQuery('');
      onSearchReset?.();

      const resetFormats = config?.supported_formats || DEFAULT_FORMAT_SELECTION;
      setAdvancedFilters({
        isbn: '',
        author: '',
        title: '',
        lang: [LANGUAGE_OPTION_DEFAULT],
        sort: '',
        content: '',
        formats: resetFormats,
      });

      // Reset universal mode search field values
      setSearchFieldValues({});
      setSearchFieldLabels({});

      // Reset pagination
      setCurrentPage(1);
      setHasMore(false);
      setTotalFound(0);
      setDirectTotalResults(null);
      setResultsSourceUrl(undefined);
      setResultsSourceTitle(undefined);
      lastSearchParamsRef.current = null;
    },
    [onSearchReset],
  );

  // Load more results (universal mode pagination)
  const loadMore = useCallback(
    async (config: AppConfig | null, searchModeOverride?: SearchMode) => {
      const searchMode = (searchModeOverride ?? config?.search_mode) || 'universal';
      if (searchMode !== 'universal') return;
      if (!lastSearchParamsRef.current) return;
      if (isLoadingMore || !hasMore) return;
      const requestSeq = searchRequestSeqRef.current + 1;
      searchRequestSeqRef.current = requestSeq;
      setIsSearching(false);
      setIsLoadingMore(false);

      const {
        query,
        sort,
        fieldValues,
        providerOverride,
        contentType: searchContentType,
      } = lastSearchParamsRef.current;
      const nextPage = currentPage + 1;

      setIsLoadingMore(true);

      try {
        const result = await searchMetadata(
          query,
          40,
          sort,
          fieldValues,
          nextPage,
          searchContentType,
          providerOverride,
        );
        if (requestSeq !== searchRequestSeqRef.current) {
          return;
        }
        if (result.books.length > 0) {
          // Appended below the fold: don't hold up Load More on cover decoding; the
          // first visible batch preloads in the background and cards fade in as covers land.
          void preloadResultCovers(result.books);
          setBooks((prev) => [...prev, ...result.books]);
          setHasMore(result.hasMore);
          setCurrentPage(nextPage);
        } else {
          setHasMore(false);
        }
      } catch (error) {
        if (requestSeq !== searchRequestSeqRef.current) {
          return;
        }
        handleSearchError(error, 'Failed to load more results');
      } finally {
        if (requestSeq === searchRequestSeqRef.current) {
          setIsLoadingMore(false);
        }
      }
    },
    [currentPage, hasMore, isLoadingMore, handleSearchError],
  );

  const getPaginationState = useCallback((): SearchPaginationState => {
    const params = lastSearchParamsRef.current;
    return {
      params: params ? { ...params, fieldValues: { ...params.fieldValues } } : null,
      page: currentPage,
    };
  }, [currentPage]);

  const restoreResultsState = useCallback(
    (snapshot: {
      books: Book[];
      extras?: Book[];
      editions?: Book[];
      hasMore: boolean;
      totalFound: number;
      directTotalResults: number | string | null;
      resultsSourceUrl: string | undefined;
      resultsSourceTitle: string | undefined;
      pagination?: SearchPaginationState;
    }) => {
      // Invalidate any in-flight search/loadMore from the temporary author or series query
      // so it cannot overwrite the restored results after the user navigates Back.
      searchRequestSeqRef.current += 1;
      setBooks(snapshot.books);
      setExtras(snapshot.extras ?? []);
      setEditions(snapshot.editions ?? []);
      setHasMore(snapshot.hasMore);
      setCurrentPage(snapshot.pagination?.page ?? 1);
      setTotalFound(snapshot.totalFound);
      setDirectTotalResults(snapshot.directTotalResults);
      setResultsSourceUrl(snapshot.resultsSourceUrl);
      setResultsSourceTitle(snapshot.resultsSourceTitle);
      lastSearchParamsRef.current = snapshot.pagination?.params ?? null;
      setLastSearchQuery(snapshot.pagination?.params?.query ?? '');
      setIsSearching(false);
      setIsLoadingMore(false);
    },
    [],
  );

  return {
    books,
    setBooks,
    extras,
    setExtras,
    editions,
    setEditions,
    isSearching,
    lastSearchQuery,
    searchInput,
    setSearchInput,
    advancedFilters,
    setAdvancedFilters,
    updateAdvancedFilters,
    handleSearch,
    handleResetSearch,
    resetSortFilter,
    reSortByDownloads,
    // Universal mode search field values
    searchFieldValues,
    setSearchFieldValues,
    updateSearchFieldValue,
    searchFieldLabels,
    restoreSearchFields,
    // Pagination (universal mode only)
    hasMore,
    isLoadingMore,
    loadMore,
    totalFound,
    directTotalResults,
    resultsSourceUrl,
    resultsSourceTitle,
    getPaginationState,
    restoreResultsState,
  };
}
