import type { CSSProperties } from 'react';
import { lazy, Suspense, useState, useCallback, useRef, useMemo } from 'react';
import { Navigate, Route, Routes, useLocation } from 'react-router-dom';

import logoDataUrl from './assets/logo-256.webp?inline';
import { AdvancedFilters } from './components/AdvancedFilters';
import { ConfigSetupBanner } from './components/ConfigSetupBanner';
import { Footer } from './components/Footer';
import { Header } from './components/Header';
import { MetadataConfigPrefetch } from './components/MetadataConfigPrefetch';
import { MetadataConfigSession } from './components/MetadataConfigSession';
import { ResultsSection } from './components/ResultsSection';
import { SearchSection } from './components/SearchSection';
import { ToastContainer } from './components/ToastContainer';
import { UrlSearchBootstrapMount } from './components/UrlSearchBootstrapMount';
import { SearchModeProvider } from './contexts/SearchModeContext';
import { useSocket } from './contexts/SocketContext';
import { DEFAULT_LANGUAGES, DEFAULT_SUPPORTED_FORMATS } from './data/languages';
import { useBookTargetDeselectSync } from './hooks/app/useBookTargetDeselectSync';
import { useContentTypePreferences } from './hooks/app/useContentTypePreferences';
import { useShowOnboardingDebug } from './hooks/app/useShowOnboardingDebug';
import { useStatusChangeNotifications } from './hooks/app/useStatusChangeNotifications';
import {
  resolveDefaultModeFromPolicy,
  resolveSourceModeFromPolicy,
} from './hooks/requestPolicyCore';
import { useActivity } from './hooks/useActivity';
import { useAuth } from './hooks/useAuth';
import {
  consumeOverlayBackSentinelForNavigation,
  useBackButtonHandler,
} from './hooks/useBackButton';
import { useDownloadTracking } from './hooks/useDownloadTracking';
import { useIosStandaloneViewport } from './hooks/useIosStandaloneViewport';
import { useLatestCallback } from './hooks/useLatestCallback';
import { useMediaQuery } from './hooks/useMediaQuery';
import { useDependencyEffect, useMountEffect } from './hooks/useMountEffect';
import { useRealtimeStatus } from './hooks/useRealtimeStatus';
import { useRequestPolicy } from './hooks/useRequestPolicy';
import { useRequests } from './hooks/useRequests';
import { useSearch, type SearchPaginationState } from './hooks/useSearch';
import { primeSettingsCache } from './hooks/useSettings';
import { useToast } from './hooks/useToast';
import { useExternalHashChange, useSyncUrlSearchHash, useUrlSearch } from './hooks/useUrlSearch';
import { primeUsersCache } from './hooks/useUsersFetch';
import {
  getMetadataBookInfo,
  getSourceRecordInfo,
  downloadRelease,
  cancelDownload,
  retryDownload,
  getConfig,
  getStatus,
  getAdminUsers,
  getMetadataProviders,
  getMetadataSearchConfig,
  createRequests,
  isApiResponseError,
  updateSelfUser,
  updateAdminUser,
  checkAuth,
  setBookTargetState,
  fetchFieldOptions,
  type DynamicFieldOption,
} from './services/api';
import type {
  Book,
  Release,
  RequestRecord,
  RequestSubmissionResult,
  StatusData,
  AppConfig,
  ContentType,
  ButtonStateInfo,
  RequestPolicyMode,
  CreateRequestPayload,
  ActingAsUserSelection,
  MetadataProviderSummary,
  MetadataSearchConfig,
  MetadataSearchField,
  AdvancedFilterState,
  QueuedDownloadResult,
  QueryTargetOption,
  SearchMode,
} from './types';
import { isMetadataBook } from './types';
import { formatActingAsUserName } from './utils/actingAsUser';
import { buildLoginRedirectPath, getReturnToFromSearch } from './utils/authRedirect';
import { emitBookTargetChange } from './utils/bookTargetEvents';
import { bookSupportsTargets } from './utils/bookTargetLoader';
import { mergeMetadataBookFields } from './utils/bookTransformers';
import { buildSearchQuery } from './utils/buildSearchQuery';
import { isCoverLoaded, preloadCover, preloadDetailsCovers } from './utils/coverCache';
import { wasDownloadQueuedAfterResponseError } from './utils/downloadRecovery';
import { getDynamicOptionGroup } from './utils/dynamicFieldOptions';
import { retryRequestId } from './utils/failedDownloadButton';
import { resolveDefaultLanguageCodes } from './utils/languageFilters';
import {
  getConfiguredMetadataProviderForContentType,
  sameMetadataSearchFields,
} from './utils/metadataProviders';
import { getEffectiveMetadataSort } from './utils/metadataSort';
import { isRecord } from './utils/objectHelpers';
import { policyTrace } from './utils/policyTrace';
import {
  buildQueryTargets,
  findQueryTarget,
  resolveRememberedQueryTarget,
} from './utils/queryTargets';
import { buildReleaseDownloadPayload, type ReleaseDownloadOptions } from './utils/releasePayload';
import { applyRequestNoteToPayload } from './utils/requestConfirmation';
import { buildPendingRequestKeys } from './utils/requestedBooks';
import { bookFromRequestData } from './utils/requestFulfil';
import {
  buildDirectRequestPayload,
  buildReleaseDataFromDirectBook,
  buildMetadataBookRequestData,
  buildReleaseDataFromMetadataRelease,
  getBrowseSource,
  getRequestSuccessMessage,
  toContentType,
} from './utils/requestPayload';
import {
  applyDirectPolicyModeToButtonState,
  applyUniversalPolicyModeToButtonState,
  canRequestBookFromReleaseModal,
  shouldShowRequestsTab,
} from './utils/requestPolicyUi';
import {
  clearSearchByScopes,
  getSearchByPreference,
  getSearchByScopes,
  migrateLegacySearchByScope,
  resolveSearchByScope,
  setSearchByPreference,
  setSearchByScopePreference,
} from './utils/searchByPreference';
import { buildUrlSearchHash } from './utils/urlSearchHash';

// Heavy views are split into their own chunks so the initial search screen loads less
// JavaScript. They still mount on demand with the same props and lifecycle; idle
// prefetching hides the chunk fetch from the first interaction.
const loadDetailsModal = () => import('./components/DetailsModal');
const loadReleaseModal = () => import('./components/ReleaseModal');
const loadRequestConfirmationModal = () => import('./components/RequestConfirmationModal');
const loadOnBehalfConfirmationModal = () => import('./components/OnBehalfConfirmationModal');
const loadOnboardingModal = () => import('./components/OnboardingModal');
const loadSettingsModal = () => import('./components/settings/SettingsModal');
const loadSelfSettingsModal = () => import('./components/settings/SelfSettingsModal');
const loadSeriesGapModal = () => import('./components/activity/SeriesGapModal');
const loadActivitySidebar = () => import('./components/activity/ActivitySidebar');
const loadLoginPage = () => import('./pages/LoginPage');

const DetailsModal = lazy(() =>
  loadDetailsModal().then((module) => ({ default: module.DetailsModal })),
);
const ReleaseModal = lazy(() =>
  loadReleaseModal().then((module) => ({ default: module.ReleaseModal })),
);
const RequestConfirmationModal = lazy(() =>
  loadRequestConfirmationModal().then((module) => ({
    default: module.RequestConfirmationModal,
  })),
);
const OnBehalfConfirmationModal = lazy(() =>
  loadOnBehalfConfirmationModal().then((module) => ({
    default: module.OnBehalfConfirmationModal,
  })),
);
const OnboardingModal = lazy(() =>
  loadOnboardingModal().then((module) => ({ default: module.OnboardingModal })),
);
const SettingsModal = lazy(() =>
  loadSettingsModal().then((module) => ({ default: module.SettingsModal })),
);
const SelfSettingsModal = lazy(() =>
  loadSelfSettingsModal().then((module) => ({ default: module.SelfSettingsModal })),
);
const SeriesGapModal = lazy(() =>
  loadSeriesGapModal().then((module) => ({ default: module.SeriesGapModal })),
);
const ActivitySidebar = lazy(() =>
  loadActivitySidebar().then((module) => ({ default: module.ActivitySidebar })),
);
const LoginPage = lazy(() => loadLoginPage().then((module) => ({ default: module.LoginPage })));

const preloadLazyViews = () => {
  void loadDetailsModal();
  void loadReleaseModal();
  void loadRequestConfirmationModal();
  void loadOnBehalfConfirmationModal();
  void loadOnboardingModal();
  void loadSettingsModal();
  void loadSelfSettingsModal();
  void loadSeriesGapModal();
  void loadActivitySidebar();
};

interface InfoSearchReturn {
  activeTarget: string;
  queryTargetOverride: string | null;
  searchInput: string;
  advancedFilters: AdvancedFilterState;
  activeResultsSort: string;
  genreBrowse: { value: string; label: string; provider?: string } | null;
  searchFieldValues: Record<string, string | number | boolean>;
  searchFieldLabels: Record<string, string>;
  seriesBrowseActive: boolean;
  seriesBrowseFieldKey: string | null;
  results: {
    books: Book[];
    extras?: Book[];
    editions?: Book[];
    hasMore: boolean;
    totalFound: number;
    directTotalResults: number | string | null;
    resultsSourceUrl: string | undefined;
    resultsSourceTitle: string | undefined;
  };
  pagination: SearchPaginationState;
}

// eslint-disable-next-line import/no-unassigned-import -- global app stylesheet is loaded for side effects
import './styles.css';

const ACTIVITY_SIDEBAR_PINNED_STORAGE_KEY = 'activity-sidebar-pinned';
const getInitialPinnedPreference = (): boolean => {
  if (typeof window === 'undefined') {
    return false;
  }

  try {
    const value = window.localStorage.getItem(ACTIVITY_SIDEBAR_PINNED_STORAGE_KEY);
    return value === '1' || value?.toLowerCase() === 'true';
  } catch {
    return false;
  }
};

const POLICY_GUARD_ERROR_CODES = new Set(['policy_requires_request', 'policy_blocked']);
const isPolicyGuardError = (error: unknown): boolean => {
  return (
    isApiResponseError(error) &&
    error.status === 403 &&
    Boolean(error.code && POLICY_GUARD_ERROR_CODES.has(error.code))
  );
};

const asRequestPolicyMode = (value: unknown): RequestPolicyMode | null => {
  return value === 'download' ||
    value === 'request_release' ||
    value === 'request_book' ||
    value === 'blocked'
    ? value
    : null;
};

const getPolicyGuardRequiredMode = (error: unknown): RequestPolicyMode | null => {
  if (!isPolicyGuardError(error) || !isApiResponseError(error)) {
    return null;
  }
  const explicitMode = asRequestPolicyMode(error.requiredMode);
  if (explicitMode) {
    return explicitMode;
  }
  if (error.code === 'policy_blocked') {
    return 'blocked';
  }
  return null;
};

const getErrorMessage = (error: unknown, fallback: string): string => {
  if (error instanceof Error && error.message) {
    return error.message;
  }
  return fallback;
};

const isQueuedDownloadResult = (value: unknown): value is QueuedDownloadResult => {
  if (!isRecord(value)) {
    return false;
  }

  return value.kind === 'download' && value.status === 'queued';
};

const getSubmissionSuccessMessage = (
  results: RequestSubmissionResult[],
  fallback: string,
): string => {
  const queuedDownloads = results.filter(isQueuedDownloadResult);
  if (queuedDownloads.length === 0) {
    return fallback;
  }

  if (queuedDownloads.length === results.length) {
    if (queuedDownloads.length === 1) {
      const title =
        typeof queuedDownloads[0].title === 'string' && queuedDownloads[0].title.trim()
          ? queuedDownloads[0].title.trim()
          : 'Untitled';
      return `Download queued: ${title}`;
    }
    return 'Downloads queued';
  }

  return 'Download queued and request submitted';
};

const CONFIRMED_DOWNLOAD_INTERRUPTED_MESSAGE =
  'Download queued, but the proxy interrupted the response. Status will refresh shortly.';

type CombinedSelectionState = {
  phase: 'ebook' | 'audiobook';
  ebookMode: RequestPolicyMode;
  audiobookMode: RequestPolicyMode;
  stagedEbook?: { book: Book; release: Release };
  stagedAudiobook?: Release;
};

type PendingOnBehalfDownload =
  | {
      type: 'book';
      book: Book;
      actingAsUser: ActingAsUserSelection;
    }
  | {
      type: 'release';
      book: Book;
      release: Release;
      releaseContentType: ContentType;
      actingAsUser: ActingAsUserSelection;
      options?: ReleaseDownloadOptions;
    }
  | {
      type: 'combined';
      book: Book;
      combinedState: CombinedSelectionState;
      actingAsUser: ActingAsUserSelection;
    };

interface AuthenticatedAppBootstrapProps {
  refreshStatus: () => Promise<void>;
  refreshRequestPolicy: (options?: { force?: boolean }) => Promise<unknown>;
  refreshActivitySnapshot: () => Promise<void>;
  loadConfig: (mode?: 'initial' | 'settings-saved') => void | Promise<void>;
}

const AuthenticatedAppBootstrap = ({
  refreshStatus,
  refreshRequestPolicy,
  refreshActivitySnapshot,
  loadConfig,
}: AuthenticatedAppBootstrapProps) => {
  useMountEffect(() => {
    void refreshStatus();
    void refreshRequestPolicy({ force: true });
    void refreshActivitySnapshot();
    void loadConfig('initial');
  });

  return null;
};

const AdminSettingsWarmupMount = () => {
  useMountEffect(() => {
    void primeUsersCache();
    void primeSettingsCache();
  });

  return null;
};

const EMPTY_SEARCH_FIELDS: MetadataSearchField[] = [];

const preloadBookDetailsCovers = (book: Book) =>
  preloadDetailsCovers(
    book.preview,
    (book.similar_books ?? []).map((similar) => similar.cover_url),
  );

/** The application shell: search, results, the release modal, activity and settings. */
function App() {
  const location = useLocation();
  const { toasts, showToast, removeToast } = useToast();
  const { socket } = useSocket();
  useIosStandaloneViewport();

  // Realtime status with WebSocket and polling fallback
  // Socket connection is managed by SocketProvider in main.tsx
  const { status: currentStatus, forceRefresh: fetchStatus } = useRealtimeStatus({
    pollInterval: 5000,
  });

  // Download tracking for universal mode
  const {
    bookToReleaseMap,
    trackRelease,
    markBookCompleted,
    clearTracking,
    getButtonState,
    getUniversalButtonState,
  } = useDownloadTracking(currentStatus);

  // Authentication state and handlers
  // Initialized first since search hook needs auth state
  const {
    isAuthenticated,
    authRequired,
    authChecked,
    isAdmin: authIsAdmin,
    authMode,
    username,
    displayName,
    avatarPath,
    oidcButtonLabel,
    hideLocalAuth,
    oidcAutoRedirect,
    loginError,
    isLoggingIn,
    setIsAuthenticated,
    refreshAuth,
    handleLogin,
    handleLogout,
  } = useAuth({
    showToast,
  });

  // Declared here because the content type default below reads from it
  const [config, setConfig] = useState<AppConfig | null>(null);

  // Content type state (ebook vs audiobook) - defined before useSearch since it's passed to it
  const { contentType, setContentType, combinedMode, setCombinedMode, restoreCombinedMode } =
    useContentTypePreferences(config?.default_content_type);

  const {
    policy: requestPolicy,
    getDefaultMode,
    getSourceMode,
    requestsEnabled: requestsPolicyEnabled,
    allowNotes: allowRequestNotes,
    allowBookRequestWithDownload,
    refresh: refreshRequestPolicy,
  } = useRequestPolicy({
    enabled: isAuthenticated,
    isAdmin: authIsAdmin,
  });

  const requestRoleIsAdmin = requestPolicy?.is_admin ?? false;

  // Compute which content types this user is allowed to search for.
  // If a content type's default policy mode is 'blocked', hide it from the dropdown.
  const allowedContentTypes = useMemo((): ContentType[] => {
    // If policy not loaded yet or user is admin, allow everything
    if (!requestPolicy || requestRoleIsAdmin || !requestsPolicyEnabled) {
      return ['ebook', 'audiobook'];
    }
    const types: ContentType[] = [];
    if (getDefaultMode('ebook') !== 'blocked') types.push('ebook');
    if (getDefaultMode('audiobook') !== 'blocked') types.push('audiobook');
    // If both are blocked, still show both (user can see results, just can't download)
    return types.length > 0 ? types : ['ebook', 'audiobook'];
  }, [requestPolicy, requestRoleIsAdmin, requestsPolicyEnabled, getDefaultMode]);

  const effectiveContentType = useMemo(
    () =>
      allowedContentTypes.includes(contentType)
        ? contentType
        : (allowedContentTypes[0] ?? contentType),
    [allowedContentTypes, contentType],
  );

  const {
    cancelRequest: cancelUserRequest,
    fulfilRequest: fulfilSidebarRequest,
    rejectRequest: rejectSidebarRequest,
    reopenRequest: reopenSidebarRequest,
  } = useRequests({
    isAdmin: requestRoleIsAdmin,
  });

  const {
    activityStatus,
    requestItems,
    dismissedActivityKeys,
    historyItems,
    activityHistoryLoaded,
    pendingRequestCount,
    isActivitySnapshotLoading,
    activityHistoryLoading,
    activityHistoryHasMore,
    prefetchActivityHistory,
    refreshActivitySnapshot,
    refreshHistoryIfLoaded,
    resetActivity,
    handleActivityTabChange,
    handleActivityHistoryLoadMore,
    handleRequestDismiss,
    handleDownloadDismiss,
    handleClearCompleted,
    handleClearHistory,
  } = useActivity({
    isAuthenticated,
    isAdmin: requestRoleIsAdmin,
    showToast,
    socket,
  });

  // The sidebar already keeps these records live over the socket, so flagging a
  // requested result costs no call and clears as soon as the request is decided.
  const pendingRequests = useMemo(
    () =>
      buildPendingRequestKeys(
        requestItems.map((item) => item.requestRecord).filter((record) => record !== undefined),
      ),
    [requestItems],
  );

  const dismissedDownloadTaskIds = useMemo(() => {
    const result = new Set<string>();
    for (const key of dismissedActivityKeys) {
      if (typeof key !== 'string' || !key.startsWith('download:')) {
        continue;
      }
      const taskId = key.substring('download:'.length).trim();
      if (taskId) {
        result.add(taskId);
      }
    }
    return result;
  }, [dismissedActivityKeys]);

  const isDownloadTaskDismissed = useCallback(
    (taskId: string) => {
      return dismissedDownloadTaskIds.has(taskId);
    },
    [dismissedDownloadTaskIds],
  );

  const statusForButtonState = useMemo(() => {
    if (!currentStatus.complete || dismissedDownloadTaskIds.size === 0) {
      return currentStatus;
    }

    const filteredComplete = Object.fromEntries(
      Object.entries(currentStatus.complete).filter(
        ([taskId]) => !dismissedDownloadTaskIds.has(taskId),
      ),
    ) as Record<string, Book>;

    if (Object.keys(filteredComplete).length === Object.keys(currentStatus.complete).length) {
      return currentStatus;
    }

    return {
      ...currentStatus,
      complete: filteredComplete,
    };
  }, [currentStatus, dismissedDownloadTaskIds]);

  // Use real-time buckets for active work and persisted activity snapshot
  // buckets for terminal history. Filter out dismissed items so the sidebar
  // counts stay consistent with the activity panel.
  const activitySidebarStatus = useMemo<StatusData>(() => {
    const filterDismissed = (
      bucket: Record<string, Book> | undefined,
    ): Record<string, Book> | undefined => {
      if (!bucket || dismissedDownloadTaskIds.size === 0) return bucket;
      const filtered = Object.fromEntries(
        Object.entries(bucket).filter(([taskId]) => !dismissedDownloadTaskIds.has(taskId)),
      ) as Record<string, Book>;
      return Object.keys(filtered).length > 0 ? filtered : undefined;
    };

    return {
      queued: currentStatus.queued,
      resolving: currentStatus.resolving,
      locating: currentStatus.locating,
      downloading: currentStatus.downloading,
      complete: filterDismissed(activityStatus.complete),
      error: filterDismissed(activityStatus.error),
      cancelled: filterDismissed(activityStatus.cancelled),
    };
  }, [activityStatus, currentStatus, dismissedDownloadTaskIds]);

  const showRequestsTab = useMemo(
    () =>
      shouldShowRequestsTab({
        isAdmin: requestRoleIsAdmin,
        isAuthenticated,
        requestsEnabled: requestsPolicyEnabled,
        defaults: requestPolicy?.defaults ?? null,
        allowBookRequestWithDownload,
      }),
    [
      requestRoleIsAdmin,
      isAuthenticated,
      requestsPolicyEnabled,
      requestPolicy,
      allowBookRequestWithDownload,
    ],
  );

  // Search state and handlers
  const {
    books,
    setBooks,
    extras,
    setExtras,
    editions,
    setEditions,
    isSearching,
    searchInput,
    setSearchInput,
    advancedFilters,
    setAdvancedFilters,
    updateAdvancedFilters,
    handleSearch,
    handleResetSearch,
    reSortByDownloads,
    searchFieldValues,
    updateSearchFieldValue,
    searchFieldLabels,
    restoreSearchFields,
    // Pagination (universal mode)
    hasMore,
    isLoadingMore,
    loadMore,
    totalFound,
    directTotalResults,
    resultsSourceUrl,
    resultsSourceTitle,
    getPaginationState,
    restoreResultsState,
  } = useSearch({
    showToast,
    setIsAuthenticated,
    authRequired,
    onSearchReset: clearTracking,
    contentType: effectiveContentType,
  });

  // When a book is removed from the Hardcover list currently being browsed, remove it from results
  useBookTargetDeselectSync({
    activeListValue: searchFieldValues.hardcover_list,
    setBooks,
  });

  const [pendingRequestPayload, setPendingRequestPayload] = useState<CreateRequestPayload | null>(
    null,
  );
  const [pendingRequestExtraPayloads, setPendingRequestExtraPayloads] = useState<
    CreateRequestPayload[]
  >([]);
  const [pendingRequestFromReleaseModal, setPendingRequestFromReleaseModal] = useState(false);
  const [actingAsUser, setActingAsUser] = useState<ActingAsUserSelection | null>(null);
  const [adminUsers, setAdminUsers] = useState<ActingAsUserSelection[]>([]);
  const [isAdminUsersLoading, setIsAdminUsersLoading] = useState(false);
  const [adminUsersError, setAdminUsersError] = useState<string | null>(null);
  const [hasLoadedAdminUsers, setHasLoadedAdminUsers] = useState(false);
  const [pendingOnBehalfDownload, setPendingOnBehalfDownload] =
    useState<PendingOnBehalfDownload | null>(null);
  const [fulfillingRequest, setFulfillingRequest] = useState<{
    requestId: number;
    book: Book;
    contentType: ContentType;
  } | null>(null);
  const [selectedBook, setSelectedBook] = useState<Book | null>(null);
  const pendingResultsScrollTopRef = useRef(false);
  const similarBookRequestSeqRef = useRef(0);
  const infoSearchTokenRef = useRef(0);
  const activityDetailsOriginRef = useRef(false);
  const [detailsStack, setDetailsStack] = useState<Book[]>([]);
  const [detailsDirection, setDetailsDirection] = useState<'forward' | 'back' | null>(null);
  const [releaseBook, setReleaseBook] = useState<Book | null>(null);
  const [releaseLayerAboveDetails, setReleaseLayerAboveDetails] = useState(false);
  const [activeResultsSort, setActiveResultsSort] = useState('');
  const [genreBrowse, setGenreBrowse] = useState<{
    value: string;
    label: string;
    provider?: string;
  } | null>(null);
  const genreBrowseResetMountRef = useRef(true);
  const genreBrowseGuardRef = useRef<{
    provider?: string;
    contentType?: ContentType;
  } | null>(null);
  const [genreOptions, setGenreOptions] = useState<DynamicFieldOption[]>([]);
  const [infoSearchPending, setInfoSearchPending] = useState(false);
  const [detailsCloseRequest, setDetailsCloseRequest] = useState(0);
  const [infoSearchReturn, setInfoSearchReturn] = useState<InfoSearchReturn | null>(null);
  const seriesPickReturnRef = useRef<InfoSearchReturn | null>(null);

  const resetSearchResultsState = useCallback(() => {
    setBooks([]);
    setExtras([]);
    setEditions([]);
    setDetailsStack([]);
    setDetailsDirection(null);
    setSelectedBook(null);
    setReleaseBook(null);
    setReleaseLayerAboveDetails(false);
    setActiveResultsSort('');
    setGenreBrowse(null);
    clearTracking();
  }, [clearTracking, setBooks, setExtras, setEditions]);

  // After a download starts, Info was only kept behind Releases to avoid a load flash;
  // dismiss it too so the next surface is Activity/results rather than stale Info.
  const dismissDetailsBehindRelease = useCallback(() => {
    if (!releaseLayerAboveDetails) {
      return;
    }
    similarBookRequestSeqRef.current += 1;
    setDetailsStack([]);
    setDetailsDirection(null);
    setSelectedBook(null);
    setReleaseLayerAboveDetails(false);
  }, [releaseLayerAboveDetails]);

  const loadAdminUsers = useCallback(async () => {
    if (!isAuthenticated || !authIsAdmin || !requestRoleIsAdmin) {
      return;
    }

    setIsAdminUsersLoading(true);
    setAdminUsersError(null);
    try {
      const users = await getAdminUsers();
      const nextAdminUsers = users.map((user) => ({
        id: user.id,
        username: user.username,
        displayName: user.display_name,
      }));
      const availableNextAdminUsers = nextAdminUsers.filter((user) => {
        return !username || user.username !== username;
      });

      setAdminUsers(nextAdminUsers);
      setHasLoadedAdminUsers(true);

      if (actingAsUser && !availableNextAdminUsers.some((user) => user.id === actingAsUser.id)) {
        setActingAsUser(null);
        setPendingOnBehalfDownload(null);
      }
    } catch (error) {
      console.error('Failed to load admin users:', error);
      setAdminUsersError('Failed to load users');
    } finally {
      setIsAdminUsersLoading(false);
    }
  }, [actingAsUser, authIsAdmin, isAuthenticated, requestRoleIsAdmin, username]);

  const availableActingAsUsers = useMemo(() => {
    return adminUsers.filter((user) => !username || user.username !== username);
  }, [adminUsers, username]);

  const effectiveActingAsUser = useMemo(() => {
    if (!actingAsUser || !isAuthenticated || !authIsAdmin || !requestRoleIsAdmin) {
      return null;
    }
    if (username && actingAsUser.username === username) {
      return null;
    }
    if (hasLoadedAdminUsers && !isAdminUsersLoading) {
      return availableActingAsUsers.some((user) => user.id === actingAsUser.id)
        ? actingAsUser
        : null;
    }
    return actingAsUser;
  }, [
    actingAsUser,
    authIsAdmin,
    availableActingAsUsers,
    hasLoadedAdminUsers,
    isAdminUsersLoading,
    isAuthenticated,
    requestRoleIsAdmin,
    username,
  ]);

  const effectivePendingOnBehalfDownload = useMemo(() => {
    if (!pendingOnBehalfDownload || !effectiveActingAsUser) {
      return null;
    }

    if (pendingOnBehalfDownload.actingAsUser.id !== effectiveActingAsUser.id) {
      return null;
    }

    return {
      ...pendingOnBehalfDownload,
      actingAsUser: effectiveActingAsUser,
    };
  }, [effectiveActingAsUser, pendingOnBehalfDownload]);

  // Combined mode state (ebook + audiobook in one transaction)
  const [combinedState, setCombinedState] = useState<CombinedSelectionState | null>(null);

  const [metadataProviders, setMetadataProviders] = useState<MetadataProviderSummary[]>([]);
  const [configuredMetadataProvider, setConfiguredMetadataProvider] = useState<string | null>(null);
  const [configuredAudiobookMetadataProvider, setConfiguredAudiobookMetadataProvider] = useState<
    string | null
  >(null);
  const [configuredCombinedMetadataProvider, setConfiguredCombinedMetadataProvider] = useState<
    string | null
  >(null);
  // Falls back to the stored "Search By" default from the user's last-used mode;
  // an invalid/stale value is harmless since effectiveActiveQueryTarget below re-validates
  // it against the current queryTargets once config/search fields are known.
  const [, setActiveQueryTarget] = useState(() => getSearchByPreference() || 'general');
  // The pre-scope legacy preference; migrated into the first scope whose fields resolve.
  const [legacyQueryTarget, setLegacyQueryTarget] = useState(() => getSearchByPreference());
  const legacyQueryTargetMigratedRef = useRef(false);
  // Per-provider Search By memory (scope -> target). Each provider (and Direct mode)
  // keeps its own target so a provider switch never inherits an unsupported target.
  const [scopedQueryTargets, setScopedQueryTargets] = useState<Record<string, string>>(() =>
    getSearchByScopes(),
  );
  // Transient target for programmatic picks (deep links, View Series) that must win over
  // the remembered scope choice for this session without rewriting the user's memory.
  const [queryTargetOverride, setQueryTargetOverride] = useState<string | null>(null);
  // Auto-exit for a View Series browse: series browsing is temporary, so the
  // remembered Search By target (and a fresh query) must be ready again once the
  // user moves on. Tracked in refs so download callbacks defined earlier can reset it.
  const seriesBrowseActiveRef = useRef(false);
  const seriesBrowseFieldKeyRef = useRef<string | null>(null);
  const resetSeriesBrowse = useCallback((): boolean => {
    const wasActive = seriesBrowseActiveRef.current;
    if (wasActive) {
      const fieldKey = seriesBrowseFieldKeyRef.current;
      if (fieldKey) {
        updateSearchFieldValue(fieldKey, '', '');
      }
    }
    seriesBrowseActiveRef.current = false;
    seriesBrowseFieldKeyRef.current = null;
    return wasActive;
  }, [updateSearchFieldValue]);
  const initialPinnedPreference = getInitialPinnedPreference();
  const initialPinnedOpen =
    initialPinnedPreference &&
    typeof window !== 'undefined' &&
    window.matchMedia('(min-width: 1024px)').matches;
  const [downloadsSidebarOpen, setDownloadsSidebarOpen] = useState(initialPinnedOpen);
  const [activitySidebarMounted, setActivitySidebarMounted] = useState(initialPinnedOpen);
  const [sidebarPinnedOpen, setSidebarPinnedOpen] = useState<boolean>(initialPinnedPreference);
  useDependencyEffect(() => {
    if (downloadsSidebarOpen) {
      setActivitySidebarMounted(true);
    }
  }, [downloadsSidebarOpen]);
  useMountEffect(() => {
    if (initialPinnedOpen) {
      prefetchActivityHistory();
    }
  });
  useMountEffect(() => {
    type IdleWindow = Window & {
      requestIdleCallback?: (callback: () => void, options?: { timeout: number }) => number;
      cancelIdleCallback?: (handle: number) => void;
    };
    const idleWindow = window as IdleWindow;
    if (idleWindow.requestIdleCallback) {
      const handle = idleWindow.requestIdleCallback(preloadLazyViews, { timeout: 2500 });
      return () => idleWindow.cancelIdleCallback?.(handle);
    }
    const timer = window.setTimeout(preloadLazyViews, 1500);
    return () => window.clearTimeout(timer);
  });
  const [headerHeight, setHeaderHeight] = useState(0);
  const headerObserverRef = useRef<ResizeObserver | null>(null);
  const isDesktopViewport = useMediaQuery('(min-width: 1024px)');
  const pinnedSidebarHasRoom = useMediaQuery('(min-width: 2048px)');
  const openDownloadsSidebar = useCallback(() => {
    dismissDetailsBehindRelease();
    setDownloadsSidebarOpen(true);
    prefetchActivityHistory();
  }, [dismissDetailsBehindRelease, prefetchActivityHistory]);
  // Capture the signed-in account when a self-settings write is authorized so queued
  // writes can never be dispatched under a successor session in the same SPA tab.
  const getAuthIdentity = useLatestCallback(() =>
    isAuthenticated ? (username ?? 'authenticated') : null,
  );
  const verifyAuthIdentity = useLatestCallback(
    async (expected: string): Promise<'match' | 'mismatch' | 'error'> => {
      try {
        const response = await checkAuth();
        if (!response.authenticated) {
          return 'mismatch';
        }
        return (response.username ?? 'authenticated') === expected ? 'match' : 'mismatch';
      } catch {
        return 'error';
      }
    },
  );
  const toggleDownloadsSidebar = useCallback(() => {
    if (downloadsSidebarOpen) {
      setDownloadsSidebarOpen(false);
      return;
    }
    setDownloadsSidebarOpen(true);
    prefetchActivityHistory();
  }, [downloadsSidebarOpen, prefetchActivityHistory]);
  const headerRef = useCallback((el: HTMLDivElement | null) => {
    if (headerObserverRef.current) {
      headerObserverRef.current.disconnect();
      headerObserverRef.current = null;
    }
    if (!el) return;
    setHeaderHeight(el.getBoundingClientRect().height);
    const observer = new ResizeObserver(() => {
      setHeaderHeight(el.getBoundingClientRect().height);
    });
    observer.observe(el);
    headerObserverRef.current = observer;
  }, []);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [selfSettingsOpen, setSelfSettingsOpen] = useState(false);
  const [seriesGapsOpen, setSeriesGapsOpen] = useState(false);
  const [configBannerOpen, setConfigBannerOpen] = useState(false);

  // Wire up logout callback to clear search state
  const handleLogoutWithCleanup = useCallback(async () => {
    const loggedOut = await handleLogout();
    if (!loggedOut) {
      return;
    }
    resetSearchResultsState();
    resetSeriesBrowse();
    setActiveQueryTarget('general');
    setLegacyQueryTarget(null);
    setScopedQueryTargets({});
    setQueryTargetOverride(null);
    clearSearchByScopes();
    setPendingRequestPayload(null);
    setPendingRequestExtraPayloads([]);
    setPendingRequestFromReleaseModal(false);
    setActingAsUser(null);
    setAdminUsers([]);
    setAdminUsersError(null);
    setHasLoadedAdminUsers(false);
    setPendingOnBehalfDownload(null);
    setFulfillingRequest(null);
    resetActivity();
    setSettingsOpen(false);
    setSelfSettingsOpen(false);
    setSeriesGapsOpen(false);
  }, [handleLogout, resetActivity, resetSearchResultsState, resetSeriesBrowse]);

  const handleSettingsClick = useCallback(() => {
    if (config?.settings_enabled) {
      if (authIsAdmin) {
        void primeUsersCache();
        void primeSettingsCache();
        setSettingsOpen(true);
      } else {
        setSelfSettingsOpen(true);
      }
      return;
    }
    setConfigBannerOpen(true);
  }, [authIsAdmin, config?.settings_enabled]);

  const [onboardingOpen, setOnboardingOpen] = useState(false);
  useShowOnboardingDebug({
    setOnboardingOpen,
  });

  // URL-based search: parse URL params for automatic search on page load
  const urlSearchEnabled = isAuthenticated && config !== null;
  // Bumped when the hash changes to something we didn't write - a shared link pasted into
  // an already-open tab. Re-parses the URL and remounts the bootstrap so it applies.
  const [urlSearchNonce, setUrlSearchNonce] = useState(0);
  const { parsedParams, wasProcessed } = useUrlSearch({
    enabled: urlSearchEnabled,
    nonce: urlSearchNonce,
  });
  const [hasExecutedUrlSearchBootstrap, setHasExecutedUrlSearchBootstrap] = useState(false);
  // Same fact as the state above, readable from loadConfig's async continuation, which
  // closes over the render it started in and would otherwise see a stale `false`.
  const urlSearchBootstrapAppliedRef = useRef(false);
  useExternalHashChange(() => {
    urlSearchBootstrapAppliedRef.current = false;
    setHasExecutedUrlSearchBootstrap(false);
    setUrlSearchNonce((value) => value + 1);
  });

  const prevSearchModeRef = useRef<string | undefined>(undefined);
  // Apply only the newest config load: an older in-flight reload must never overwrite
  // newer state (e.g. rapid Search mode toggles flashing the UI back).
  const configLoadSeqRef = useRef(0);
  // Serialize rapid Search mode toggles: only the last click writes and reloads, so a
  // stale save can neither land after a newer one nor flash the UI back before settling.
  const searchModeSeqRef = useRef(0);
  const authSessionGenerationRef = useRef(0);
  const settingsSaveVersionRef = useRef(0);
  const latestSearchModeRef = useRef<SearchMode | null>(null);
  const confirmedSearchModeRef = useRef<SearchMode>('direct');
  const confirmedProviderByKeyRef = useRef<Record<string, string | null>>({});
  const pendingProviderByKeyRef = useRef<Record<string, string>>({});
  const adminSelfUserIdRef = useRef<number | null>(null);
  const searchModeSaveChainRef = useRef<Promise<void>>(Promise.resolve());
  // Serialize rapid Metadata provider clicks the same way: only the last click writes
  // and reloads, so cycling chips can't produce stale reload flashes or out-of-order saves.
  const providerSaveSeqRef = useRef<Record<string, number>>({});
  const providerSaveChainRef = useRef<Promise<void>>(Promise.resolve());

  // Retire optimistic self-settings work when the signed-in account changes so a queued
  // write or pending override from the previous user can never leak into the next session.
  const authIdentityKey = isAuthenticated ? (username ?? 'authenticated') : null;
  const previousAuthIdentityKeyRef = useRef<string | null>(authIdentityKey);
  useDependencyEffect(() => {
    const previousIdentity = previousAuthIdentityKeyRef.current;
    previousAuthIdentityKeyRef.current = authIdentityKey;
    // Initial auth resolution (null -> signed in) has no prior-session work to retire.
    if (previousIdentity === null && authIdentityKey !== null) {
      return undefined;
    }
    if (previousIdentity === authIdentityKey) {
      return undefined;
    }
    authSessionGenerationRef.current += 1;
    if (authIdentityKey === null) {
      // Only logout needs to invalidate in-flight config loads here; an A→B switch
      // remounts the bootstrap and its fresh load supersedes older loads via loadSeq.
      settingsSaveVersionRef.current += 1;
    }
    searchModeSeqRef.current += 1;
    latestSearchModeRef.current = null;
    confirmedSearchModeRef.current = 'direct';
    confirmedProviderByKeyRef.current = {};
    pendingProviderByKeyRef.current = {};
    adminSelfUserIdRef.current = null;
    providerSaveSeqRef.current = {};
    // Keep the existing chains so a newly queued write waits for any already-dispatched
    // request from the previous session; generation checks make retired callbacks no-ops.
    return undefined;
  }, [authIdentityKey]);

  // Calculate status counts for header badges (memoized)
  const statusCounts = useMemo(() => {
    const dismissedKeySet = new Set(dismissedActivityKeys);
    const countVisibleDownloads = (
      bucket: Record<string, Book> | undefined,
      options: { filterDismissed: boolean },
    ): number => {
      const { filterDismissed } = options;
      if (!bucket) {
        return 0;
      }
      if (!filterDismissed) {
        return Object.keys(bucket).length;
      }
      return Object.keys(bucket).filter((taskId) => !dismissedKeySet.has(`download:${taskId}`))
        .length;
    };

    const ongoing = [
      activitySidebarStatus.queued,
      activitySidebarStatus.resolving,
      activitySidebarStatus.locating,
      activitySidebarStatus.downloading,
    ].reduce((sum, status) => sum + countVisibleDownloads(status, { filterDismissed: false }), 0);

    const completed = countVisibleDownloads(activitySidebarStatus.complete, {
      filterDismissed: true,
    });
    const errored = countVisibleDownloads(activitySidebarStatus.error, { filterDismissed: true });
    const pendingVisibleRequests = requestItems.filter((item) => {
      const requestId = item.requestId;
      if (!requestId || item.requestRecord?.status !== 'pending') {
        return false;
      }
      return !dismissedKeySet.has(`request:${requestId}`);
    }).length;

    return {
      ongoing,
      completed,
      errored,
      pendingRequests: pendingVisibleRequests,
    };
  }, [activitySidebarStatus, dismissedActivityKeys, requestItems]);

  // Compute visibility states
  const hasResults = books.length > 0;
  const isInitialState = !hasResults;

  useStatusChangeNotifications({
    currentStatus,
    config,
    showToast,
    openDownloadsSidebar,
    bookToReleaseMap,
    markBookCompleted,
  });

  // Load config function
  const loadConfig = useCallback(
    async (
      mode: 'initial' | 'settings-saved' = 'initial',
      options?: { modeRequestSeq?: number },
    ) => {
      const loadSeq = ++configLoadSeqRef.current;
      const snapshotSaveVersion = settingsSaveVersionRef.current;
      try {
        const [cfg, metadataProviderState] = await Promise.all([
          getConfig(),
          getMetadataProviders(),
        ]);
        if (loadSeq !== configLoadSeqRef.current) {
          return;
        }
        if (snapshotSaveVersion !== settingsSaveVersionRef.current) {
          return;
        }
        // A search-mode reload belongs to one click; drop it if a newer click superseded it
        // so its stale payload cannot flash the UI back to the previous mode.
        if (
          options?.modeRequestSeq !== undefined &&
          options.modeRequestSeq !== searchModeSeqRef.current
        ) {
          return;
        }
        const nextCombinedModeAllowed =
          cfg.search_mode === 'universal' &&
          (cfg.show_combined_selector ?? true) &&
          getDefaultMode('ebook') !== 'blocked' &&
          getDefaultMode('audiobook') !== 'blocked';
        const nextEffectiveCombinedMode =
          nextCombinedModeAllowed && (combinedMode || cfg.force_combined_search);
        const pendingProviderByKey = pendingProviderByKeyRef.current;
        let configuredProvider =
          pendingProviderByKey.METADATA_PROVIDER ?? metadataProviderState.configured_provider;
        let configuredAudiobookProvider =
          pendingProviderByKey.METADATA_PROVIDER_AUDIOBOOK ??
          metadataProviderState.configured_provider_audiobook;
        let configuredCombinedProvider =
          pendingProviderByKey.METADATA_PROVIDER_COMBINED ??
          metadataProviderState.configured_provider_combined;
        const activeConfiguredProvider =
          nextEffectiveCombinedMode && configuredCombinedProvider
            ? configuredCombinedProvider
            : getConfiguredMetadataProviderForContentType({
                contentType: effectiveContentType,
                configuredMetadataProvider: configuredProvider,
                configuredAudiobookMetadataProvider: configuredAudiobookProvider,
              });
        let nextMetadataConfig: MetadataSearchConfig | null = null;

        if (cfg.search_mode === 'universal') {
          try {
            nextMetadataConfig = await getMetadataSearchConfig(
              effectiveContentType,
              activeConfiguredProvider ?? undefined,
            );
          } catch (metadataConfigError) {
            console.error(
              'Failed to load metadata search config during config sync:',
              metadataConfigError,
            );
          }
          if (loadSeq !== configLoadSeqRef.current) {
            return;
          }
          if (
            options?.modeRequestSeq !== undefined &&
            options.modeRequestSeq !== searchModeSeqRef.current
          ) {
            return;
          }
          // A provider selection can arrive while the metadata config is loading;
          // use the latest pending values so this older reload cannot revert it.
          const latestPendingProviderByKey = pendingProviderByKeyRef.current;
          configuredProvider =
            latestPendingProviderByKey.METADATA_PROVIDER ??
            metadataProviderState.configured_provider;
          configuredAudiobookProvider =
            latestPendingProviderByKey.METADATA_PROVIDER_AUDIOBOOK ??
            metadataProviderState.configured_provider_audiobook;
          configuredCombinedProvider =
            latestPendingProviderByKey.METADATA_PROVIDER_COMBINED ??
            metadataProviderState.configured_provider_combined;
        }

        // The server value is the last confirmed mode; optimistic UI state below must not
        // overwrite it, or a failed save would roll back to a superseded optimistic click.
        // A newer save may have been confirmed while metadata config was loading; do not
        // let this older reload replace its provider values.
        if (snapshotSaveVersion !== settingsSaveVersionRef.current) {
          return;
        }
        confirmedSearchModeRef.current = cfg.search_mode;
        confirmedProviderByKeyRef.current = {
          METADATA_PROVIDER: metadataProviderState.configured_provider ?? null,
          METADATA_PROVIDER_AUDIOBOOK: metadataProviderState.configured_provider_audiobook ?? null,
          METADATA_PROVIDER_COMBINED: metadataProviderState.configured_provider_combined ?? null,
        };

        // While a mode save is still in flight its optimistic choice wins over the fetched
        // value, so any concurrent config reload cannot revert the toggle for a moment.
        const pendingSearchMode = latestSearchModeRef.current;
        if (pendingSearchMode) {
          cfg.search_mode = pendingSearchMode;
        }

        const resolvedMetadataDefaultSort = getEffectiveMetadataSort({
          currentSort: '',
          defaultSort: nextMetadataConfig?.default_sort || cfg.metadata_default_sort || 'relevance',
          sortOptions: nextMetadataConfig?.sort_options ?? cfg.metadata_sort_options,
        });

        // Check if search mode changed (only on settings save)
        if (mode === 'settings-saved' && prevSearchModeRef.current !== cfg.search_mode) {
          resetSearchResultsState();
        }

        prevSearchModeRef.current = cfg.search_mode;
        // The browser tab follows the configured search page title.
        document.title = cfg.search_page_title?.trim() || 'Shelfmark';
        setConfig({
          ...cfg,
          metadata_default_sort: resolvedMetadataDefaultSort,
          metadata_sort_options: nextMetadataConfig?.sort_options ?? cfg.metadata_sort_options,
        });
        setMetadataProviders(metadataProviderState.providers);
        setConfiguredMetadataProvider(configuredProvider);
        setConfiguredAudiobookMetadataProvider(configuredAudiobookProvider);
        setConfiguredCombinedMetadataProvider(configuredCombinedProvider);

        // Show onboarding modal on first run (settings enabled but not completed yet)
        if (mode === 'initial' && cfg.settings_enabled && !cfg.onboarding_complete) {
          setOnboardingOpen(true);
        }

        // Determine the default sort based on search mode
        const defaultSort =
          cfg.search_mode === 'universal' ? resolvedMetadataDefaultSort : (cfg.default_sort ?? '');

        if (cfg?.supported_formats) {
          // Seeding the defaults must not undo filters a shared link already applied.
          // The URL bootstrap is gated on config being loaded, so normally it runs after
          // this and wins on its own - but nothing guarantees this is the only 'initial'
          // load (React's StrictMode double-invokes the mount effect that triggers it in
          // development), and a late one would reset `formats` to the full supported list
          // and drop the link's own sort.
          if (mode === 'initial' && !urlSearchBootstrapAppliedRef.current) {
            setAdvancedFilters((prev) => ({
              ...prev,
              formats: cfg.supported_formats,
              sort: defaultSort,
            }));
          } else if (mode === 'settings-saved') {
            // On settings save, update formats and reset sort to new default
            setAdvancedFilters((prev) => ({
              ...prev,
              formats: prev.formats.filter((f) => cfg.supported_formats.includes(f)),
              sort: defaultSort,
            }));
          }
        }
      } catch (error) {
        console.error('Failed to load config:', error);
      }
    },
    [
      combinedMode,
      effectiveContentType,
      getDefaultMode,
      resetSearchResultsState,
      setAdvancedFilters,
    ],
  );

  const effectiveSearchMode: SearchMode = config?.search_mode ?? 'direct';

  // Combined mode requires universal mode, config enabled, and both content types accessible
  const combinedModeAllowed = useMemo(() => {
    if (effectiveSearchMode !== 'universal') return false;
    if (config?.show_combined_selector === false) return false;
    const ebookMode = getDefaultMode('ebook');
    const audiobookMode = getDefaultMode('audiobook');
    return ebookMode !== 'blocked' && audiobookMode !== 'blocked';
  }, [effectiveSearchMode, config?.show_combined_selector, getDefaultMode]);
  const combinedModeLocked = combinedModeAllowed && config?.force_combined_search === true;
  const effectiveCombinedMode = combinedModeAllowed && (combinedMode || combinedModeLocked);
  const effectiveCombinedState = effectiveCombinedMode ? combinedState : null;

  const defaultMetadataProviderForContentType =
    effectiveCombinedMode && configuredCombinedMetadataProvider
      ? configuredCombinedMetadataProvider
      : getConfiguredMetadataProviderForContentType({
          contentType: effectiveContentType,
          configuredMetadataProvider,
          configuredAudiobookMetadataProvider,
        });
  const effectiveMetadataProvider =
    effectiveSearchMode === 'universal' ? defaultMetadataProviderForContentType || null : null;
  // Search By memory key: each metadata provider per content type (or combined mode),
  // plus Direct mode.
  const searchByScope = resolveSearchByScope({
    searchMode: effectiveSearchMode,
    contentType: effectiveContentType,
    combinedMode: effectiveCombinedMode,
    metadataProvider: effectiveMetadataProvider,
  });
  const metadataConfigSessionKey =
    isAuthenticated && effectiveSearchMode === 'universal'
      ? `${effectiveContentType}:${effectiveMetadataProvider ?? ''}`
      : null;
  const [activeMetadataConfigState, setActiveMetadataConfigState] = useState<{
    sessionKey: string;
    config: MetadataSearchConfig | null;
  } | null>(null);
  const activeMetadataConfig =
    metadataConfigSessionKey && activeMetadataConfigState?.sessionKey === metadataConfigSessionKey
      ? activeMetadataConfigState.config
      : null;

  useDependencyEffect(() => {
    if (genreBrowseResetMountRef.current) {
      genreBrowseResetMountRef.current = false;
      return;
    }
    const guard = genreBrowseGuardRef.current;
    if (
      effectiveSearchMode === 'universal' &&
      guard &&
      guard.provider === effectiveMetadataProvider &&
      guard.contentType === effectiveContentType
    ) {
      return;
    }
    genreBrowseGuardRef.current = null;
    setGenreBrowse(null);
  }, [effectiveMetadataProvider, effectiveSearchMode, effectiveContentType]);

  useDependencyEffect(() => {
    if (effectiveSearchMode !== 'universal' || !effectiveMetadataProvider) {
      setGenreOptions([]);
      return undefined;
    }
    let cancelled = false;
    const endpoint = `/api/metadata/field-options?provider=${encodeURIComponent(effectiveMetadataProvider)}&field=genre&content_type=${encodeURIComponent(effectiveContentType)}`;
    void fetchFieldOptions(endpoint)
      .then((options) => {
        if (!cancelled) {
          setGenreOptions(options);
        }
      })
      .catch(() => {
        if (!cancelled) {
          setGenreOptions([]);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [effectiveMetadataProvider, effectiveSearchMode, effectiveContentType]);
  const resolvedMetadataSortOptions = useMemo(
    () => activeMetadataConfig?.sort_options ?? config?.metadata_sort_options ?? [],
    [activeMetadataConfig?.sort_options, config?.metadata_sort_options],
  );
  const resolvedMetadataDefaultSort = useMemo(
    () =>
      getEffectiveMetadataSort({
        currentSort: '',
        defaultSort:
          activeMetadataConfig?.default_sort || config?.metadata_default_sort || 'relevance',
        sortOptions: resolvedMetadataSortOptions,
      }),
    [
      activeMetadataConfig?.default_sort,
      config?.metadata_default_sort,
      resolvedMetadataSortOptions,
    ],
  );

  const runSearchWithPolicyRefresh = useCallback(
    (opts: {
      query: string;
      fieldValues?: Record<string, string | number | boolean>;
      contentTypeOverride?: ContentType;
      searchModeOverride?: SearchMode;
      providerOverride?: string;
      sort?: string;
      infoSearch?: boolean;
      silentFailure?: boolean;
      onSettled?: (succeeded: boolean) => void;
    }) => {
      const requestToken = infoSearchTokenRef.current + 1;
      infoSearchTokenRef.current = requestToken;
      if (!opts.infoSearch) {
        setInfoSearchPending(false);
      }
      void refreshRequestPolicy();
      void handleSearch({
        query: opts.query,
        config,
        fieldValues: opts.fieldValues,
        contentTypeOverride: opts.contentTypeOverride,
        searchMode: opts.searchModeOverride,
        providerOverride: opts.providerOverride,
        sort: opts.sort,
        silentFailure: opts.silentFailure,
      }).then((succeeded) => {
        if (opts.infoSearch && infoSearchTokenRef.current !== requestToken) {
          return;
        }
        opts.onSettled?.(succeeded);
      });
    },
    [refreshRequestPolicy, handleSearch, config],
  );

  const handleSettingsSaved = useCallback(() => {
    void loadConfig('settings-saved');
  }, [loadConfig]);

  // Show book details
  const handleShowDetails = async (id: string): Promise<void> => {
    activityDetailsOriginRef.current = false;
    const requestSeq = similarBookRequestSeqRef.current + 1;
    similarBookRequestSeqRef.current = requestSeq;
    setDetailsStack([]);
    setDetailsDirection(null);
    const book =
      books.find((entry) => entry.id === id) ??
      extras.find((entry) => entry.id === id) ??
      editions.find((entry) => entry.id === id);
    const metadataBook = book && isMetadataBook(book) ? book : null;

    if (metadataBook) {
      try {
        const fullBook = await getMetadataBookInfo(metadataBook.provider, metadataBook.provider_id);
        if (requestSeq !== similarBookRequestSeqRef.current) {
          return;
        }
        const mergedBook = {
          ...metadataBook,
          ...mergeMetadataBookFields(metadataBook, fullBook),
        };
        await preloadBookDetailsCovers(mergedBook);
        if (requestSeq !== similarBookRequestSeqRef.current) {
          return;
        }
        setSelectedBook(mergedBook);
      } catch (error) {
        if (requestSeq !== similarBookRequestSeqRef.current) {
          return;
        }
        console.error('Failed to load book description, using search data:', error);
        setSelectedBook(metadataBook);
      }
    } else {
      try {
        if (!book?.source) {
          throw new Error('Book is missing source context');
        }
        const fullBook = await getSourceRecordInfo(book.source, id);
        if (requestSeq !== similarBookRequestSeqRef.current) {
          return;
        }
        setSelectedBook(fullBook);
      } catch (error) {
        if (requestSeq !== similarBookRequestSeqRef.current) {
          return;
        }
        console.error('Failed to load book info, using search data:', error);
        if (book) {
          setSelectedBook(book);
        } else {
          showToast('Failed to load book info', 'error');
        }
      }
    }
  };

  const handleOpenSimilarBook = useCallback(
    async (providerId: string): Promise<void> => {
      const requestSeq = similarBookRequestSeqRef.current + 1;
      similarBookRequestSeqRef.current = requestSeq;
      try {
        const similarBook = await getMetadataBookInfo(
          selectedBook?.provider || 'hardcover',
          providerId,
        );
        if (requestSeq !== similarBookRequestSeqRef.current) {
          return;
        }
        await preloadBookDetailsCovers(similarBook);
        if (requestSeq !== similarBookRequestSeqRef.current) {
          return;
        }
        if (selectedBook) {
          setDetailsStack((prev) => [...prev, selectedBook]);
        }
        setDetailsDirection('forward');
        setSelectedBook(similarBook);
      } catch (error) {
        if (requestSeq !== similarBookRequestSeqRef.current) {
          return;
        }
        console.error('Failed to load similar book details:', error);
        showToast('Failed to load book info', 'error');
      }
    },
    [selectedBook, showToast],
  );

  const handleDetailsBack = useCallback(() => {
    const requestSeq = similarBookRequestSeqRef.current + 1;
    similarBookRequestSeqRef.current = requestSeq;
    if (detailsStack.length === 0) {
      return;
    }
    const previousBook = detailsStack[detailsStack.length - 1];
    setDetailsStack(detailsStack.slice(0, -1));
    setDetailsDirection('back');
    if (isCoverLoaded(previousBook.preview)) {
      setSelectedBook(previousBook);
      return;
    }
    void preloadCover(previousBook.preview).then(() => {
      if (requestSeq !== similarBookRequestSeqRef.current) {
        return;
      }
      setSelectedBook(previousBook);
    });
  }, [detailsStack]);

  const handleDetailsClose = useCallback(() => {
    activityDetailsOriginRef.current = false;
    similarBookRequestSeqRef.current += 1;
    setDetailsStack([]);
    setDetailsDirection(null);
    setSelectedBook(null);
  }, []);

  const resetResultsScrollPosition = useCallback(() => {
    // Wait two frames so the modal's body-scroll lock has released and the new
    // result list is laid out before returning the page to its top.
    requestAnimationFrame(() => {
      requestAnimationFrame(() => {
        window.scrollTo({ top: 0, behavior: 'auto' });
        document
          .querySelector<HTMLElement>('[data-app-scroll-container]')
          ?.scrollTo({ top: 0, behavior: 'auto' });
      });
    });
  }, []);

  useDependencyEffect(() => {
    if (!selectedBook && pendingResultsScrollTopRef.current) {
      pendingResultsScrollTopRef.current = false;
      resetResultsScrollPosition();
    }
  }, [resetResultsScrollPosition, selectedBook]);

  const canOpenMetadataBookDetails = useCallback(
    (provider: string): boolean =>
      metadataProviders.some(
        (entry) => entry.name === provider && entry.enabled && entry.available,
      ),
    [metadataProviders],
  );

  const handleActivityBookDetails = useCallback(
    async (provider: string, providerId: string): Promise<void> => {
      if (!canOpenMetadataBookDetails(provider)) {
        showToast('Book info is unavailable for this activity item', 'error');
        return;
      }
      activityDetailsOriginRef.current = false;
      const requestSeq = similarBookRequestSeqRef.current + 1;
      similarBookRequestSeqRef.current = requestSeq;
      setDetailsStack([]);
      setDetailsDirection(null);
      try {
        const fullBook = await getMetadataBookInfo(provider, providerId);
        if (requestSeq !== similarBookRequestSeqRef.current) {
          return;
        }
        await preloadBookDetailsCovers(fullBook);
        if (requestSeq !== similarBookRequestSeqRef.current) {
          return;
        }
        activityDetailsOriginRef.current = true;
        setSelectedBook(fullBook);
      } catch (error) {
        if (requestSeq !== similarBookRequestSeqRef.current) {
          return;
        }
        console.error('Failed to load activity book details:', error);
        showToast('Failed to load book info', 'error');
      }
    },
    [canOpenMetadataBookDetails, showToast],
  );

  const submitRequests = useCallback(
    async (payloads: CreateRequestPayload[], successMessage: string): Promise<boolean> => {
      try {
        const results = await createRequests(payloads);
        await refreshActivitySnapshot();
        if (results.some(isQueuedDownloadResult)) {
          await fetchStatus();
        }
        showToast(getSubmissionSuccessMessage(results, successMessage), 'success');
        await refreshRequestPolicy({ force: true });
        return true;
      } catch (error) {
        console.error('Request creation failed:', error);
        showToast(getErrorMessage(error, 'Failed to create request'), 'error');
        if (isPolicyGuardError(error)) {
          await refreshRequestPolicy({ force: true });
        }
        return false;
      }
    },
    [fetchStatus, showToast, refreshRequestPolicy, refreshActivitySnapshot],
  );

  const openRequestConfirmation = useCallback(
    (
      payload: CreateRequestPayload,
      extraPayloads: CreateRequestPayload[] = [],
      onBehalfOfUserId: number | undefined = effectiveActingAsUser?.id,
    ) => {
      const applyOnBehalf = (requestPayload: CreateRequestPayload): CreateRequestPayload => {
        if (typeof onBehalfOfUserId !== 'number') {
          return requestPayload;
        }
        return {
          ...requestPayload,
          on_behalf_of_user_id: onBehalfOfUserId,
        };
      };

      setPendingRequestPayload(applyOnBehalf(payload));
      setPendingRequestExtraPayloads(extraPayloads.map(applyOnBehalf));
    },
    [effectiveActingAsUser?.id],
  );

  const handleConfirmRequest = useCallback(
    async (
      payload: CreateRequestPayload,
      extraPayloads?: CreateRequestPayload[],
    ): Promise<boolean> => {
      const requestPayloads = [payload, ...(extraPayloads ?? pendingRequestExtraPayloads)].map(
        (requestPayload) =>
          applyRequestNoteToPayload(requestPayload, payload.note ?? '', allowRequestNotes),
      );
      const success = await submitRequests(
        requestPayloads,
        requestPayloads.length === 1
          ? getRequestSuccessMessage(requestPayloads[0])
          : 'Requests submitted',
      );
      if (!success) return false;

      setPendingRequestPayload(null);
      setPendingRequestExtraPayloads([]);
      if (pendingRequestFromReleaseModal) {
        setCombinedState(null);
        setReleaseBook(null);
        setFulfillingRequest(null);
        setPendingRequestFromReleaseModal(false);
      }
      return true;
    },
    [
      allowRequestNotes,
      pendingRequestExtraPayloads,
      pendingRequestFromReleaseModal,
      submitRequests,
    ],
  );

  const getDirectPolicyMode = useCallback(
    (book: Book): RequestPolicyMode => {
      return getSourceMode(getBrowseSource(book), 'ebook');
    },
    [getSourceMode],
  );

  const getUniversalDefaultPolicyMode = useCallback((): RequestPolicyMode => {
    return getDefaultMode(effectiveContentType);
  }, [effectiveContentType, getDefaultMode]);

  const getCombinedSelectionPhases = useCallback(
    (state: Pick<CombinedSelectionState, 'ebookMode' | 'audiobookMode'>): ContentType[] => {
      const phases: ContentType[] = [];
      if (state.ebookMode !== 'request_book') {
        phases.push('ebook');
      }
      if (state.audiobookMode !== 'request_book') {
        phases.push('audiobook');
      }
      return phases;
    },
    [],
  );

  // When downloading a book while browsing a Hardcover list the user owns,
  // automatically remove it from that list (fire-and-forget).
  // Stable identity for the download handlers below, while still reading the current
  // search field values, labels and metadata config. Not an Effect Event: the callers
  // are download handlers, not Effects. See useLatestCallback.
  const removeBookFromActiveList = useLatestCallback((book: Book) => {
    if (config?.hardcover_auto_remove_on_download === false) return;
    if (!bookSupportsTargets(book)) return;
    const activeList = searchFieldValues.hardcover_list;
    if (!activeList) return;
    const target = String(activeList);
    const provider = book.provider;
    const bookId = book.provider_id;
    if (!provider || !bookId) return;

    // Only auto-remove from lists the user owns (Reading Status / My Lists)
    const listField = activeMetadataConfig?.search_fields.find(
      (f) => f.key === 'hardcover_list' && f.type === 'DynamicSelectSearchField',
    );
    if (listField && listField.type === 'DynamicSelectSearchField') {
      const group = getDynamicOptionGroup(listField.options_endpoint, target);
      if (group && group !== 'Reading Status' && group !== 'My Lists') return;
    }

    void setBookTargetState(provider, bookId, target, false)
      .then((result) => {
        if (result.changed) {
          emitBookTargetChange({
            provider,
            bookId,
            target,
            selected: false,
          });
          const listName = searchFieldLabels['hardcover_list'];
          showToast(`Removed from ${listName || 'list'}`, 'info');
        }
      })
      .catch(() => undefined);
  });

  const executeBookDownload = useCallback(
    async (book: Book, onBehalfOfUserId?: number): Promise<void> => {
      const source = getBrowseSource(book);
      const directContentType: ContentType = 'ebook';
      const payload = buildReleaseDataFromDirectBook(book);
      const requestStartedAtSeconds = Date.now() / 1000;
      try {
        await downloadRelease(payload, onBehalfOfUserId);
        await fetchStatus();
        removeBookFromActiveList(book);
        if (resetSeriesBrowse()) {
          setQueryTargetOverride(null);
        }
      } catch (error) {
        console.error('Download failed:', error);
        if (isPolicyGuardError(error)) {
          const requiredMode = getPolicyGuardRequiredMode(error);
          policyTrace('direct.action:policy_guard', {
            bookId: book.id,
            source,
            contentType: directContentType,
            requiredMode,
            code: isApiResponseError(error) ? error.code : null,
          });
          if (requiredMode === 'request_release') {
            openRequestConfirmation(buildDirectRequestPayload(book), [], onBehalfOfUserId);
            await refreshRequestPolicy({ force: true });
            return;
          }
          showToast('Download blocked by policy', 'error');
          await refreshRequestPolicy({ force: true });
          return;
        }
        try {
          const status = await getStatus();
          if (
            wasDownloadQueuedAfterResponseError(status, payload.source_id, requestStartedAtSeconds)
          ) {
            await fetchStatus();
            removeBookFromActiveList(book);
            if (resetSeriesBrowse()) {
              setQueryTargetOverride(null);
            }
            showToast(CONFIRMED_DOWNLOAD_INTERRUPTED_MESSAGE, 'info');
            return;
          }
        } catch (verificationError) {
          console.warn('Failed to verify download after response error:', verificationError);
        }
        showToast(getErrorMessage(error, 'Failed to queue download'), 'error');
        throw error;
      }
    },
    [
      fetchStatus,
      openRequestConfirmation,
      refreshRequestPolicy,
      removeBookFromActiveList,
      resetSeriesBrowse,
      showToast,
    ],
  );

  /**
   * Queue a release from the release modal.
   *
   * A release that failed for a reopened request is queued through that request, so the
   * download fulfils it. If the request has closed since, the release is downloaded plainly.
   */
  const executeReleaseDownload = useCallback(
    async (
      book: Book,
      release: Release,
      releaseContentType: ContentType,
      onBehalfOfUserId?: number,
      options?: ReleaseDownloadOptions,
    ): Promise<void> => {
      const requestStartedAtSeconds = Date.now() / 1000;
      // Retry on a release that failed for a reopened request goes through that request, so
      // the download fulfils it (#1681). The request already names who it is for, so an
      // explicit recipient takes precedence and the release is queued plainly for them.
      const requestId =
        onBehalfOfUserId === undefined
          ? retryRequestId(currentStatus.error?.[release.source_id])
          : undefined;
      try {
        trackRelease(book.id, release.source_id);
        try {
          await downloadRelease(
            buildReleaseDownloadPayload(book, release, releaseContentType, {
              ...options,
              requestId,
            }),
            onBehalfOfUserId,
          );
        } catch (requestError) {
          // The request was closed or changed since the release failed: download it plainly.
          // A race is possible if two clients retry the same request at the same moment. The
          // plain copy can reach the queue before the request-linked one, which then rolls the
          // request back to pending while the unlinked download runs. That needs near
          // simultaneous retries, so it is unlikely and accepted here.
          if (
            requestId === undefined ||
            !isApiResponseError(requestError) ||
            requestError.code !== 'stale_transition'
          ) {
            throw requestError;
          }
          await downloadRelease(
            buildReleaseDownloadPayload(book, release, releaseContentType, options),
            onBehalfOfUserId,
          );
        }
        await fetchStatus();
        removeBookFromActiveList(book);
        if (resetSeriesBrowse()) {
          setQueryTargetOverride(null);
        }
      } catch (error) {
        console.error('Release download failed:', error);
        if (isPolicyGuardError(error)) {
          const requiredMode = getPolicyGuardRequiredMode(error);
          const normalizedContentType = toContentType(releaseContentType);
          policyTrace('release.action:policy_guard', {
            bookId: book.id,
            releaseId: release.source_id,
            source: release.source,
            requiredMode,
            code: isApiResponseError(error) ? error.code : null,
            contentType: normalizedContentType,
          });
          if (requiredMode === 'request_release') {
            openRequestConfirmation(
              {
                book_data: buildMetadataBookRequestData(book, normalizedContentType),
                release_data: buildReleaseDataFromMetadataRelease(
                  book,
                  release,
                  normalizedContentType,
                ),
                context: {
                  source: release.source,
                  content_type: normalizedContentType,
                  request_level: 'release',
                },
              },
              [],
              onBehalfOfUserId,
            );
            await refreshRequestPolicy({ force: true });
            return;
          }
          if (requiredMode === 'request_book') {
            setReleaseBook(null);
            openRequestConfirmation(
              {
                book_data: buildMetadataBookRequestData(book, normalizedContentType),
                release_data: null,
                context: {
                  source: release.source,
                  content_type: normalizedContentType,
                  request_level: 'book',
                },
              },
              [],
              onBehalfOfUserId,
            );
            await refreshRequestPolicy({ force: true });
            return;
          }
          showToast('Download blocked by policy', 'error');
          await refreshRequestPolicy({ force: true });
          return;
        }
        try {
          const status = await getStatus();
          if (
            wasDownloadQueuedAfterResponseError(status, release.source_id, requestStartedAtSeconds)
          ) {
            await fetchStatus();
            removeBookFromActiveList(book);
            if (resetSeriesBrowse()) {
              setQueryTargetOverride(null);
            }
            showToast(CONFIRMED_DOWNLOAD_INTERRUPTED_MESSAGE, 'info');
            return;
          }
        } catch (verificationError) {
          console.warn(
            'Failed to verify release download after response error:',
            verificationError,
          );
        }
        showToast(getErrorMessage(error, 'Failed to queue download'), 'error');
        throw error;
      }
    },
    [
      currentStatus.error,
      fetchStatus,
      openRequestConfirmation,
      refreshRequestPolicy,
      removeBookFromActiveList,
      resetSeriesBrowse,
      showToast,
      trackRelease,
    ],
  );

  const executeCombinedAction = useCallback(
    async (
      book: Book,
      selection: CombinedSelectionState,
      onBehalfOfUserId?: number,
    ): Promise<void> => {
      const ebookRelease = selection.stagedEbook?.release;
      const audiobookRelease = selection.stagedAudiobook;
      const ebookMode = ebookRelease
        ? getSourceMode(ebookRelease.source, 'ebook')
        : selection.ebookMode;
      const audiobookMode = audiobookRelease
        ? getSourceMode(audiobookRelease.source, 'audiobook')
        : selection.audiobookMode;

      const buildRequestPayload = (
        release: Release | undefined,
        releaseContentType: ContentType,
        mode: RequestPolicyMode,
      ): CreateRequestPayload => {
        const payload =
          mode === 'request_release'
            ? (() => {
                if (!release) {
                  throw new Error('Missing release for combined request payload');
                }
                return {
                  book_data: buildMetadataBookRequestData(book, releaseContentType),
                  release_data: buildReleaseDataFromMetadataRelease(
                    book,
                    release,
                    releaseContentType,
                  ),
                  context: {
                    source: release.source,
                    content_type: releaseContentType,
                    request_level: 'release' as const,
                  },
                };
              })()
            : {
                book_data: buildMetadataBookRequestData(book, releaseContentType),
                release_data: null,
                context: {
                  source: '*',
                  content_type: releaseContentType,
                  request_level: 'book' as const,
                },
              };

        if (typeof onBehalfOfUserId !== 'number') {
          return payload;
        }

        return {
          ...payload,
          on_behalf_of_user_id: onBehalfOfUserId,
        };
      };

      const requestPayloads: CreateRequestPayload[] = [];

      if (ebookMode === 'download' && ebookRelease) {
        await executeReleaseDownload(book, ebookRelease, 'ebook', onBehalfOfUserId);
      } else if (ebookMode !== 'download' && (ebookRelease || ebookMode === 'request_book')) {
        requestPayloads.push(buildRequestPayload(ebookRelease, 'ebook', ebookMode));
      }

      if (audiobookMode === 'download' && audiobookRelease) {
        await executeReleaseDownload(book, audiobookRelease, 'audiobook', onBehalfOfUserId);
      } else if (
        audiobookMode !== 'download' &&
        (audiobookRelease || audiobookMode === 'request_book')
      ) {
        requestPayloads.push(buildRequestPayload(audiobookRelease, 'audiobook', audiobookMode));
      }

      if (requestPayloads.length > 0) {
        openRequestConfirmation(requestPayloads[0], requestPayloads.slice(1), onBehalfOfUserId);
      }
    },
    [executeReleaseDownload, getSourceMode, openRequestConfirmation],
  );

  const handleConfirmOnBehalfDownload = useCallback(async (): Promise<boolean> => {
    if (!effectivePendingOnBehalfDownload) {
      return true;
    }

    const onBehalfOfUserId = effectivePendingOnBehalfDownload.actingAsUser.id;
    try {
      if (effectivePendingOnBehalfDownload.type === 'book') {
        await executeBookDownload(effectivePendingOnBehalfDownload.book, onBehalfOfUserId);
      } else if (effectivePendingOnBehalfDownload.type === 'combined') {
        await executeCombinedAction(
          effectivePendingOnBehalfDownload.book,
          effectivePendingOnBehalfDownload.combinedState,
          onBehalfOfUserId,
        );
      } else {
        await executeReleaseDownload(
          effectivePendingOnBehalfDownload.book,
          effectivePendingOnBehalfDownload.release,
          effectivePendingOnBehalfDownload.releaseContentType,
          onBehalfOfUserId,
          effectivePendingOnBehalfDownload.options,
        );
      }
      setPendingOnBehalfDownload(null);
      return true;
    } catch {
      return false;
    }
  }, [
    effectivePendingOnBehalfDownload,
    executeBookDownload,
    executeCombinedAction,
    executeReleaseDownload,
  ]);

  // Direct-mode action (download or release-level request based on policy).
  const handleDownload = async (book: Book): Promise<void> => {
    const source = getBrowseSource(book);
    const directContentType: ContentType = 'ebook';
    let mode = getDirectPolicyMode(book);
    policyTrace('direct.action:start', {
      bookId: book.id,
      source,
      contentType: directContentType,
      cachedMode: mode,
      isAdmin: requestRoleIsAdmin,
    });
    try {
      const latestPolicy = await refreshRequestPolicy({ force: true });
      const effectiveIsAdmin = latestPolicy?.is_admin ?? requestRoleIsAdmin;
      mode = resolveSourceModeFromPolicy(latestPolicy, effectiveIsAdmin, source, directContentType);
      policyTrace('direct.action:resolved', {
        bookId: book.id,
        source,
        contentType: directContentType,
        resolvedMode: mode,
        effectiveIsAdmin,
        defaults: latestPolicy?.defaults ?? null,
        requestsEnabled: latestPolicy?.requests_enabled ?? null,
      });
    } catch (error) {
      console.warn('Failed to refresh request policy before direct action:', error);
      policyTrace('direct.action:refresh_failed', {
        bookId: book.id,
        source,
        contentType: directContentType,
        mode,
        message: error instanceof Error ? error.message : String(error),
      });
    }

    if (mode === 'blocked') {
      policyTrace('direct.action:block', { bookId: book.id, mode });
      showToast('Download blocked by policy', 'error');
      await refreshRequestPolicy({ force: true });
      return;
    }

    if (mode === 'request_release') {
      policyTrace('direct.action:request_modal', { bookId: book.id, mode });
      openRequestConfirmation(buildDirectRequestPayload(book));
      return;
    }

    if (effectiveActingAsUser) {
      setPendingOnBehalfDownload({
        type: 'book',
        book,
        actingAsUser: effectiveActingAsUser,
      });
      return;
    }

    await executeBookDownload(book);
  };

  // Cancel download
  const handleCancel = async (id: string) => {
    try {
      await cancelDownload(id);
      await Promise.all([fetchStatus(), refreshActivitySnapshot()]);
    } catch (error) {
      console.error('Cancel failed:', error);
      showToast('Failed to cancel/clear download', 'error');
    }
  };

  const handleRetry = async (id: string) => {
    try {
      await retryDownload(id);
      await fetchStatus();
    } catch (error) {
      console.error('Retry failed:', error);
      showToast('Failed to retry download', 'error');
    }
  };

  // Universal-mode "Get" action (open releases, request-book, or block by policy).
  const handleGetReleases = async (book: Book, options?: { fromInfo?: boolean }) => {
    const fromInfo = options?.fromInfo === true;
    const openReleaseBook = (nextBook: Book) => {
      // When opened from Book Info, keep Info mounted underneath so closing Releases
      // returns to it and the search page never flashes through during the fetch.
      setReleaseLayerAboveDetails(fromInfo);
      setReleaseBook(nextBook);
    };
    let mode = getUniversalDefaultPolicyMode();
    const normalizedContentType = toContentType(effectiveContentType);
    policyTrace('universal.get:start', {
      bookId: book.id,
      contentType: normalizedContentType,
      cachedMode: mode,
      isAdmin: requestRoleIsAdmin,
    });
    try {
      const latestPolicy = await refreshRequestPolicy({ force: true });
      const effectiveIsAdmin = latestPolicy?.is_admin ?? requestRoleIsAdmin;
      mode = resolveDefaultModeFromPolicy(latestPolicy, effectiveIsAdmin, effectiveContentType);
      policyTrace('universal.get:resolved', {
        bookId: book.id,
        contentType: normalizedContentType,
        resolvedMode: mode,
        effectiveIsAdmin,
        defaults: latestPolicy?.defaults ?? null,
        requestsEnabled: latestPolicy?.requests_enabled ?? null,
      });
    } catch (error) {
      console.warn('Failed to refresh request policy before universal action:', error);
      policyTrace('universal.get:refresh_failed', {
        bookId: book.id,
        contentType: normalizedContentType,
        mode,
        message: error instanceof Error ? error.message : String(error),
      });
    }

    if (mode === 'blocked') {
      policyTrace('universal.get:block', { bookId: book.id, contentType: normalizedContentType });
      showToast('This title is unavailable by policy', 'error');
      return;
    }

    // Combined mode is only available when both default content types are accessible.
    if (effectiveCombinedMode) {
      const latestPolicy2 = await refreshRequestPolicy({ force: true }).catch(() => null);
      const effectiveIsAdmin2 = latestPolicy2?.is_admin ?? requestRoleIsAdmin;
      const ebookMode = resolveDefaultModeFromPolicy(latestPolicy2, effectiveIsAdmin2, 'ebook');
      const audiobookMode = resolveDefaultModeFromPolicy(
        latestPolicy2,
        effectiveIsAdmin2,
        'audiobook',
      );

      if (ebookMode === 'request_book' && audiobookMode === 'request_book') {
        const ebookPayload: CreateRequestPayload = {
          book_data: buildMetadataBookRequestData(book, 'ebook'),
          release_data: null,
          context: { source: '*', content_type: 'ebook', request_level: 'book' },
        };
        const audiobookPayload: CreateRequestPayload = {
          book_data: buildMetadataBookRequestData(book, 'audiobook'),
          release_data: null,
          context: { source: '*', content_type: 'audiobook', request_level: 'book' },
        };
        openRequestConfirmation(ebookPayload, [audiobookPayload]);
        return;
      }

      const selectionPhases = getCombinedSelectionPhases({ ebookMode, audiobookMode });
      setCombinedState({
        phase: selectionPhases[0],
        ebookMode,
        audiobookMode,
      });
    } else {
      if (mode === 'request_book') {
        policyTrace('universal.get:request_modal', {
          bookId: book.id,
          requestLevel: 'book',
          contentType: normalizedContentType,
        });
        openRequestConfirmation({
          book_data: buildMetadataBookRequestData(book, normalizedContentType),
          release_data: null,
          context: {
            source: '*',
            content_type: normalizedContentType,
            request_level: 'book',
          },
        });
        return;
      }
    }

    if (book.provider && book.provider_id) {
      try {
        policyTrace('universal.get:open_release_modal', {
          bookId: book.id,
          contentType: normalizedContentType,
        });
        const fullBook = await getMetadataBookInfo(book.provider, book.provider_id);
        const mergedBook = {
          ...book,
          ...mergeMetadataBookFields(book, fullBook),
        };
        void preloadBookDetailsCovers(mergedBook);
        openReleaseBook(mergedBook);
      } catch (error) {
        console.error('Failed to load book description, using search data:', error);
        policyTrace('universal.get:open_release_modal_fallback', {
          bookId: book.id,
          contentType: normalizedContentType,
          message: error instanceof Error ? error.message : String(error),
        });
        openReleaseBook(book);
      }
    } else {
      policyTrace('universal.get:open_release_modal_no_provider', {
        bookId: book.id,
        contentType: normalizedContentType,
      });
      openReleaseBook(book);
    }
  };

  // Handle download from ReleaseModal (universal mode release rows).
  const handleReleaseDownload = async (
    book: Book,
    release: Release,
    releaseContentType: ContentType,
    options?: ReleaseDownloadOptions,
  ) => {
    policyTrace('release.action:start', {
      bookId: book.id,
      releaseId: release.source_id,
      source: release.source,
      contentType: toContentType(releaseContentType),
    });

    if (effectiveActingAsUser) {
      setPendingOnBehalfDownload({
        type: 'release',
        book,
        release,
        releaseContentType,
        actingAsUser: effectiveActingAsUser,
        options,
      });
      return;
    }

    await executeReleaseDownload(book, release, releaseContentType, undefined, options);
  };

  const handleReleaseRequest = useCallback(
    async (book: Book, release: Release, releaseContentType: ContentType): Promise<void> => {
      void refreshRequestPolicy();
      const normalizedContentType = toContentType(releaseContentType);
      setPendingRequestFromReleaseModal(true);
      openRequestConfirmation({
        book_data: buildMetadataBookRequestData(book, normalizedContentType),
        release_data: buildReleaseDataFromMetadataRelease(book, release, normalizedContentType),
        context: {
          source: release.source,
          content_type: normalizedContentType,
          request_level: 'release',
        },
      });
    },
    [openRequestConfirmation, refreshRequestPolicy],
  );

  const handleReleaseBookRequest = useCallback(
    async (book: Book, modalContentType: ContentType): Promise<void> => {
      void refreshRequestPolicy();
      const normalizedContentType = toContentType(modalContentType);
      setPendingRequestFromReleaseModal(true);
      openRequestConfirmation({
        book_data: buildMetadataBookRequestData(book, normalizedContentType),
        release_data: null,
        context: {
          source: '*',
          content_type: normalizedContentType,
          request_level: 'book',
        },
      });
    },
    [openRequestConfirmation, refreshRequestPolicy],
  );

  // Combined mode callbacks
  const handleCombinedNext = useCallback(
    (release: Release | null) => {
      if (!releaseBook || !combinedState) return;
      const phases = getCombinedSelectionPhases(combinedState);
      const nextPhase = phases[phases.indexOf(combinedState.phase) + 1];

      setCombinedState({
        ...combinedState,
        phase: nextPhase,
        stagedEbook: release ? { book: releaseBook, release } : undefined,
      });
    },
    [combinedState, getCombinedSelectionPhases, releaseBook],
  );

  const handleCombinedBack = useCallback((audiobookRelease: Release | null) => {
    setCombinedState((prev) =>
      prev ? { ...prev, phase: 'ebook', stagedAudiobook: audiobookRelease ?? undefined } : null,
    );
  }, []);

  const handleCombinedClearSelection = useCallback((selectionContentType: ContentType) => {
    setCombinedState((prev) => {
      if (!prev) {
        return null;
      }
      if (selectionContentType === 'ebook') {
        return { ...prev, stagedEbook: undefined };
      }
      return { ...prev, stagedAudiobook: undefined };
    });
  }, []);

  const handleCombinedDownload = useCallback(
    async (release: Release | null) => {
      if (!combinedState || !releaseBook) return;

      const nextCombinedState: CombinedSelectionState =
        combinedState.phase === 'ebook'
          ? {
              ...combinedState,
              stagedEbook: release ? { book: releaseBook, release } : undefined,
            }
          : {
              ...combinedState,
              stagedAudiobook: release ?? undefined,
            };

      if (effectiveActingAsUser) {
        setPendingOnBehalfDownload({
          type: 'combined',
          book: releaseBook,
          combinedState: nextCombinedState,
          actingAsUser: effectiveActingAsUser,
        });
        setCombinedState(null);
        setReleaseBook(null);
        dismissDetailsBehindRelease();
        return;
      }

      await executeCombinedAction(releaseBook, nextCombinedState);
      setCombinedState(null);
      setReleaseBook(null);
      dismissDetailsBehindRelease();
    },
    [
      combinedState,
      dismissDetailsBehindRelease,
      effectiveActingAsUser,
      executeCombinedAction,
      releaseBook,
    ],
  );

  const handleRequestCancel = useCallback(
    async (requestId: number) => {
      try {
        await cancelUserRequest(requestId);
        await refreshActivitySnapshot();
        showToast('Request cancelled', 'success');
      } catch (error) {
        showToast(getErrorMessage(error, 'Failed to cancel request'), 'error');
      }
    },
    [cancelUserRequest, refreshActivitySnapshot, showToast],
  );

  const handleRequestReject = useCallback(
    async (requestId: number, adminNote?: string) => {
      if (!requestRoleIsAdmin) {
        return;
      }

      try {
        await rejectSidebarRequest(requestId, adminNote);
        await refreshActivitySnapshot();
        showToast('Request rejected', 'success');
      } catch (error) {
        showToast(getErrorMessage(error, 'Failed to reject request'), 'error');
      }
    },
    [refreshActivitySnapshot, requestRoleIsAdmin, rejectSidebarRequest, showToast],
  );

  const handleRequestReopen = useCallback(
    async (requestId: number) => {
      if (!requestRoleIsAdmin) {
        return;
      }

      try {
        await reopenSidebarRequest(requestId);
        await refreshActivitySnapshot();
        refreshHistoryIfLoaded();
        showToast('Request reopened', 'success');
      } catch (error) {
        showToast(getErrorMessage(error, 'Failed to reopen request'), 'error');
      }
    },
    [
      refreshActivitySnapshot,
      refreshHistoryIfLoaded,
      requestRoleIsAdmin,
      reopenSidebarRequest,
      showToast,
    ],
  );

  const handleRequestApprove = useCallback(
    async (
      requestId: number,
      record: RequestRecord,
      options?: {
        browseOnly?: boolean;
        manualApproval?: boolean;
      },
    ) => {
      if (!requestRoleIsAdmin) {
        return;
      }

      if (options?.manualApproval) {
        try {
          await fulfilSidebarRequest(requestId, undefined, undefined, true);
          await refreshActivitySnapshot();
          showToast('Request approved', 'success');
          await fetchStatus();
        } catch (error) {
          showToast(getErrorMessage(error, 'Failed to approve request'), 'error');
        }
        return;
      }

      const shouldBrowse = Boolean(options?.browseOnly) || record.request_level === 'book';

      if (!shouldBrowse && record.request_level === 'release') {
        try {
          await fulfilSidebarRequest(requestId, record.release_data || undefined);
          await refreshActivitySnapshot();
          showToast('Request approved', 'success');
          await fetchStatus();
        } catch (error) {
          showToast(getErrorMessage(error, 'Failed to approve request'), 'error');
        }
        return;
      }

      setReleaseBook(null);
      setFulfillingRequest({
        requestId,
        book: bookFromRequestData(record.book_data),
        contentType: record.content_type,
      });
      void refreshRequestPolicy({ force: true });
    },
    [
      requestRoleIsAdmin,
      fulfilSidebarRequest,
      showToast,
      fetchStatus,
      refreshActivitySnapshot,
      refreshRequestPolicy,
    ],
  );

  const handleBrowseFulfilDownload = useCallback(
    async (book: Book, release: Release, releaseContentType: ContentType) => {
      if (!fulfillingRequest) {
        return;
      }

      try {
        await fulfilSidebarRequest(
          fulfillingRequest.requestId,
          buildReleaseDataFromMetadataRelease(book, release, toContentType(releaseContentType)),
        );
        await refreshActivitySnapshot();
        showToast(`Request approved: ${book.title || 'Untitled'}`, 'success');
        setFulfillingRequest(null);
        await fetchStatus();
      } catch (error) {
        console.error('Browse fulfil failed:', error);
        showToast(getErrorMessage(error, 'Failed to fulfil request'), 'error');
        throw error;
      }
    },
    [fulfillingRequest, fulfilSidebarRequest, showToast, fetchStatus, refreshActivitySnapshot],
  );

  const getDirectActionButtonState = useCallback(
    (bookId: string): ButtonStateInfo => {
      const baseState = getButtonState(bookId);
      const book = books.find((entry) => entry.id === bookId);
      if (!book) {
        return baseState;
      }
      if (baseState.state === 'complete' && isDownloadTaskDismissed(bookId)) {
        return applyDirectPolicyModeToButtonState(
          { text: 'Download', state: 'download' },
          getDirectPolicyMode(book),
        );
      }
      const mode = getDirectPolicyMode(book);
      return applyDirectPolicyModeToButtonState(baseState, mode);
    },
    [books, getButtonState, getDirectPolicyMode, isDownloadTaskDismissed],
  );

  const getUniversalActionButtonState = useCallback(
    (bookId: string): ButtonStateInfo => {
      const baseState = getUniversalButtonState(bookId);
      const trackedReleaseIds = bookToReleaseMap[bookId] || [];
      const allTrackedReleasesDismissed =
        trackedReleaseIds.length > 0 &&
        trackedReleaseIds.every((releaseId) => isDownloadTaskDismissed(releaseId));

      if (
        baseState.state === 'complete' &&
        (isDownloadTaskDismissed(bookId) || allTrackedReleasesDismissed)
      ) {
        return applyUniversalPolicyModeToButtonState(
          { text: 'Get', state: 'download' },
          getUniversalDefaultPolicyMode(),
        );
      }
      const mode = getUniversalDefaultPolicyMode();
      return applyUniversalPolicyModeToButtonState(baseState, mode);
    },
    [
      bookToReleaseMap,
      getUniversalButtonState,
      getUniversalDefaultPolicyMode,
      isDownloadTaskDismissed,
    ],
  );

  const bookLanguages = useMemo(
    () => config?.book_languages || DEFAULT_LANGUAGES,
    [config?.book_languages],
  );
  const supportedFormats = config?.supported_formats || DEFAULT_SUPPORTED_FORMATS;
  const defaultLanguageCodes = useMemo(
    () => resolveDefaultLanguageCodes(config?.default_language, bookLanguages),
    [config?.default_language, bookLanguages],
  );

  const logoUrl = logoDataUrl;

  // Manual search is only allowed when the default policy permits browsing releases
  const universalDefaultMode = getUniversalDefaultPolicyMode();
  const manualSearchAllowed =
    effectiveSearchMode === 'universal' &&
    (universalDefaultMode === 'download' || universalDefaultMode === 'request_release');

  // Cache search fields per provider scope (contentType:provider). Switching to another
  // provider must never show the previous provider's targets while the new provider's
  // config loads; a scope seen before renders immediately from this cache instead.
  const [searchFieldsByScope, setSearchFieldsByScope] = useState<
    Record<string, MetadataSearchField[]>
  >({});
  const [lastResolvedSearchFields, setLastResolvedSearchFields] = useState<MetadataSearchField[]>(
    [],
  );
  const incomingSearchFields = activeMetadataConfig?.search_fields;
  const cachedScopeFields = metadataConfigSessionKey
    ? searchFieldsByScope[metadataConfigSessionKey]
    : undefined;
  const incomingMatchesCached = useMemo(
    () =>
      Boolean(
        cachedScopeFields &&
        incomingSearchFields &&
        sameMetadataSearchFields(cachedScopeFields, incomingSearchFields),
      ),
    [cachedScopeFields, incomingSearchFields],
  );
  if (
    metadataConfigSessionKey &&
    incomingSearchFields &&
    cachedScopeFields !== incomingSearchFields &&
    !incomingMatchesCached
  ) {
    setSearchFieldsByScope((prev) => ({
      ...prev,
      [metadataConfigSessionKey]: incomingSearchFields,
    }));
  }
  const scopeConfigResolved =
    !metadataConfigSessionKey ||
    Boolean(cachedScopeFields) ||
    Boolean(incomingSearchFields) ||
    activeMetadataConfigState?.sessionKey === metadataConfigSessionKey;
  const resolvedSearchFields =
    cachedScopeFields ??
    (metadataConfigSessionKey ? incomingSearchFields : undefined) ??
    EMPTY_SEARCH_FIELDS;
  const activeSearchFields =
    !scopeConfigResolved && resolvedSearchFields.length === 0
      ? lastResolvedSearchFields
      : resolvedSearchFields;
  if (resolvedSearchFields.length > 0 && resolvedSearchFields !== lastResolvedSearchFields) {
    // Remember the latest resolved fields so a brief scope load keeps the Search by
    // options on screen instead of collapsing and popping back in.
    setLastResolvedSearchFields(resolvedSearchFields);
  }

  const queryTargets = useMemo<QueryTargetOption[]>(
    () =>
      buildQueryTargets({
        searchMode: effectiveSearchMode,
        metadataSearchFields: activeSearchFields,
        manualSearchAllowed,
      }),
    [effectiveSearchMode, activeSearchFields, manualSearchAllowed],
  );

  useDependencyEffect(() => {
    if (
      legacyQueryTargetMigratedRef.current ||
      config === null ||
      !searchByScope ||
      !scopeConfigResolved
    ) {
      return;
    }
    if (!legacyQueryTarget || Object.keys(scopedQueryTargets).length > 0) {
      legacyQueryTargetMigratedRef.current = true;
      return;
    }
    const migratedScopes = migrateLegacySearchByScope({
      scopes: scopedQueryTargets,
      scope: searchByScope,
      legacyTarget: legacyQueryTarget,
      availableTargets: queryTargets.map((target) => target.key),
      configLoaded: config !== null,
      scopeConfigResolved,
    });
    if (!migratedScopes) {
      // Keep waiting: the scope's fields may not have arrived yet. Only record the
      // migration once it actually applies so a later field load can still seed it.
      return;
    }
    legacyQueryTargetMigratedRef.current = true;
    // Seed the first resolved scope with the legacy pre-scope choice so selecting a
    // target in another provider later cannot erase this provider's remembered target.
    // oxlint-disable-next-line react/set-state-in-effect
    setScopedQueryTargets(migratedScopes);
    setSearchByScopePreference(searchByScope, legacyQueryTarget);
  }, [
    config,
    legacyQueryTarget,
    queryTargets,
    scopeConfigResolved,
    scopedQueryTargets,
    searchByScope,
  ]);

  // Remember a Search By choice for the current provider scope (in memory + localStorage)
  // so each provider keeps its own target across switches and reloads.
  const rememberQueryTargetForScope = useCallback(
    (nextTarget: string) => {
      setScopedQueryTargets((prev) =>
        prev[searchByScope] === nextTarget ? prev : { ...prev, [searchByScope]: nextTarget },
      );
      setSearchByScopePreference(searchByScope, nextTarget);
    },
    [searchByScope],
  );

  // The target the user would be on without any transient programmatic override
  // (deep link / View Series). Used to restore the Search By context when a temporary
  // series browse ends.
  const fallbackQueryTarget = useMemo(
    () =>
      resolveRememberedQueryTarget({
        targets: queryTargets,
        scopedTargets: scopedQueryTargets,
        scope: searchByScope,
        legacyTarget: legacyQueryTarget,
      }),
    [queryTargets, legacyQueryTarget, scopedQueryTargets, searchByScope],
  );

  const effectiveActiveQueryTarget = useMemo(() => {
    const isAvailable = (key: string | undefined | null): key is string =>
      Boolean(key) && queryTargets.some((target) => target.key === key);
    if (isAvailable(queryTargetOverride)) {
      return queryTargetOverride;
    }
    return fallbackQueryTarget;
  }, [queryTargets, queryTargetOverride, fallbackQueryTarget]);

  // Persist only what the user explicitly picked in the selector. Persisting the derived
  // `effectiveActiveQueryTarget` instead would overwrite the stored default with `general`
  // every time it collapses for reasons the user didn't choose: a cold load before the
  // metadata search fields resolve, the logo reset, logout, or a `view_series` browse.
  const handleQueryTargetChange = useCallback(
    (nextTarget: string) => {
      resetSeriesBrowse();
      setGenreBrowse(null);
      setInfoSearchReturn(null);
      setActiveQueryTarget(nextTarget);
      setQueryTargetOverride(null);
      setSearchByPreference(nextTarget);
      rememberQueryTargetForScope(nextTarget);
    },
    [rememberQueryTargetForScope, resetSeriesBrowse],
  );

  const activeQueryOption = useMemo(
    () =>
      queryTargets.find((target) => target.key === effectiveActiveQueryTarget) ?? queryTargets[0],
    [queryTargets, effectiveActiveQueryTarget],
  );

  const activeQueryField = activeQueryOption?.field ?? null;
  const seriesBrowseCapability = useMemo(
    () =>
      activeMetadataConfig?.capabilities.find(
        (capability) => capability.key === 'view_series' && capability.field_key,
      ) ?? null,
    [activeMetadataConfig?.capabilities],
  );
  const seriesBrowseTarget = useMemo(
    () =>
      seriesBrowseCapability?.field_key
        ? (queryTargets.find((target) => target.field?.key === seriesBrowseCapability.field_key) ??
          null)
        : null,
    // `seriesBrowseCapability` whole: the body reads `.field_key` off it unguarded
    // inside the ternary, so that object is the dependency the compiler infers.
    [queryTargets, seriesBrowseCapability],
  );
  const seriesBrowseFieldKey = seriesBrowseTarget?.field?.key ?? null;

  const activeQueryValue = useMemo(() => {
    if (
      !activeQueryOption ||
      activeQueryOption.source === 'general' ||
      activeQueryOption.source === 'manual' ||
      activeQueryOption.source === 'direct-field'
    ) {
      return searchInput;
    }

    if (!activeQueryOption.field) {
      return '';
    }

    if (activeQueryOption.field.type === 'TextSearchField') {
      // A picked suggestion shows its human label while its value (e.g. `id:` for a
      // series) is what gets searched. Only fall back to the shared typed input when
      // no suggestion is selected.
      if (searchFieldLabels[activeQueryOption.field.key]) {
        return searchFieldValues[activeQueryOption.field.key] ?? searchInput;
      }
      return searchInput;
    }

    if (activeQueryOption.field.type === 'CheckboxSearchField') {
      return (
        searchFieldValues[activeQueryOption.field.key] ?? activeQueryOption.field.default ?? false
      );
    }

    return searchFieldValues[activeQueryOption.field.key] ?? '';
  }, [activeQueryOption, searchInput, searchFieldLabels, searchFieldValues]);

  // The sort the app applies with no user choice, mirroring what loadConfig seeds
  // advancedFilters.sort with - a sort equal to it is a default, not a shared intent.
  const urlHashDefaultSort =
    effectiveSearchMode === 'universal'
      ? resolvedMetadataDefaultSort
      : (config?.default_sort ?? '');

  // Keep the URL hash fragment live as search state changes. Gated until any URL-driven
  // bootstrap has applied (or there was nothing to apply), so we don't clobber a shared
  // link's params with the initial default state before they've been read.
  const readyToSyncUrlHash = wasProcessed && (!parsedParams || hasExecutedUrlSearchBootstrap);
  const urlSearchHash = useMemo(
    () =>
      buildUrlSearchHash({
        queryValue: activeQueryValue,
        queryLabel: activeQueryOption?.field
          ? searchFieldLabels[activeQueryOption.field.key]
          : undefined,
        searchBy: effectiveActiveQueryTarget,
        contentType,
        combinedMode,
        genreBrowse,
        advancedFilters,
        defaultSort: urlHashDefaultSort,
        defaultFormats: supportedFormats,
      }),
    [
      activeQueryValue,
      activeQueryOption,
      searchFieldLabels,
      effectiveActiveQueryTarget,
      contentType,
      combinedMode,
      genreBrowse,
      advancedFilters,
      urlHashDefaultSort,
      supportedFormats,
    ],
  );
  useSyncUrlSearchHash({ enabled: readyToSyncUrlHash, hash: urlSearchHash });

  const activeQueryValueLabel = useMemo(() => {
    if (!activeQueryOption?.field) {
      return undefined;
    }
    return searchFieldLabels[activeQueryOption.field.key];
  }, [activeQueryOption, searchFieldLabels]);
  const activeQueryUsesSeriesBrowse = Boolean(
    seriesBrowseCapability?.field_key &&
    activeQueryOption?.source === 'provider-field' &&
    activeQueryOption.field?.key === seriesBrowseCapability.field_key &&
    activeQueryValue !== '' &&
    activeQueryValue !== false,
  );
  const activeQueryUsesListBrowse =
    activeQueryOption?.source === 'provider-field' &&
    activeQueryOption.field?.type === 'DynamicSelectSearchField' &&
    activeQueryValue !== '' &&
    activeQueryValue !== false;
  const effectiveMetadataSort = getEffectiveMetadataSort({
    currentSort: advancedFilters.sort,
    defaultSort: resolvedMetadataDefaultSort,
    sortOptions: resolvedMetadataSortOptions,
  });
  const visibleResultsSort =
    activeResultsSort ||
    (effectiveSearchMode === 'universal' ? effectiveMetadataSort : advancedFilters.sort);

  const getAppliedUniversalSort = useCallback(
    (sortOverride?: string) => {
      const requestedSort = sortOverride ?? effectiveMetadataSort;
      const seriesBrowseSort = seriesBrowseCapability?.sort ?? '';

      if (activeQueryUsesSeriesBrowse && seriesBrowseSort) {
        return seriesBrowseSort;
      }

      return requestedSort;
    },
    [activeQueryUsesSeriesBrowse, effectiveMetadataSort, seriesBrowseCapability?.sort],
  );

  const handleActiveQueryValueChange = useCallback(
    (value: string | number | boolean, label?: string) => {
      setGenreBrowse(null);
      // View Series is a temporary browse: the first edit starts a fresh search, so exit
      // the transient Series target and route the typed value to the user's normal target.
      if (
        seriesBrowseActiveRef.current &&
        seriesBrowseFieldKey &&
        activeQueryOption?.source === 'provider-field' &&
        activeQueryOption.field?.key === seriesBrowseFieldKey &&
        label === undefined
      ) {
        const fallbackOption =
          queryTargets.find((target) => target.key === fallbackQueryTarget) ?? queryTargets[0];
        resetSeriesBrowse();
        setQueryTargetOverride(null);
        const nextValue = typeof value === 'string' ? value : String(value ?? '');
        if (
          !fallbackOption ||
          fallbackOption.source === 'general' ||
          fallbackOption.source === 'manual' ||
          fallbackOption.source === 'direct-field'
        ) {
          setSearchInput(nextValue);
          return;
        }
        if (fallbackOption.field?.type === 'TextSearchField') {
          setSearchInput(nextValue);
          updateSearchFieldValue(fallbackOption.field.key, '');
          return;
        }
        if (fallbackOption.field) {
          updateSearchFieldValue(fallbackOption.field.key, value, label);
        }
        return;
      }

      if (
        !activeQueryOption ||
        activeQueryOption.source === 'general' ||
        activeQueryOption.source === 'manual' ||
        activeQueryOption.source === 'direct-field'
      ) {
        setSearchInput(typeof value === 'string' ? value : String(value ?? ''));
        return;
      }

      if (activeQueryOption.field) {
        if (activeQueryOption.field.type === 'TextSearchField') {
          if (label !== undefined) {
            // A failed series pick must not strand the search bar on a series that never
            // loaded: keep the full previous view so the search dispatch can roll back.
            if (
              activeQueryOption.field.key === 'series' ||
              activeQueryOption.field.key === seriesBrowseFieldKey
            ) {
              seriesPickReturnRef.current = {
                activeTarget: effectiveActiveQueryTarget,
                queryTargetOverride,
                searchInput,
                advancedFilters: { ...advancedFilters },
                activeResultsSort,
                genreBrowse: genreBrowse ? { ...genreBrowse } : null,
                searchFieldValues: { ...searchFieldValues },
                searchFieldLabels: { ...searchFieldLabels },
                seriesBrowseActive: seriesBrowseActiveRef.current,
                seriesBrowseFieldKey: seriesBrowseFieldKeyRef.current,
                results: {
                  books,
                  extras,
                  editions,
                  hasMore,
                  totalFound,
                  directTotalResults,
                  resultsSourceUrl,
                  resultsSourceTitle,
                },
                pagination: getPaginationState(),
              };
            }
            // A suggestion pick: store the canonical value + label without overwriting the
            // shared typed query, so switching Search By starts from the user's own text.
            updateSearchFieldValue(activeQueryOption.field.key, value, label);
          } else {
            // Typing replaces a picked suggestion, so clear the pick. The typed text lives in
            // searchInput; a stale label would be shown over it on every keystroke, and a stale
            // value would be sent by searches that fall back to the stored field values.
            setSearchInput(typeof value === 'string' ? value : String(value ?? ''));
            updateSearchFieldValue(activeQueryOption.field.key, '');
          }
          return;
        }
        updateSearchFieldValue(activeQueryOption.field.key, value, label);
      }
    },
    [
      activeQueryOption,
      activeResultsSort,
      advancedFilters,
      books,
      directTotalResults,
      effectiveActiveQueryTarget,
      extras,
      editions,
      fallbackQueryTarget,
      genreBrowse,
      getPaginationState,
      hasMore,
      queryTargets,
      queryTargetOverride,
      resetSeriesBrowse,
      resultsSourceTitle,
      resultsSourceUrl,
      searchFieldLabels,
      searchFieldValues,
      searchInput,
      seriesBrowseFieldKey,
      setSearchInput,
      totalFound,
      updateSearchFieldValue,
    ],
  );

  const handleContentTypeChange = useCallback(
    (nextContentType: ContentType) => {
      resetSeriesBrowse();
      setQueryTargetOverride(null);
      setContentType(nextContentType);
    },
    [resetSeriesBrowse, setContentType],
  );

  const handleCombinedModeChange = useCallback(
    (nextCombinedMode: boolean) => {
      resetSeriesBrowse();
      setQueryTargetOverride(null);
      setCombinedMode(nextCombinedMode);
    },
    [resetSeriesBrowse, setCombinedMode],
  );

  const saveSelfSettings = useCallback(
    async (settings: Record<string, unknown>) => {
      const authGeneration = authSessionGenerationRef.current;
      const authIdentity = getAuthIdentity();
      const isSameSession = () =>
        authGeneration === authSessionGenerationRef.current && getAuthIdentity() === authIdentity;
      if (authIsAdmin && isAuthenticated && username) {
        let adminUserId = adminSelfUserIdRef.current;
        let performedAdminLookup = false;
        if (adminUserId === null) {
          performedAdminLookup = true;
          try {
            const users = await getAdminUsers();
            if (!isSameSession()) {
              return;
            }
            const selfUser = users.find((user) => user.username === username);
            if (selfUser) {
              adminUserId = selfUser.id;
              adminSelfUserIdRef.current = selfUser.id;
            }
          } catch (error) {
            if (!isSameSession()) {
              return;
            }
            console.error('Admin user lookup failed:', error);
          }
        }
        if (adminUserId !== null) {
          if (!isSameSession()) {
            return;
          }
          if (performedAdminLookup) {
            // Binding the write to the session that authorized it: another tab can replace the
            // browser session while the admin lookup is in flight.
            if (authIdentity === null) {
              return;
            }
            const authCheck = await verifyAuthIdentity(authIdentity);
            if (!isSameSession()) {
              return;
            }
            if (authCheck === 'mismatch') {
              void refreshAuth();
              throw new Error('Could not verify the current session');
            }
            if (authCheck !== 'match') {
              throw new Error('Could not verify the current session');
            }
          }
          await updateAdminUser(adminUserId, { settings });
          return;
        }
      }
      if (!isSameSession()) {
        return;
      }
      await updateSelfUser({ settings });
    },
    [authIsAdmin, isAuthenticated, username, getAuthIdentity, verifyAuthIdentity, refreshAuth],
  );

  const handleSearchModeChange = useCallback(
    (nextMode: SearchMode) => {
      // Re-selecting the active mode (or one already queued) must not clear the results.
      if (nextMode === (latestSearchModeRef.current ?? effectiveSearchMode)) {
        return;
      }
      const previousCombinedMode = combinedMode;
      const previousContentType = contentType;
      const requestSeq = ++searchModeSeqRef.current;
      const authIdentity = getAuthIdentity();
      if (authIdentity === null) {
        return;
      }
      const authGeneration = authSessionGenerationRef.current;
      latestSearchModeRef.current = nextMode;
      resetSeriesBrowse();
      setQueryTargetOverride(null);
      resetSearchResultsState();
      setConfig((prev) => (prev ? { ...prev, search_mode: nextMode } : prev));
      if (nextMode !== 'universal') {
        setCombinedMode(false);
      }
      if (!authRequired) {
        // Auth-disabled deployments have no user profile to write to; keep the
        // optimistic choice usable for this session without calling /users/me.
        // There is no in-flight save, so do not let loadConfig treat this as pending.
        latestSearchModeRef.current = null;
        return;
      }
      // Queue behind any in-flight save so the server ends on the last click, and skip the
      // config reload for superseded clicks so the UI cannot flash back to an older mode.
      searchModeSaveChainRef.current = searchModeSaveChainRef.current
        .catch(() => undefined)
        .then(async () => {
          if (requestSeq !== searchModeSeqRef.current) return;
          if (authGeneration !== authSessionGenerationRef.current) return;
          if (getAuthIdentity() !== authIdentity) return;
          const authCheck = await verifyAuthIdentity(authIdentity);
          if (authCheck === 'mismatch') {
            void refreshAuth().then(() => {
              if (authGeneration !== authSessionGenerationRef.current) return;
              if (requestSeq !== searchModeSeqRef.current) return;
              latestSearchModeRef.current = null;
              void loadConfig('settings-saved');
            });
            return;
          }
          if (authCheck !== 'match') {
            throw new Error('Could not verify the current session');
          }
          if (requestSeq !== searchModeSeqRef.current) return;
          if (authGeneration !== authSessionGenerationRef.current) return;
          await saveSelfSettings({ SEARCH_MODE: nextMode });
          if (authGeneration !== authSessionGenerationRef.current) return;
          // The server has accepted this mode even if the follow-up config reload fails.
          confirmedSearchModeRef.current = nextMode;
          settingsSaveVersionRef.current += 1;
          if (requestSeq !== searchModeSeqRef.current) return;
          if (getAuthIdentity() !== authIdentity) return;
          latestSearchModeRef.current = null;
          // Do not make a newer queued click wait for this config reload.
          void loadConfig('settings-saved', { modeRequestSeq: requestSeq });
        })
        .catch((err) => {
          console.error('Failed to save search mode:', err);
          if (authGeneration !== authSessionGenerationRef.current) return;
          if (getAuthIdentity() !== authIdentity) return;
          if (requestSeq === searchModeSeqRef.current) {
            latestSearchModeRef.current = null;
            // Revert the optimistic choice right away (works offline too), then resync from
            // the server so a failed save can never leave the toggle stuck on an unsaved mode.
            setConfig((prev) =>
              prev ? { ...prev, search_mode: confirmedSearchModeRef.current } : prev,
            );
            if (nextMode !== 'universal') {
              restoreCombinedMode(previousContentType, previousCombinedMode);
            }
            showToast('Failed to save search mode', 'error');
            void loadConfig('settings-saved');
          }
        });
    },
    [
      loadConfig,
      resetSearchResultsState,
      resetSeriesBrowse,
      setCombinedMode,
      restoreCombinedMode,
      saveSelfSettings,
      combinedMode,
      contentType,
      showToast,
      getAuthIdentity,
      verifyAuthIdentity,
      refreshAuth,
      authRequired,
      effectiveSearchMode,
    ],
  );

  const handleMetadataProviderChange = useCallback(
    (provider: string) => {
      const authIdentity = getAuthIdentity();
      if (authIdentity === null) {
        return;
      }
      const applyConfiguredProviderKey = (key: string, value: string | null) => {
        if (key === 'METADATA_PROVIDER_COMBINED') {
          setConfiguredCombinedMetadataProvider(value);
        } else if (key === 'METADATA_PROVIDER_AUDIOBOOK') {
          setConfiguredAudiobookMetadataProvider(value);
        } else {
          setConfiguredMetadataProvider(value);
        }
      };
      let key = 'METADATA_PROVIDER';
      if (effectiveCombinedMode) {
        key = 'METADATA_PROVIDER_COMBINED';
      } else if (effectiveContentType === 'audiobook') {
        key = 'METADATA_PROVIDER_AUDIOBOOK';
      }
      const pendingProvider = pendingProviderByKeyRef.current[key];
      if (provider === (pendingProvider ?? effectiveMetadataProvider)) {
        return;
      }
      const authGeneration = authSessionGenerationRef.current;
      resetSeriesBrowse();
      setQueryTargetOverride(null);
      applyConfiguredProviderKey(key, provider);
      if (!authRequired) {
        // Auth-disabled deployments have no user profile to write to; keep the
        // optimistic choice usable for this session without calling /users/me.
        return;
      }
      // Sequence per settings key: rapid clicks on one provider list coalesce to the last
      // click, while a save for a different content type/combined key is never cancelled.
      const requestSeq = (providerSaveSeqRef.current[key] ?? 0) + 1;
      providerSaveSeqRef.current[key] = requestSeq;
      const isLatest = () => (providerSaveSeqRef.current[key] ?? 0) === requestSeq;
      pendingProviderByKeyRef.current[key] = provider;
      const clearPendingProvider = () => {
        if (authGeneration === authSessionGenerationRef.current && isLatest()) {
          delete pendingProviderByKeyRef.current[key];
        }
      };
      providerSaveChainRef.current = providerSaveChainRef.current
        .catch(() => undefined)
        .then(async () => {
          if (!isLatest()) return;
          if (authGeneration !== authSessionGenerationRef.current) return;
          if (getAuthIdentity() !== authIdentity) {
            clearPendingProvider();
            return;
          }
          const authCheck = await verifyAuthIdentity(authIdentity);
          if (authCheck === 'mismatch') {
            clearPendingProvider();
            void refreshAuth().then(() => {
              if (authGeneration !== authSessionGenerationRef.current) return;
              if (!isLatest()) return;
              void loadConfig('settings-saved');
            });
            return;
          }
          if (authCheck !== 'match') {
            throw new Error('Could not verify the current session');
          }
          if (!isLatest()) return;
          if (authGeneration !== authSessionGenerationRef.current) return;
          if (getAuthIdentity() !== authIdentity) {
            clearPendingProvider();
            return;
          }
          await saveSelfSettings({ [key]: provider });
          if (authGeneration !== authSessionGenerationRef.current) return;
          confirmedProviderByKeyRef.current[key] = provider;
          settingsSaveVersionRef.current += 1;
          if (!isLatest()) return;
          if (getAuthIdentity() !== authIdentity) {
            clearPendingProvider();
            return;
          }
          clearPendingProvider();
          void loadConfig('settings-saved');
        })
        .catch((err) => {
          console.error('Failed to save metadata provider:', err);
          if (authGeneration !== authSessionGenerationRef.current) return;
          if (getAuthIdentity() !== authIdentity) return;
          if (isLatest()) {
            clearPendingProvider();
            // Roll back the optimistic choice to the last confirmed provider for this key,
            // tell the user, and reconcile with the server.
            applyConfiguredProviderKey(key, confirmedProviderByKeyRef.current[key] ?? null);
            showToast('Failed to save metadata provider', 'error');
            void loadConfig('settings-saved');
          }
        });
    },
    [
      effectiveCombinedMode,
      effectiveContentType,
      effectiveMetadataProvider,
      loadConfig,
      saveSelfSettings,
      showToast,
      getAuthIdentity,
      verifyAuthIdentity,
      refreshAuth,
      authRequired,
      resetSeriesBrowse,
    ],
  );

  const buildCurrentSearchRequest = useCallback(
    (sortOverride?: string) => {
      if (genreBrowse) {
        const appliedSort = sortOverride ?? (activeResultsSort || 'popularity');
        const query = buildSearchQuery({
          searchInput: '',
          advancedFilters: { ...advancedFilters, sort: appliedSort },
          bookLanguages,
          defaultLanguage: defaultLanguageCodes,
          searchMode: effectiveSearchMode,
        });
        return {
          query,
          fieldValues: { genre: genreBrowse.value },
          providerOverride: genreBrowse.provider ?? effectiveMetadataProvider ?? undefined,
          appliedSort,
        };
      }
      const appliedSort =
        effectiveSearchMode === 'universal'
          ? getAppliedUniversalSort(sortOverride)
          : (sortOverride ?? advancedFilters.sort);
      const nextFilters =
        appliedSort === advancedFilters.sort && sortOverride === undefined
          ? advancedFilters
          : { ...advancedFilters, sort: appliedSort };

      if (effectiveSearchMode === 'direct') {
        const directFilters = {
          ...nextFilters,
          isbn: '',
          author: '',
          title: '',
        };

        if (activeQueryOption?.source === 'direct-field') {
          const nextValue =
            typeof activeQueryValue === 'string'
              ? activeQueryValue
              : String(activeQueryValue ?? '');
          if (activeQueryOption.key === 'isbn') {
            directFilters.isbn = nextValue;
          } else if (activeQueryOption.key === 'author') {
            directFilters.author = nextValue;
          } else if (activeQueryOption.key === 'title') {
            directFilters.title = nextValue;
          }
        }

        const query = buildSearchQuery({
          searchInput: activeQueryOption?.source === 'general' ? searchInput : '',
          advancedFilters: directFilters,
          bookLanguages,
          defaultLanguage: defaultLanguageCodes,
          searchMode: effectiveSearchMode,
        });

        return {
          query,
          fieldValues: {},
          providerOverride: undefined,
          appliedSort,
        };
      }

      const fieldValues =
        activeQueryOption?.source === 'provider-field' &&
        activeQueryOption.field &&
        activeQueryValue !== '' &&
        activeQueryValue !== false
          ? { [activeQueryOption.field.key]: activeQueryValue }
          : {};

      const query = buildSearchQuery({
        searchInput:
          activeQueryOption?.source === 'general' || activeQueryOption?.source === 'manual'
            ? searchInput
            : '',
        advancedFilters: nextFilters,
        bookLanguages,
        defaultLanguage: defaultLanguageCodes,
        searchMode: effectiveSearchMode,
      });

      return {
        query,
        fieldValues,
        providerOverride: effectiveMetadataProvider ?? undefined,
        appliedSort,
      };
    },
    [
      activeQueryOption,
      activeQueryValue,
      activeResultsSort,
      advancedFilters,
      bookLanguages,
      defaultLanguageCodes,
      effectiveMetadataProvider,
      effectiveSearchMode,
      genreBrowse,
      getAppliedUniversalSort,
      searchInput,
    ],
  );

  const buildInfoSearchReturn = useCallback(
    (): InfoSearchReturn => ({
      activeTarget: effectiveActiveQueryTarget,
      queryTargetOverride,
      searchInput,
      advancedFilters: { ...advancedFilters },
      activeResultsSort,
      genreBrowse: genreBrowse ? { ...genreBrowse } : null,
      searchFieldValues: { ...searchFieldValues },
      searchFieldLabels: { ...searchFieldLabels },
      seriesBrowseActive: seriesBrowseActiveRef.current,
      seriesBrowseFieldKey: seriesBrowseFieldKeyRef.current,
      results: {
        books,
        extras,
        editions,
        hasMore,
        totalFound,
        directTotalResults,
        resultsSourceUrl,
        resultsSourceTitle,
      },
      pagination: getPaginationState(),
    }),
    [
      activeResultsSort,
      advancedFilters,
      books,
      directTotalResults,
      effectiveActiveQueryTarget,
      extras,
      editions,
      genreBrowse,
      getPaginationState,
      hasMore,
      queryTargetOverride,
      resultsSourceTitle,
      resultsSourceUrl,
      searchFieldLabels,
      searchFieldValues,
      searchInput,
      totalFound,
    ],
  );

  const restoreInfoSearchState = useCallback(
    (snapshot: InfoSearchReturn) => {
      resetSeriesBrowse();
      if (snapshot.seriesBrowseActive && snapshot.seriesBrowseFieldKey) {
        seriesBrowseActiveRef.current = true;
        seriesBrowseFieldKeyRef.current = snapshot.seriesBrowseFieldKey;
      }
      setGenreBrowse(snapshot.genreBrowse ? { ...snapshot.genreBrowse } : null);
      setActiveQueryTarget(snapshot.activeTarget);
      setQueryTargetOverride(snapshot.queryTargetOverride);
      setSearchInput(snapshot.searchInput);
      setAdvancedFilters({ ...snapshot.advancedFilters });
      restoreSearchFields({ ...snapshot.searchFieldValues }, { ...snapshot.searchFieldLabels });
      setActiveResultsSort(snapshot.activeResultsSort);
      restoreResultsState({ ...snapshot.results, pagination: snapshot.pagination });
    },
    [
      resetSeriesBrowse,
      restoreResultsState,
      restoreSearchFields,
      setAdvancedFilters,
      setSearchInput,
    ],
  );

  const captureInfoSearchReturn = useCallback(() => {
    setInfoSearchReturn(buildInfoSearchReturn());
  }, [buildInfoSearchReturn]);

  // Handle "View Series" - trigger search with series field and series order sort
  const handleSearchSeries = useCallback(
    (seriesName: string, seriesId?: string) => {
      const seriesTarget = seriesBrowseTarget;
      const seriesFieldKey = seriesTarget?.field?.key;
      const seriesSort = seriesBrowseCapability?.sort;
      if (!seriesTarget || !seriesFieldKey || !seriesSort || infoSearchPending || isSearching) {
        return;
      }

      setGenreBrowse(null);
      captureInfoSearchReturn();
      pendingResultsScrollTopRef.current = true;

      if (activityDetailsOriginRef.current) {
        activityDetailsOriginRef.current = false;
        setDownloadsSidebarOpen(false);
      }

      // Close Info immediately so the tap feels instant; the results page shows its
      // loading state while the search + cover preload run in the background.
      const seriesFilters = { ...advancedFilters, sort: seriesSort };
      setActiveResultsSort(seriesSort);

      setActiveQueryTarget(seriesTarget.key);
      setQueryTargetOverride(seriesTarget.key);
      seriesBrowseActiveRef.current = true;
      seriesBrowseFieldKeyRef.current = seriesFieldKey;
      // Anchor the search bar to the series name so picking a different series later keeps
      // the original visible query instead of replacing it with the new series label.
      setSearchInput(seriesName);
      updateSearchFieldValue(seriesFieldKey, seriesId ? `id:${seriesId}` : seriesName, seriesName);

      const query = buildSearchQuery({
        searchInput: '',
        advancedFilters: seriesFilters,
        bookLanguages,
        defaultLanguage: defaultLanguageCodes,
        searchMode: effectiveSearchMode,
      });

      setInfoSearchPending(true);
      if (selectedBook) {
        setDetailsCloseRequest((request) => request + 1);
      } else {
        pendingResultsScrollTopRef.current = false;
        resetResultsScrollPosition();
      }
      runSearchWithPolicyRefresh({
        query,
        fieldValues: { [seriesFieldKey]: seriesId ? `id:${seriesId}` : seriesName },
        searchModeOverride: effectiveSearchMode,
        providerOverride: effectiveMetadataProvider ?? undefined,
        infoSearch: true,
        onSettled: () => {
          setReleaseBook(null);
          clearTracking();
          setInfoSearchPending(false);
        },
      });
    },
    [
      advancedFilters,
      bookLanguages,
      clearTracking,
      defaultLanguageCodes,
      effectiveMetadataProvider,
      effectiveSearchMode,
      captureInfoSearchReturn,
      infoSearchPending,
      isSearching,
      resetResultsScrollPosition,
      runSearchWithPolicyRefresh,
      selectedBook,
      seriesBrowseCapability?.sort,
      seriesBrowseTarget,
      setSearchInput,
      updateSearchFieldValue,
    ],
  );

  // Handle author links from Book Info: run a temporary author search (or General fallback).
  const handleSearchAuthor = useCallback(
    (authorName: string) => {
      const trimmedAuthor = authorName.trim();
      if (!trimmedAuthor) {
        return;
      }

      const authorTarget =
        queryTargets.find((target) => target.field?.key === 'author') ??
        queryTargets.find((target) => target.key === 'author');
      const fallbackTarget =
        queryTargets.find((target) => target.key === 'general') ?? queryTargets[0];
      const searchTarget = authorTarget ?? fallbackTarget;
      if (!searchTarget || infoSearchPending || isSearching) {
        return;
      }

      setGenreBrowse(null);
      captureInfoSearchReturn();
      pendingResultsScrollTopRef.current = true;

      if (activityDetailsOriginRef.current) {
        activityDetailsOriginRef.current = false;
        setDownloadsSidebarOpen(false);
      }

      resetSeriesBrowse();
      setActiveResultsSort('');
      setActiveQueryTarget(searchTarget.key);
      setQueryTargetOverride(searchTarget.key);
      setSearchInput(trimmedAuthor);

      const authorFieldKey =
        searchTarget.source === 'provider-field' ? searchTarget.field?.key : undefined;
      const usesAuthorField = Boolean(authorFieldKey);
      if (usesAuthorField && authorFieldKey) {
        updateSearchFieldValue(authorFieldKey, trimmedAuthor, trimmedAuthor);
      }

      let query: string;
      let fieldValues: Record<string, string> = {};
      if (effectiveSearchMode === 'direct') {
        const isDirectAuthor =
          searchTarget.source === 'direct-field' && searchTarget.key === 'author';
        query = buildSearchQuery({
          searchInput: isDirectAuthor ? '' : trimmedAuthor,
          advancedFilters: {
            ...advancedFilters,
            isbn: '',
            author: isDirectAuthor ? trimmedAuthor : '',
            title: '',
          },
          bookLanguages,
          defaultLanguage: defaultLanguageCodes,
          searchMode: effectiveSearchMode,
        });
      } else if (usesAuthorField && authorFieldKey) {
        query = buildSearchQuery({
          searchInput: '',
          advancedFilters,
          bookLanguages,
          defaultLanguage: defaultLanguageCodes,
          searchMode: effectiveSearchMode,
        });
        fieldValues = { [authorFieldKey]: trimmedAuthor };
      } else {
        query = buildSearchQuery({
          searchInput: trimmedAuthor,
          advancedFilters,
          bookLanguages,
          defaultLanguage: defaultLanguageCodes,
          searchMode: effectiveSearchMode,
        });
      }

      setInfoSearchPending(true);
      if (selectedBook) {
        setDetailsCloseRequest((request) => request + 1);
      } else {
        pendingResultsScrollTopRef.current = false;
        resetResultsScrollPosition();
      }
      runSearchWithPolicyRefresh({
        query,
        fieldValues,
        searchModeOverride: effectiveSearchMode,
        providerOverride: effectiveMetadataProvider ?? undefined,
        infoSearch: true,
        onSettled: () => {
          setReleaseBook(null);
          clearTracking();
          setInfoSearchPending(false);
        },
      });
    },
    [
      advancedFilters,
      bookLanguages,
      clearTracking,
      defaultLanguageCodes,
      effectiveMetadataProvider,
      effectiveSearchMode,
      captureInfoSearchReturn,
      infoSearchPending,
      isSearching,
      queryTargets,
      resetResultsScrollPosition,
      resetSeriesBrowse,
      runSearchWithPolicyRefresh,
      selectedBook,
      setSearchInput,
      updateSearchFieldValue,
    ],
  );

  const handleGenreSelect = useCallback(
    (value: string, label: string) => {
      if (effectiveSearchMode !== 'universal' || !value) {
        return;
      }
      setInfoSearchReturn(null);
      const provider = effectiveMetadataProvider ?? undefined;
      genreBrowseGuardRef.current = { provider, contentType: effectiveContentType };
      setGenreBrowse({ value, label, provider });
      resetSeriesBrowse();
      setDetailsStack([]);
      setDetailsDirection(null);
      setSelectedBook(null);
      setReleaseBook(null);
      clearTracking();
      setActiveResultsSort('popularity');
      setAdvancedFilters((prev) => ({ ...prev, sort: 'popularity' }));
      setSearchInput('');
      setActiveQueryTarget('general');
      setQueryTargetOverride('general');
      const query = buildSearchQuery({
        searchInput: '',
        advancedFilters: { ...advancedFilters, sort: 'popularity' },
        bookLanguages,
        defaultLanguage: defaultLanguageCodes,
        searchMode: effectiveSearchMode,
      });
      runSearchWithPolicyRefresh({
        query,
        fieldValues: { genre: value },
        searchModeOverride: effectiveSearchMode,
        providerOverride: provider,
      });
    },
    [
      advancedFilters,
      bookLanguages,
      clearTracking,
      defaultLanguageCodes,
      effectiveMetadataProvider,
      effectiveContentType,
      effectiveSearchMode,
      resetSeriesBrowse,
      runSearchWithPolicyRefresh,
      setAdvancedFilters,
      setSearchInput,
    ],
  );

  const canSearchSeriesForBook = useCallback(
    (book: Book | null): boolean => {
      if (!book?.provider || !book.series_name) {
        return false;
      }

      if (
        !seriesBrowseCapability?.sort ||
        !seriesBrowseTarget?.field ||
        !activeMetadataConfig?.provider
      ) {
        return false;
      }

      return book.provider === activeMetadataConfig.provider;
    },
    // `activeMetadataConfig` whole: the body reads `.provider` off it unguarded on
    // the last line, so that object is the dependency the compiler infers.
    [activeMetadataConfig, seriesBrowseCapability?.sort, seriesBrowseTarget?.field],
  );

  const handleManualSearch = useCallback(() => {
    const trimmed = searchInput.trim();
    if (!trimmed) return;
    const manualId = `manual_${Date.now()}`;
    const syntheticBook: Book = {
      id: manualId,
      title: trimmed,
      author: '',
      provider: 'manual',
      provider_id: manualId,
      search_title: trimmed,
    };
    setReleaseBook(syntheticBook);
  }, [searchInput]);

  // Unified search dispatch: intercepts manual search mode, otherwise runs normal search
  const handleSearchDispatch = useCallback(() => {
    if (activeQueryOption?.source === 'manual') {
      handleManualSearch();
      return;
    }
    setInfoSearchReturn(null);
    const request = buildCurrentSearchRequest();
    const shouldPersistAppliedSort = !(
      effectiveSearchMode === 'universal' &&
      activeQueryUsesSeriesBrowse &&
      request.appliedSort === seriesBrowseCapability?.sort
    );

    if (shouldPersistAppliedSort && request.appliedSort !== advancedFilters.sort) {
      updateAdvancedFilters({ sort: request.appliedSort });
    }
    setActiveResultsSort(request.appliedSort);
    const rollbackSnapshot = seriesPickReturnRef.current;
    seriesPickReturnRef.current = null;
    runSearchWithPolicyRefresh({
      query: request.query,
      fieldValues: request.fieldValues,
      searchModeOverride: effectiveSearchMode,
      providerOverride: request.providerOverride,
      sort: advancedFilters.sort,
      silentFailure: rollbackSnapshot !== null,
      onSettled: (succeeded) => {
        if (!succeeded && rollbackSnapshot) {
          restoreInfoSearchState(rollbackSnapshot);
          showToast("Couldn't load that series", 'error');
        }
      },
    });
  }, [
    activeQueryOption,
    advancedFilters.sort,
    activeQueryUsesSeriesBrowse,
    buildCurrentSearchRequest,
    effectiveSearchMode,
    handleManualSearch,
    restoreInfoSearchState,
    runSearchWithPolicyRefresh,
    seriesBrowseCapability?.sort,
    showToast,
    updateAdvancedFilters,
  ]);

  const isBrowseFulfilMode = fulfillingRequest !== null;
  const activeReleaseBook = fulfillingRequest?.book ?? releaseBook;
  const activeReleaseContentType =
    fulfillingRequest?.contentType ?? effectiveCombinedState?.phase ?? effectiveContentType;
  const combinedSelectionPhases = effectiveCombinedState
    ? getCombinedSelectionPhases(effectiveCombinedState)
    : [];
  const combinedCurrentStep = effectiveCombinedState
    ? combinedSelectionPhases.indexOf(effectiveCombinedState.phase) + 1
    : 0;
  const combinedIsFinalStep = effectiveCombinedState
    ? combinedSelectionPhases[combinedSelectionPhases.length - 1] === effectiveCombinedState.phase
    : false;
  const combinedHasPreviousStep = effectiveCombinedState
    ? combinedSelectionPhases.indexOf(effectiveCombinedState.phase) > 0
    : false;
  const usePinnedMainScrollContainer =
    downloadsSidebarOpen && isDesktopViewport && sidebarPinnedOpen;

  useDependencyEffect(() => {
    infoSearchTokenRef.current += 1;
    setInfoSearchPending(false);
    setInfoSearchReturn(null);
  }, [effectiveContentType, effectiveSearchMode, effectiveMetadataProvider]);

  const handleInfoSearchBack = useCallback(() => {
    const snapshot = infoSearchReturn;
    if (!snapshot) {
      return;
    }
    infoSearchTokenRef.current += 1;
    setInfoSearchPending(false);
    setInfoSearchReturn(null);
    restoreInfoSearchState(snapshot);
  }, [infoSearchReturn, restoreInfoSearchState]);

  const handleGoHome = useCallback(() => {
    infoSearchTokenRef.current += 1;
    setInfoSearchPending(false);
    consumeOverlayBackSentinelForNavigation();
    setInfoSearchReturn(null);
    setGenreBrowse(null);
    handleResetSearch(config);
    resetSeriesBrowse();
    setActiveQueryTarget('general');
    setQueryTargetOverride('general');
    setActiveResultsSort('');
  }, [config, handleResetSearch, resetSeriesBrowse]);

  // Results are a deeper view than home: browser/Android Back returns to the initial
  // search screen, while any open overlay keeps higher priority and closes first.
  useBackButtonHandler(hasResults, 10, handleGoHome);
  // An Author / View series search opened from Info returns to the previous results
  // instead of the home screen when Back is pressed.
  useBackButtonHandler(infoSearchReturn !== null, 20, handleInfoSearchBack);

  const handleReleaseModalClose = useCallback(() => {
    setReleaseLayerAboveDetails(false);
    if (isBrowseFulfilMode) {
      setFulfillingRequest(null);
      return;
    }
    setCombinedState(null);
    setReleaseBook(null);
  }, [isBrowseFulfilMode]);

  let pendingOnBehalfTitle = '';
  if (effectivePendingOnBehalfDownload) {
    if (
      effectivePendingOnBehalfDownload.type === 'book' ||
      effectivePendingOnBehalfDownload.type === 'combined'
    ) {
      pendingOnBehalfTitle = effectivePendingOnBehalfDownload.book.title || 'Untitled';
    } else {
      pendingOnBehalfTitle =
        effectivePendingOnBehalfDownload.release.title ||
        effectivePendingOnBehalfDownload.book.title ||
        'Untitled';
    }
  }
  const pendingOnBehalfUserName = effectivePendingOnBehalfDownload
    ? formatActingAsUserName(effectivePendingOnBehalfDownload.actingAsUser)
    : '';

  // Direct-mode filters, rendered inside the search options menu (direct mode only).
  const searchFiltersContent = (
    <AdvancedFilters
      visible
      bookLanguages={bookLanguages}
      defaultLanguage={defaultLanguageCodes}
      filters={advancedFilters}
      onFiltersChange={updateAdvancedFilters}
      formClassName="grid grid-cols-1 gap-3 @sm:grid-cols-3"
      renderWrapper={(form) => form}
      positionStrategy="fixed"
    />
  );

  const mainAppContent = (
    <SearchModeProvider searchMode={effectiveSearchMode}>
      <div ref={headerRef} className="fixed top-0 right-0 left-0 z-40">
        <Header
          calibreWebUrl={config?.calibre_web_url || ''}
          audiobookLibraryUrl={config?.audiobook_library_url || ''}
          debug={(config?.debug || false) && authIsAdmin}
          logoUrl={logoUrl}
          showSearch={!isInitialState}
          searchInput={activeQueryValue}
          searchInputLabel={activeQueryValueLabel}
          typedQuery={searchInput}
          onSearchChange={handleActiveQueryValueChange}
          onDownloadsClick={toggleDownloadsSidebar}
          onSettingsClick={handleSettingsClick}
          isAdmin={requestRoleIsAdmin}
          canAccessSettings={isAuthenticated}
          username={username}
          displayName={displayName}
          avatarPath={avatarPath}
          actingAsUser={effectiveActingAsUser}
          onActingAsUserChange={setActingAsUser}
          adminUsers={availableActingAsUsers}
          isAdminUsersLoading={isAdminUsersLoading}
          adminUsersError={adminUsersError}
          hasLoadedAdminUsers={hasLoadedAdminUsers}
          onLoadAdminUsers={loadAdminUsers}
          statusCounts={statusCounts}
          onLogoClick={handleGoHome}
          authRequired={authRequired}
          isAuthenticated={isAuthenticated}
          onLogout={() => {
            void handleLogoutWithCleanup();
          }}
          onSearch={handleSearchDispatch}
          onSearchModeChange={handleSearchModeChange}
          metadataProviders={metadataProviders}
          activeMetadataProvider={effectiveMetadataProvider}
          onMetadataProviderChange={handleMetadataProviderChange}
          searchFiltersContent={searchFiltersContent}
          isLoading={isSearching}
          onShowToast={showToast}
          onRemoveToast={removeToast}
          contentType={effectiveContentType}
          onContentTypeChange={handleContentTypeChange}
          allowedContentTypes={allowedContentTypes}
          combinedMode={effectiveCombinedMode}
          combinedModeLocked={combinedModeLocked}
          onCombinedModeChange={combinedModeAllowed ? handleCombinedModeChange : undefined}
          queryTargets={queryTargets}
          activeQueryTarget={effectiveActiveQueryTarget}
          onQueryTargetChange={handleQueryTargetChange}
          activeQueryField={activeQueryField}
        />
      </div>

      <div
        data-app-scroll-container
        className={`flex flex-col${
          usePinnedMainScrollContainer ? ' min-h-0 overflow-y-auto overscroll-y-contain' : ' flex-1'
        }`}
        style={
          usePinnedMainScrollContainer
            ? {
                position: 'fixed',
                top: `${headerHeight}px`,
                bottom: 0,
                left: 0,
                right: usePinnedMainScrollContainer && !pinnedSidebarHasRoom ? '25rem' : 0,
                zIndex: 20,
              }
            : { paddingTop: `${headerHeight}px` }
        }
      >
        {!isInitialState && effectiveActiveQueryTarget === 'manual' && (
          <p className="px-4 pt-2 text-xs opacity-50 sm:px-6 lg:ml-16 lg:px-8">
            Manual search queries release sources directly. Some sources may return limited
            metadata, which can affect file naming templates.
          </p>
        )}

        <main
          className="relative mx-auto w-full max-w-7xl px-4 pt-2 pb-3 sm:px-6 sm:pt-3 sm:pb-6 lg:px-8"
          style={
            usePinnedMainScrollContainer
              ? { display: 'block', flex: '0 0 auto', minHeight: 0 }
              : undefined
          }
        >
          <SearchSection
            onSearch={handleSearchDispatch}
            isLoading={isSearching}
            isInitialState={isInitialState}
            searchPageTitle={config?.search_page_title || 'Shelfmark'}
            logoUrl={logoUrl}
            queryValue={activeQueryValue}
            queryValueLabel={activeQueryValueLabel}
            typedQuery={searchInput}
            onQueryValueChange={handleActiveQueryValueChange}
            queryTargets={queryTargets}
            activeQueryTarget={effectiveActiveQueryTarget}
            onQueryTargetChange={handleQueryTargetChange}
            onSearchModeChange={handleSearchModeChange}
            genreOptions={effectiveSearchMode === 'universal' ? genreOptions : []}
            onGenreSelect={handleGenreSelect}
            metadataProviders={metadataProviders}
            activeMetadataProvider={effectiveMetadataProvider}
            onMetadataProviderChange={handleMetadataProviderChange}
            filtersContent={searchFiltersContent}
            contentType={effectiveContentType}
            onContentTypeChange={handleContentTypeChange}
            allowedContentTypes={allowedContentTypes}
            combinedMode={effectiveCombinedMode}
            combinedModeLocked={combinedModeLocked}
            onCombinedModeChange={combinedModeAllowed ? handleCombinedModeChange : undefined}
            activeQueryField={activeQueryField}
            isAdmin={requestRoleIsAdmin}
          />

          <ResultsSection
            books={books}
            extras={extras}
            editions={editions}
            visible={hasResults}
            onDetails={handleShowDetails}
            onDownload={handleDownload}
            onGetReleases={handleGetReleases}
            getButtonState={getDirectActionButtonState}
            getUniversalButtonState={getUniversalActionButtonState}
            toolbarStart={
              genreBrowse ? (
                <button
                  type="button"
                  onClick={handleGoHome}
                  aria-label={`Clear genre ${genreBrowse.label}`}
                  className="press-hover-action animate-pop-up inline-flex h-9 max-w-full min-w-0 items-center gap-1.5 rounded-full border border-(--border-muted) bg-(--bg-soft) px-2.5 text-xs font-medium text-emerald-700 transition-none focus:outline-hidden focus-visible:ring-2 focus-visible:ring-emerald-500/50 sm:text-sm dark:text-emerald-300"
                >
                  <span className="min-w-0 truncate">{genreBrowse.label}</span>
                  <svg
                    xmlns="http://www.w3.org/2000/svg"
                    fill="none"
                    viewBox="0 0 24 24"
                    strokeWidth={1.5}
                    stroke="currentColor"
                    aria-hidden="true"
                    className="h-4 w-4 shrink-0"
                  >
                    <path strokeLinecap="round" strokeLinejoin="round" d="M6 18 18 6M6 6l12 12" />
                  </svg>
                </button>
              ) : undefined
            }
            sortValue={visibleResultsSort}
            showSortControl={
              !activeQueryUsesSeriesBrowse && !activeQueryUsesListBrowse && !resultsSourceUrl
            }
            onSortChange={(value) => {
              const request = buildCurrentSearchRequest(value);
              const shouldPersistAppliedSort = !(
                effectiveSearchMode === 'universal' &&
                activeQueryUsesSeriesBrowse &&
                request.appliedSort === seriesBrowseCapability?.sort
              );
              if (shouldPersistAppliedSort) {
                updateAdvancedFilters({ sort: request.appliedSort });
              }
              setActiveResultsSort(request.appliedSort);

              // "Most downloads" is a client-side sort — just re-sort existing books
              if (request.appliedSort === 'downloads' && effectiveSearchMode === 'direct') {
                reSortByDownloads();
                return;
              }

              runSearchWithPolicyRefresh({
                query: request.query,
                fieldValues: request.fieldValues,
                searchModeOverride: effectiveSearchMode,
                providerOverride: request.providerOverride,
                sort: request.appliedSort,
              });
            }}
            metadataSortOptions={resolvedMetadataSortOptions}
            hasMore={hasMore}
            isLoadingMore={isLoadingMore}
            onLoadMore={() => {
              void loadMore(config, effectiveSearchMode);
            }}
            totalFound={totalFound}
            directTotalResults={directTotalResults}
            onShowToast={showToast}
            resultsSourceUrl={resultsSourceUrl}
            pendingRequests={pendingRequests}
            entryAnimation={genreBrowse ? 'genre' : undefined}
            isLoading={isSearching}
          />

          {selectedBook && (
            <Suspense fallback={null}>
              <DetailsModal
                book={selectedBook}
                pendingRequests={pendingRequests}
                onClose={handleDetailsClose}
                closeRequest={detailsCloseRequest}
                onBack={detailsStack.length > 0 ? handleDetailsBack : undefined}
                transitionDirection={detailsDirection}
                suppressEscape={Boolean(releaseBook) && releaseLayerAboveDetails}
                onDownload={handleDownload}
                onShowToast={showToast}
                onFindDownloads={(book) => {
                  similarBookRequestSeqRef.current += 1;
                  setDetailsStack([]);
                  setDetailsDirection(null);
                  if (releaseBook?.id === book.id) {
                    // Info was opened from Releases; close Info to reveal the existing panel.
                    setSelectedBook(null);
                    setReleaseLayerAboveDetails(false);
                    return;
                  }
                  void handleGetReleases(book, { fromInfo: true });
                }}
                onSearchSeries={
                  canSearchSeriesForBook(selectedBook) ? handleSearchSeries : undefined
                }
                onSearchAuthor={handleSearchAuthor}
                onOpenSimilarBook={handleOpenSimilarBook}
                buttonState={
                  isMetadataBook(selectedBook)
                    ? getUniversalActionButtonState(selectedBook.id)
                    : getDirectActionButtonState(selectedBook.id)
                }
                showReleaseSourceLinks={config?.show_release_source_links !== false}
              />
            </Suspense>
          )}

          {activeReleaseBook && (
            <Suspense fallback={null}>
              <ReleaseModal
                book={activeReleaseBook}
                onClose={handleReleaseModalClose}
                onDownload={isBrowseFulfilMode ? handleBrowseFulfilDownload : handleReleaseDownload}
                onRequestRelease={isBrowseFulfilMode ? undefined : handleReleaseRequest}
                onRequestBook={
                  canRequestBookFromReleaseModal({
                    isBrowseFulfilMode,
                    isAdmin: requestRoleIsAdmin,
                    requestsEnabled: requestsPolicyEnabled,
                    allowBookRequestWithDownload,
                    bookRequestMode: getSourceMode('*', activeReleaseContentType),
                  })
                    ? handleReleaseBookRequest
                    : undefined
                }
                getPolicyModeForSource={
                  isBrowseFulfilMode ? () => 'download' : (source, ct) => getSourceMode(source, ct)
                }
                supportedFormats={supportedFormats}
                supportedAudiobookFormats={config?.supported_audiobook_formats || []}
                contentType={activeReleaseContentType}
                defaultLanguages={defaultLanguageCodes}
                bookLanguages={bookLanguages}
                currentStatus={statusForButtonState}
                defaultReleaseSource={config?.default_release_source}
                defaultAudiobookReleaseSource={config?.default_release_source_audiobook}
                searchAllSources={config?.search_all_release_sources === true}
                onSearchSeries={
                  isBrowseFulfilMode || !canSearchSeriesForBook(activeReleaseBook)
                    ? undefined
                    : handleSearchSeries
                }
                defaultShowManualQuery={
                  isBrowseFulfilMode || activeReleaseBook?.provider === 'manual'
                }
                isRequestMode={isBrowseFulfilMode || activeReleaseBook?.provider === 'manual'}
                showReleaseSourceLinks={config?.show_release_source_links !== false}
                overlayZIndex={releaseLayerAboveDetails && selectedBook ? 1020 : 1000}
                onDownloadSuccess={dismissDetailsBehindRelease}
                onShowToast={showToast}
                onOpenDetails={(book) => {
                  activityDetailsOriginRef.current = false;
                  setReleaseLayerAboveDetails(false);
                  const requestSeq = similarBookRequestSeqRef.current + 1;
                  similarBookRequestSeqRef.current = requestSeq;
                  setDetailsStack([]);
                  setDetailsDirection(null);
                  void preloadBookDetailsCovers(book).then(() => {
                    if (requestSeq === similarBookRequestSeqRef.current) {
                      setSelectedBook(book);
                    }
                  });
                }}
                suppressEscape={
                  Boolean(pendingRequestPayload) ||
                  (Boolean(selectedBook) && !releaseLayerAboveDetails)
                }
                combinedMode={
                  effectiveCombinedState
                    ? {
                        phase: effectiveCombinedState.phase,
                        stepLabel: `Step ${combinedCurrentStep} of ${combinedSelectionPhases.length} — Select ${effectiveCombinedState.phase === 'ebook' ? 'book' : 'audiobook'}`,
                        ebookMode: effectiveCombinedState.ebookMode,
                        audiobookMode: effectiveCombinedState.audiobookMode,
                        stagedEbookRelease: effectiveCombinedState.stagedEbook?.release ?? null,
                        stagedAudiobookRelease: effectiveCombinedState.stagedAudiobook ?? null,
                        onNext: !combinedIsFinalStep ? handleCombinedNext : undefined,
                        onBack: combinedHasPreviousStep ? handleCombinedBack : undefined,
                        onClearSelection: handleCombinedClearSelection,
                        onDownload: combinedIsFinalStep
                          ? (release) => {
                              void handleCombinedDownload(release);
                            }
                          : undefined,
                      }
                    : null
                }
              />
            </Suspense>
          )}

          {pendingRequestPayload && (
            <Suspense fallback={null}>
              <RequestConfirmationModal
                payload={pendingRequestPayload}
                extraPayloads={pendingRequestExtraPayloads}
                allowNotes={allowRequestNotes}
                onConfirm={handleConfirmRequest}
                onClose={() => {
                  setPendingRequestPayload(null);
                  setPendingRequestExtraPayloads([]);
                  setPendingRequestFromReleaseModal(false);
                }}
              />
            </Suspense>
          )}

          {effectivePendingOnBehalfDownload && (
            <Suspense fallback={null}>
              <OnBehalfConfirmationModal
                isOpen={Boolean(effectivePendingOnBehalfDownload)}
                actingAsName={pendingOnBehalfUserName}
                itemTitle={pendingOnBehalfTitle}
                onConfirm={handleConfirmOnBehalfDownload}
                onClose={() => setPendingOnBehalfDownload(null)}
              />
            </Suspense>
          )}
        </main>

        <div className={usePinnedMainScrollContainer ? 'mt-auto' : undefined}>
          <Footer
            buildVersion={config?.build_version}
            releaseVersion={config?.release_version}
            debug={config?.debug}
          />
        </div>
      </div>

      {(activitySidebarMounted || downloadsSidebarOpen) && (
        <Suspense fallback={null}>
          <ActivitySidebar
            isOpen={downloadsSidebarOpen}
            onClose={() => setDownloadsSidebarOpen(false)}
            status={activitySidebarStatus}
            isAdmin={requestRoleIsAdmin}
            onClearCompleted={handleClearCompleted}
            onCancel={(id) => {
              void handleCancel(id);
            }}
            onRetry={(id) => {
              void handleRetry(id);
            }}
            onDownloadDismiss={handleDownloadDismiss}
            onShowBookDetails={handleActivityBookDetails}
            canOpenBookDetails={canOpenMetadataBookDetails}
            showToast={showToast}
            suppressEscape={Boolean(selectedBook)}
            requestItems={requestItems}
            dismissedItemKeys={dismissedActivityKeys}
            historyItems={historyItems}
            historyLoaded={activityHistoryLoaded}
            historyHasMore={activityHistoryHasMore}
            historyLoading={activityHistoryLoading}
            onHistoryLoadMore={handleActivityHistoryLoadMore}
            onClearHistory={handleClearHistory}
            onActiveTabChange={handleActivityTabChange}
            pendingRequestCount={pendingRequestCount}
            showRequestsTab={showRequestsTab}
            isRequestsLoading={isActivitySnapshotLoading}
            onRequestCancel={handleRequestCancel}
            onRequestApprove={requestRoleIsAdmin ? handleRequestApprove : undefined}
            onRequestReject={requestRoleIsAdmin ? handleRequestReject : undefined}
            onRequestReopen={requestRoleIsAdmin ? handleRequestReopen : undefined}
            onRequestDismiss={showRequestsTab ? handleRequestDismiss : undefined}
            onPinnedOpenChange={setSidebarPinnedOpen}
            pinnedTopOffset={headerHeight}
            onOpenSeriesGaps={
              requestRoleIsAdmin || !authRequired ? () => setSeriesGapsOpen(true) : undefined
            }
          />
        </Suspense>
      )}

      <ToastContainer toasts={toasts} />

      {settingsOpen && (
        <Suspense fallback={null}>
          <SettingsModal
            isOpen={settingsOpen}
            authMode={authMode}
            onClose={() => setSettingsOpen(false)}
            onShowToast={showToast}
            onSettingsSaved={handleSettingsSaved}
            onRefreshAuth={refreshAuth}
          />
        </Suspense>
      )}

      {selfSettingsOpen && (
        <Suspense fallback={null}>
          <SelfSettingsModal
            isOpen={selfSettingsOpen}
            onClose={() => setSelfSettingsOpen(false)}
            onShowToast={showToast}
            onSettingsSaved={handleSettingsSaved}
          />
        </Suspense>
      )}

      {seriesGapsOpen && (
        <Suspense fallback={null}>
          <SeriesGapModal
            isOpen={seriesGapsOpen}
            onClose={() => setSeriesGapsOpen(false)}
            onShowToast={showToast}
            onRequested={() => {
              void refreshActivitySnapshot();
            }}
          />
        </Suspense>
      )}

      {/* Auto-show banner on startup for users without config */}
      {config && <ConfigSetupBanner settingsEnabled={config.settings_enabled} />}

      {/* Controlled banner shown when clicking settings without config */}
      <ConfigSetupBanner
        isOpen={configBannerOpen}
        onClose={() => setConfigBannerOpen(false)}
        onContinue={() => {
          setConfigBannerOpen(false);
          if (authIsAdmin) {
            void primeUsersCache();
            void primeSettingsCache();
            setSettingsOpen(true);
          } else {
            setSelfSettingsOpen(true);
          }
        }}
      />

      {/* Onboarding wizard shown on first run */}
      {onboardingOpen && (
        <Suspense fallback={null}>
          <OnboardingModal
            isOpen={onboardingOpen}
            onClose={() => setOnboardingOpen(false)}
            onComplete={() => {
              void loadConfig('settings-saved');
            }}
            onShowToast={showToast}
          />
        </Suspense>
      )}
    </SearchModeProvider>
  );

  const visuallyHiddenStyle: CSSProperties = {
    position: 'absolute',
    width: '1px',
    height: '1px',
    padding: 0,
    margin: '-1px',
    overflow: 'hidden',
    clip: 'rect(0, 0, 0, 0)',
    whiteSpace: 'nowrap',
    border: 0,
  };
  const authenticatedBootstrapKey =
    authChecked && isAuthenticated ? `${username ?? 'authenticated'}:${String(authIsAdmin)}` : null;
  const authenticatedBootstrap = authenticatedBootstrapKey ? (
    <AuthenticatedAppBootstrap
      key={authenticatedBootstrapKey}
      refreshStatus={fetchStatus}
      refreshRequestPolicy={refreshRequestPolicy}
      refreshActivitySnapshot={refreshActivitySnapshot}
      loadConfig={loadConfig}
    />
  ) : null;
  const adminSettingsWarmupKey =
    authChecked && isAuthenticated && authIsAdmin && config?.settings_enabled
      ? `${username ?? 'authenticated'}:settings-warmup`
      : null;
  const adminSettingsWarmup = adminSettingsWarmupKey ? (
    <AdminSettingsWarmupMount key={adminSettingsWarmupKey} />
  ) : null;
  // A `search_by` deep link can name a metadata provider field that isn't in queryTargets
  // until the search-fields fetch resolves. Bootstrapping before then runs the search
  // against the wrong target *and* lets the sync effect rewrite the shared hash without
  // `search_by`, so hold the one-shot mount until the fields have settled (the session
  // resolves to null on failure, so this can't hang).
  const searchFieldsSettled =
    metadataConfigSessionKey === null ||
    activeMetadataConfigState?.sessionKey === metadataConfigSessionKey;
  const awaitingSearchByTarget = Boolean(
    parsedParams?.searchBy && !findQueryTarget(queryTargets, parsedParams.searchBy),
  );
  const urlSearchBootstrapMount =
    wasProcessed &&
    parsedParams &&
    config &&
    !hasExecutedUrlSearchBootstrap &&
    (searchFieldsSettled || !awaitingSearchByTarget) ? (
      <UrlSearchBootstrapMount
        key={urlSearchNonce}
        parsedParams={parsedParams}
        config={config}
        contentType={contentType}
        combinedMode={combinedMode}
        combinedModeAllowed={combinedModeAllowed}
        queryTargets={queryTargets}
        advancedFilters={advancedFilters}
        resolvedMetadataDefaultSort={resolvedMetadataDefaultSort}
        resolvedMetadataSortOptions={resolvedMetadataSortOptions}
        setContentType={setContentType}
        setCombinedMode={setCombinedMode}
        setSearchInput={setSearchInput}
        setAdvancedFilters={setAdvancedFilters}
        setActiveQueryTarget={(value) => {
          // Deep links set a transient override, never the user's remembered provider target.
          setActiveQueryTarget(value);
          setQueryTargetOverride(value);
        }}
        setGenreBrowse={(value) => {
          setGenreBrowse(value);
          genreBrowseGuardRef.current = value
            ? {
                provider: value.provider ?? effectiveMetadataProvider ?? undefined,
                contentType: value.contentType ?? contentType,
              }
            : null;
        }}
        setSearchFieldValue={updateSearchFieldValue}
        runSearchWithPolicyRefresh={runSearchWithPolicyRefresh}
        onComplete={() => {
          urlSearchBootstrapAppliedRef.current = true;
          setHasExecutedUrlSearchBootstrap(true);
        }}
      />
    ) : null;
  const metadataConfigSession = metadataConfigSessionKey ? (
    <MetadataConfigSession
      key={metadataConfigSessionKey}
      contentType={effectiveContentType}
      metadataProvider={effectiveMetadataProvider}
      onResolved={(nextConfig) => {
        setActiveMetadataConfigState({
          sessionKey: metadataConfigSessionKey,
          config: nextConfig,
        });
      }}
    />
  ) : null;
  // Prefetch every enabled provider's search fields for this content type so switching
  // providers in the menu never collapses/pops the Search by targets while config loads.
  const precacheSearchFields = useCallback((scope: string, fields: MetadataSearchField[]) => {
    setSearchFieldsByScope((prev) => {
      const existing = prev[scope];
      if (existing && sameMetadataSearchFields(existing, fields)) {
        return prev;
      }
      return { ...prev, [scope]: fields };
    });
  }, []);
  const prefetchProviders =
    isAuthenticated && effectiveSearchMode === 'universal'
      ? metadataProviders.filter((provider) => provider.enabled).map((provider) => provider.name)
      : [];
  const metadataConfigPrefetch =
    prefetchProviders.length > 0 ? (
      <MetadataConfigPrefetch
        key={prefetchProviders.join(',')}
        contentType={effectiveContentType}
        metadataProviders={prefetchProviders}
        skipProvider={effectiveMetadataProvider}
        cachedScopes={searchFieldsByScope}
        onResolved={precacheSearchFields}
      />
    ) : null;

  if (!authChecked) {
    return (
      <>
        {authenticatedBootstrap}
        {adminSettingsWarmup}
        {metadataConfigSession}
        {metadataConfigPrefetch}
        {urlSearchBootstrapMount}
        <div aria-live="polite" style={visuallyHiddenStyle}>
          Checking authentication…
        </div>
      </>
    );
  }

  // Wait for config to load before rendering main UI to prevent flicker
  if (isAuthenticated && !config) {
    return (
      <>
        {authenticatedBootstrap}
        {adminSettingsWarmup}
        {metadataConfigSession}
        {metadataConfigPrefetch}
        {urlSearchBootstrapMount}
        <div aria-live="polite" style={visuallyHiddenStyle}>
          Loading configuration…
        </div>
      </>
    );
  }

  const shouldRedirectFromLogin = !authRequired || isAuthenticated;
  const postLoginPath = getReturnToFromSearch(location.search);
  const loginRedirectPath = buildLoginRedirectPath(location);
  const appElement =
    authRequired && !isAuthenticated ? <Navigate to={loginRedirectPath} replace /> : mainAppContent;

  return (
    <>
      {authenticatedBootstrap}
      {adminSettingsWarmup}
      {metadataConfigSession}
      {metadataConfigPrefetch}
      {urlSearchBootstrapMount}
      <Routes>
        <Route
          path="/login"
          element={
            shouldRedirectFromLogin ? (
              <Navigate to={postLoginPath} replace />
            ) : (
              <Suspense fallback={<div className="min-h-screen" />}>
                <LoginPage
                  onLogin={(credentials) => {
                    void handleLogin(credentials);
                  }}
                  error={loginError}
                  isLoading={isLoggingIn}
                  authMode={authMode}
                  oidcButtonLabel={oidcButtonLabel}
                  hideLocalAuth={hideLocalAuth}
                  oidcAutoRedirect={oidcAutoRedirect}
                />
              </Suspense>
            )
          }
        />
        <Route path="/*" element={appElement} />
      </Routes>
    </>
  );
}

export { App };
