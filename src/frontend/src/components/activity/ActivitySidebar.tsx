import {
  useCallback,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type MouseEvent as ReactMouseEvent,
  type TouchEvent as ReactTouchEvent,
  type WheelEvent,
} from 'react';

import { useTabIndicator } from '../../hooks/ui/useTabIndicator';
import { useBackButtonHandler } from '../../hooks/useBackButton';
import { useEscapeKey } from '../../hooks/useEscapeKey';
import { useMediaQuery } from '../../hooks/useMediaQuery';
import { useDependencyEffect, useMountEffect } from '../../hooks/useMountEffect';
import { useRejectedRequests } from '../../hooks/useRejectedRequests';
import type { RequestRecord, StatusData } from '../../types';
import { prefersReducedMotion } from '../../utils/prefersReducedMotion';
import { stepSpring, SWIPE_SPRING_CONFIG, type SpringState } from '../../utils/springMotion';
import { Dropdown } from '../Dropdown';
import { ActivityCard } from './ActivityCard';
import {
  getActivityCategory,
  getCategoryHint,
  getCategoryLabel,
  getVisibleCategoryOrder,
  type ActivityCategoryKey,
  type ActivityTabKey,
} from './activityCategories';
import type { DownloadStatusKey } from './activityMappers';
import { downloadToActivityItem, linkedDownloadIdForRequest } from './activityMappers';
import type { ActivityItem } from './activityTypes';
import { getClearCompletedTargets } from './clearCompleted';

const activityHeaderIconBase =
  'inline-flex h-11 w-11 items-center justify-center rounded-full transition-none sm:h-10 sm:w-10';

const INDICATOR_TRANSITION =
  'transform 240ms cubic-bezier(0.22, 1.15, 0.36, 1), width 240ms cubic-bezier(0.22, 1.15, 0.36, 1)';
const SWIPE_PROGRESS_DISTANCE = 80;
const SWIPE_OFFSET_FACTOR = 0.14;
const SWIPE_OFFSET_LIMIT = 12;
const SWIPE_SWAP_THRESHOLD = 0.88;
const SWIPE_SWAP_OFFSET_PX = 1.5;
const INITIAL_ACTIVITY_ROWS = 15;
const ACTIVITY_ROW_STEP = 30;
const SWIPE_MAX_PROGRESS_VELOCITY = 4;
const SWIPE_MAX_OFFSET_VELOCITY = 240;
const SWIPE_SAMPLE_WINDOW_MS = 120;
const SWIPE_PROGRESS_SPRING_CONFIG = {
  ...SWIPE_SPRING_CONFIG,
  restDelta: 0.002,
  restSpeed: 0.02,
};
const SWIPE_OFFSET_SPRING_CONFIG = {
  ...SWIPE_SPRING_CONFIG,
  restDelta: 0.05,
  restSpeed: 0.5,
};

function activityHeaderIconClass(active: boolean, open = false): string {
  if (active) {
    return `${activityHeaderIconBase} bg-(--direct-accent-soft) text-(--direct-accent-text)`;
  }
  if (open) {
    return `${activityHeaderIconBase} bg-(--hover-surface) text-zinc-900 dark:text-zinc-100`;
  }
  return `${activityHeaderIconBase} hover-action`;
}

interface ActivitySidebarProps {
  isOpen: boolean;
  onClose: () => void;
  status: StatusData;
  isAdmin: boolean;
  onClearCompleted: (items: ActivityDismissTarget[]) => void;
  onCancel: (id: string) => void;
  onRetry?: (id: string) => void;
  onDownloadDismiss?: (bookId: string, linkedRequestId?: number) => void;
  onShowBookDetails?: (provider: string, providerId: string) => Promise<void> | void;
  canOpenBookDetails?: (provider: string) => boolean;
  showToast?: (message: string, type: 'info' | 'success' | 'error') => void;
  suppressEscape?: boolean;
  requestItems: ActivityItem[];
  dismissedItemKeys?: string[];
  historyItems?: ActivityItem[];
  historyLoaded?: boolean;
  historyHasMore?: boolean;
  historyLoading?: boolean;
  onHistoryLoadMore?: () => void;
  onClearHistory?: () => void;
  onActiveTabChange?: (tab: ActivityTabKey) => void;
  pendingRequestCount: number;
  showRequestsTab: boolean;
  isRequestsLoading?: boolean;
  onRequestCancel?: (requestId: number) => Promise<void> | void;
  onRequestApprove?: (
    requestId: number,
    record: RequestRecord,
    options?: {
      browseOnly?: boolean;
      manualApproval?: boolean;
    },
  ) => Promise<void> | void;
  onRequestReject?: (requestId: number, adminNote?: string) => Promise<void> | void;
  onRequestReopen?: (requestId: number) => Promise<void> | void;
  onRequestDismiss?: (requestId: number) => void;
  onPinnedOpenChange?: (pinnedOpen: boolean) => void;
  pinnedTopOffset?: number;
  // Admin only: opens the series-gap report.
  onOpenSeriesGaps?: () => void;
}

export interface ActivityDismissTarget {
  itemType: 'download' | 'request';
  itemKey: string;
}

const ACTIVITY_SIDEBAR_PINNED_STORAGE_KEY = 'activity-sidebar-pinned';

const DOWNLOAD_STATUS_KEYS: DownloadStatusKey[] = [
  'downloading',
  'locating',
  'resolving',
  'queued',
  'error',
  'complete',
  'cancelled',
];

const ALL_USERS_FILTER = '__all_users__';

const mergeRequestWithDownload = (
  requestItem: ActivityItem,
  downloadItem: ActivityItem,
): ActivityItem => {
  const requestDetails =
    requestItem.detailsProvider && requestItem.detailsProviderId
      ? { provider: requestItem.detailsProvider, id: requestItem.detailsProviderId }
      : null;
  const downloadDetails =
    downloadItem.detailsProvider && downloadItem.detailsProviderId
      ? { provider: downloadItem.detailsProvider, id: downloadItem.detailsProviderId }
      : null;
  const details = requestDetails ?? downloadDetails;
  return {
    ...downloadItem,
    id: requestItem.id,
    kind: 'download',
    title: downloadItem.title || requestItem.title,
    author: downloadItem.author || requestItem.author,
    preview: downloadItem.preview || requestItem.preview,
    metaLine: downloadItem.metaLine,
    timestamp: Math.max(downloadItem.timestamp, requestItem.timestamp),
    username: requestItem.username || downloadItem.username,
    adminNote: requestItem.adminNote,
    requestId: requestItem.requestId,
    requestLevel: requestItem.requestLevel,
    requestNote: requestItem.requestNote,
    requestRecord: requestItem.requestRecord,
    detailsProvider: details?.provider,
    detailsProviderId: details?.id,
  };
};

const dedupeById = (items: ActivityItem[]): ActivityItem[] => {
  const byId = new Map<string, ActivityItem>();
  items.forEach((item) => {
    const current = byId.get(item.id);
    if (!current || item.timestamp >= current.timestamp) {
      byId.set(item.id, item);
    }
  });
  return Array.from(byId.values());
};

const getItemUsername = (item: ActivityItem): string | null => {
  const candidate = item.username || item.requestRecord?.username;
  if (typeof candidate !== 'string') {
    return null;
  }
  const normalized = candidate.trim();
  return normalized || null;
};

const parsePinned = (value: string | null): boolean => {
  if (!value) {
    return false;
  }
  return value === '1' || value.toLowerCase() === 'true';
};

const getInitialPinnedPreference = (): boolean => {
  if (typeof window === 'undefined') {
    return false;
  }
  try {
    return parsePinned(window.localStorage.getItem(ACTIVITY_SIDEBAR_PINNED_STORAGE_KEY));
  } catch {
    return false;
  }
};

const EMPTY_KEYS: string[] = [];
const EMPTY_ITEMS: ActivityItem[] = [];

export const ActivitySidebar = ({
  isOpen,
  onClose,
  status,
  isAdmin,
  onClearCompleted,
  onCancel,
  onRetry,
  onDownloadDismiss,
  onShowBookDetails,
  canOpenBookDetails,
  showToast,
  suppressEscape = false,
  requestItems,
  dismissedItemKeys = EMPTY_KEYS,
  historyItems = EMPTY_ITEMS,
  historyLoaded = false,
  historyHasMore = false,
  historyLoading = false,
  onHistoryLoadMore,
  onClearHistory,
  onActiveTabChange,
  pendingRequestCount,
  showRequestsTab,
  isRequestsLoading = false,
  onRequestCancel,
  onRequestApprove,
  onRequestReject,
  onRequestReopen,
  onRequestDismiss,
  onPinnedOpenChange,
  pinnedTopOffset = 0,
  onOpenSeriesGaps,
}: ActivitySidebarProps) => {
  const [isPinned, setIsPinned] = useState<boolean>(() => getInitialPinnedPreference());
  const isDesktop = useMediaQuery('(min-width: 1024px)');
  const [activeTab, setActiveTab] = useState<ActivityTabKey>('all');
  const [contentTab, setContentTab] = useState<ActivityTabKey>('all');
  const [rowLimits, setRowLimits] = useState<Record<string, number>>({});
  const tabRefs = useRef<Record<string, HTMLButtonElement | null>>({});
  const indicatorRef = useRef<HTMLSpanElement | null>(null);
  const [selectedUser, setSelectedUser] = useState(ALL_USERS_FILTER);
  const [rejectingRequest, setRejectingRequest] = useState<{ requestId: number } | null>(null);
  const [reviewingRequestId, setReviewingRequestId] = useState<number | null>(null);
  const [collapsedGroups, setCollapsedGroups] = useState<Record<string, boolean>>({});
  const scrollViewportRef = useRef<HTMLDivElement | null>(null);
  const rowAnimationsRef = useRef<Animation[]>([]);
  const openRowAnimationDoneRef = useRef(false);
  const [hasEnteredOpenState, setHasEnteredOpenState] = useState(!isOpen);
  useLayoutEffect(() => {
    if (!isOpen || hasEnteredOpenState) {
      return undefined;
    }
    const frame = window.requestAnimationFrame(() => setHasEnteredOpenState(true));
    return () => window.cancelAnimationFrame(frame);
  }, [hasEnteredOpenState, isOpen]);
  const drawerVisible = isOpen && hasEnteredOpenState;
  const swipeStartRef = useRef<{ x: number; y: number; time: number } | null>(null);
  const swipeAxisRef = useRef<'none' | 'x' | 'y'>('none');
  const tabSwipeMetricsRef = useRef<Record<string, { left: number; width: number }>>({});
  const swipeSamplesRef = useRef<Array<{ x: number; time: number }>>([]);
  const swipeNextTabRef = useRef<ActivityTabKey | null>(null);
  const swipeBaseTabRef = useRef<ActivityTabKey>('all');
  const swipePendingCommitRef = useRef<ActivityTabKey | null>(null);
  const activeTabRef = useRef<ActivityTabKey>('all');
  const swipeSpringRafRef = useRef<number | null>(null);
  const swipeSpringRunningRef = useRef(false);
  const asideRef = useRef<HTMLElement | null>(null);
  const backdropRef = useRef<HTMLButtonElement | null>(null);
  const closeSwipeRef = useRef<{ x: number; y: number; time: number } | null>(null);
  const closeSwipeAxisRef = useRef<'none' | 'x' | 'y'>('none');
  const closeSwipeStartedInHeaderRef = useRef(false);
  const closeSwipeClosingRef = useRef(false);
  const closeSwipeExitTimerRef = useRef<number | null>(null);
  const closeSwipeExitRef = useRef(false);
  const suppressCloseSwipeClickRef = useRef(false);
  const dismissedKeySet = useMemo(() => new Set(dismissedItemKeys), [dismissedItemKeys]);
  const { rejectedItems, rejectedLoading, loadRejected, setRejectedHidden } = useRejectedRequests();
  const [showHiddenRejected, setShowHiddenRejected] = useState(false);
  const hiddenRejectedCount = rejectedItems.filter((item) => item.hiddenInRejected).length;
  const snapIndicatorToTab = useCallback((tab: ActivityTabKey) => {
    const indicator = indicatorRef.current;
    const button = tabRefs.current[tab];
    const container = button?.parentElement;
    if (!indicator || !button || !container) {
      return;
    }
    const containerRect = container.getBoundingClientRect();
    const buttonRect = button.getBoundingClientRect();
    indicator.style.transition = prefersReducedMotion() ? 'none' : INDICATOR_TRANSITION;
    indicator.style.transform = `translate3d(${buttonRect.left - containerRect.left}px, 0, 0)`;
    indicator.style.width = `${buttonRect.width}px`;
  }, []);

  const cancelSwipeSpring = useCallback(
    (snapTab?: ActivityTabKey) => {
      const wasRunning = swipeSpringRunningRef.current;
      if (swipeSpringRafRef.current !== null) {
        cancelAnimationFrame(swipeSpringRafRef.current);
        swipeSpringRafRef.current = null;
      }
      swipeSpringRunningRef.current = false;
      const viewport = scrollViewportRef.current;
      if (viewport) {
        viewport.style.transition = '';
        viewport.style.transform = '';
        viewport.style.willChange = '';
      }
      swipeNextTabRef.current = null;
      swipePendingCommitRef.current = null;
      swipeSamplesRef.current = [];
      if (wasRunning && snapTab) {
        snapIndicatorToTab(snapTab);
      }
    },
    [snapIndicatorToTab],
  );

  const handleTabChange = useCallback(
    (nextTab: ActivityTabKey, options?: { fromSwipe?: boolean }) => {
      if (!options?.fromSwipe) {
        cancelSwipeSpring(nextTab);
      }
      if (nextTab === 'downloads') {
        setRejectingRequest(null);
        setReviewingRequestId(null);
      }
      if (nextTab === 'rejected') {
        void loadRejected();
      }
      activeTabRef.current = nextTab;
      setActiveTab(nextTab);
      onActiveTabChange?.(nextTab);
    },
    [cancelSwipeSpring, loadRejected, onActiveTabChange],
  );

  useMountEffect(() => () => {
    if (swipeSpringRafRef.current !== null) {
      cancelAnimationFrame(swipeSpringRafRef.current);
      swipeSpringRafRef.current = null;
    }
    swipeSpringRunningRef.current = false;
  });

  const isPinnedOpen = isOpen && isDesktop && isPinned;
  let effectiveActiveTab = activeTab;
  if (!showRequestsTab && activeTab === 'requests') {
    effectiveActiveTab = 'all';
  } else if (!isAdmin && activeTab === 'rejected') {
    effectiveActiveTab = 'all';
  }
  if (effectiveActiveTab !== activeTab) {
    setActiveTab(effectiveActiveTab);
  }
  useLayoutEffect(() => {
    activeTabRef.current = effectiveActiveTab;
  }, [effectiveActiveTab]);

  // Give the tab pill a brief head start before swapping lists so the new rows do
  // not block the swipe animation; keep the longer settle for History/Rejected.
  useDependencyEffect(() => {
    if (contentTab === effectiveActiveTab) {
      return undefined;
    }
    const isPrimaryTab =
      effectiveActiveTab === 'all' ||
      effectiveActiveTab === 'downloads' ||
      effectiveActiveTab === 'requests';
    let delay = 240;
    if (prefersReducedMotion()) {
      delay = 0;
    } else if (isPrimaryTab) {
      delay = 190;
    }
    const timer = window.setTimeout(() => setContentTab(effectiveActiveTab), delay);
    return () => window.clearTimeout(timer);
  }, [effectiveActiveTab, contentTab]);

  // Play the top-to-bottom pop-in only when Activity opens. Swiping between
  // sections keeps rows immediately visible so posters never flash or replay.
  const rowAnimationKey = isOpen ? 'open' : null;
  useLayoutEffect(() => {
    const cancelAnimations = () => {
      for (const animation of rowAnimationsRef.current) {
        animation.cancel();
      }
      rowAnimationsRef.current = [];
    };
    cancelAnimations();
    const viewport = scrollViewportRef.current;
    if (rowAnimationKey === null) {
      openRowAnimationDoneRef.current = false;
      return undefined;
    }
    if (!viewport || prefersReducedMotion() || openRowAnimationDoneRef.current) {
      return undefined;
    }
    const animateRows = (rows: HTMLElement[]) => {
      openRowAnimationDoneRef.current = true;
      for (const [index, row] of rows.entries()) {
        const animation = row.animate(
          [
            { opacity: 0, transform: 'translate3d(0, 16px, 0)' },
            { opacity: 1, transform: 'translate3d(0, 0, 0)' },
          ],
          {
            duration: 350,
            delay: Math.min(index * 50, 300),
            easing: 'ease-out',
            fill: 'both',
          },
        );
        void animation.finished.then(() => animation.cancel()).catch(() => undefined);
        rowAnimationsRef.current.push(animation);
      }
    };
    const initialRows = Array.from(
      viewport.querySelectorAll<HTMLElement>('[data-activity-row]'),
    ).slice(0, 24);
    if (initialRows.length > 0) {
      animateRows(initialRows);
    } else {
      // Rows may arrive just after the panel mounts; observe the viewport so
      // the first-open stagger still runs without a post-paint polling flash.
      const observer = new MutationObserver(() => {
        const currentRows = Array.from(
          viewport.querySelectorAll<HTMLElement>('[data-activity-row]'),
        ).slice(0, 24);
        if (currentRows.length === 0) {
          return;
        }
        observer.disconnect();
        if (!openRowAnimationDoneRef.current && rowAnimationKey !== null) {
          animateRows(currentRows);
        }
      });
      observer.observe(viewport, { childList: true, subtree: true });
      return () => {
        observer.disconnect();
        cancelAnimations();
        openRowAnimationDoneRef.current = false;
      };
    }
    return () => {
      cancelAnimations();
      openRowAnimationDoneRef.current = false;
    };
  }, [rowAnimationKey]);

  const swipeTabOrder: ActivityTabKey[] = showRequestsTab
    ? ['all', 'downloads', 'requests']
    : ['all', 'downloads'];
  const tabIndicatorStyle = useTabIndicator(tabRefs, effectiveActiveTab, showRequestsTab);

  const applyIndicatorGeometry = useCallback(
    (fromTab: ActivityTabKey, toTab: ActivityTabKey, progress: number) => {
      const indicator = indicatorRef.current;
      const fromButton = tabRefs.current[fromTab];
      const toButton = tabRefs.current[toTab];
      const container = fromButton?.parentElement;
      if (!indicator || !fromButton || !toButton || !container) {
        return;
      }
      const measure = (button: HTMLButtonElement) => {
        const containerRect = container.getBoundingClientRect();
        const buttonRect = button.getBoundingClientRect();
        return { left: buttonRect.left - containerRect.left, width: buttonRect.width };
      };
      const metrics = tabSwipeMetricsRef.current;
      const from = metrics[fromTab] ?? measure(fromButton);
      const to = metrics[toTab] ?? measure(toButton);
      const p = Math.max(-0.05, Math.min(1.05, progress));
      indicator.style.transition = 'none';
      indicator.style.transform = `translate3d(${from.left + (to.left - from.left) * p}px, 0, 0)`;
      indicator.style.width = `${from.width + (to.width - from.width) * p}px`;
    },
    [],
  );

  // Non-swipe tab changes (clicks, resizes) use the CSS spring; swipe releases are
  // driven frame-by-frame by runSwipeSpring below.
  useLayoutEffect(() => {
    if (swipeSpringRunningRef.current) {
      return;
    }
    const indicator = indicatorRef.current;
    if (!indicator) {
      return;
    }
    indicator.style.transition = prefersReducedMotion() ? 'none' : INDICATOR_TRANSITION;
    indicator.style.transform = `translate3d(${tabIndicatorStyle.left}px, 0, 0)`;
    indicator.style.width = `${tabIndicatorStyle.width}px`;
  }, [tabIndicatorStyle]);

  const clearSwipeTransform = useCallback(() => {
    const viewport = scrollViewportRef.current;
    if (viewport) {
      viewport.style.transition = '';
      viewport.style.transform = '';
      viewport.style.willChange = '';
    }
  }, []);

  const runSwipeSpring = useCallback(
    (args: {
      fromTab: ActivityTabKey;
      toTab: ActivityTabKey;
      targetProgress: number;
      initialProgress: number;
      progressVelocity: number;
      initialOffset: number;
      offsetVelocity: number;
      commitTab: ActivityTabKey | null;
    }) => {
      const {
        fromTab,
        toTab,
        targetProgress,
        initialProgress,
        progressVelocity,
        initialOffset,
        offsetVelocity,
        commitTab,
      } = args;
      if (swipeSpringRafRef.current !== null) {
        cancelAnimationFrame(swipeSpringRafRef.current);
        swipeSpringRafRef.current = null;
      }
      swipeSpringRunningRef.current = true;
      swipePendingCommitRef.current = commitTab;
      const viewport = scrollViewportRef.current;
      let progressState: SpringState = {
        position: initialProgress,
        velocity: progressVelocity,
      };
      let offsetState: SpringState = {
        position: initialOffset,
        velocity: offsetVelocity,
      };
      let committed = false;
      const commit = () => {
        if (committed || !commitTab) {
          return;
        }
        committed = true;
        swipePendingCommitRef.current = null;
        setContentTab(commitTab);
        handleTabChange(commitTab, { fromSwipe: true });
      };
      let lastTime = performance.now();
      const finish = () => {
        swipeSpringRunningRef.current = false;
        swipeSpringRafRef.current = null;
        swipePendingCommitRef.current = null;
        applyIndicatorGeometry(fromTab, toTab, targetProgress);
        clearSwipeTransform();
        swipeNextTabRef.current = null;
        swipeSamplesRef.current = [];
      };
      const tick = (now: number) => {
        const dt = (now - lastTime) / 1000;
        lastTime = now;
        const progressStep = stepSpring(
          progressState,
          targetProgress,
          dt,
          SWIPE_PROGRESS_SPRING_CONFIG,
        );
        progressState = { position: progressStep.position, velocity: progressStep.velocity };
        applyIndicatorGeometry(fromTab, toTab, progressState.position);
        const offsetStep = stepSpring(offsetState, 0, dt, SWIPE_OFFSET_SPRING_CONFIG);
        offsetState = { position: offsetStep.position, velocity: offsetStep.velocity };
        if (viewport) {
          viewport.style.transform = `translate3d(${offsetState.position}px, 0, 0)`;
        }
        const offsetDone = !viewport || offsetStep.done;
        if (
          targetProgress === 1 &&
          !committed &&
          progressState.position >= SWIPE_SWAP_THRESHOLD &&
          Math.abs(offsetState.position) <= SWIPE_SWAP_OFFSET_PX
        ) {
          commit();
        }
        if (progressStep.done && offsetDone) {
          finish();
          return;
        }
        swipeSpringRafRef.current = requestAnimationFrame(tick);
      };
      swipeSpringRafRef.current = requestAnimationFrame(tick);
    },
    [applyIndicatorGeometry, clearSwipeTransform, handleTabChange],
  );

  const handleContentTouchStart = (event: ReactTouchEvent<HTMLDivElement>) => {
    swipeAxisRef.current = 'none';
    swipeNextTabRef.current = null;
    tabSwipeMetricsRef.current = {};
    if (event.touches.length !== 1) {
      swipeStartRef.current = null;
      return;
    }
    const target = event.target;
    const element = target instanceof Element ? target : null;
    if (element?.closest('button, a, input, select, textarea, [role="button"], [data-no-swipe]')) {
      swipeStartRef.current = null;
      return;
    }
    // A new swipe during an in-flight settle adopts the pending destination instead
    // of cancelling back to the source tab, so quick consecutive swipes never jump back.
    const pendingCommit = swipeSpringRunningRef.current ? swipePendingCommitRef.current : null;
    if (pendingCommit) {
      activeTabRef.current = pendingCommit;
      setContentTab(pendingCommit);
      handleTabChange(pendingCommit, { fromSwipe: true });
    }
    cancelSwipeSpring();
    const baseTab = pendingCommit ?? activeTabRef.current;
    swipeBaseTabRef.current = baseTab;
    const firstButton = Object.values(tabRefs.current).find(
      (b): b is HTMLButtonElement => b !== null,
    );
    const containerRect = firstButton?.parentElement?.getBoundingClientRect();
    if (containerRect) {
      const metrics: Record<string, { left: number; width: number }> = {};
      for (const [name, button] of Object.entries(tabRefs.current)) {
        if (!button) continue;
        const rect = button.getBoundingClientRect();
        metrics[name] = { left: rect.left - containerRect.left, width: rect.width };
      }
      tabSwipeMetricsRef.current = metrics;
    }
    applyIndicatorGeometry(baseTab, baseTab, 1);
    const viewport = scrollViewportRef.current;
    if (viewport) {
      viewport.style.transition = '';
      viewport.style.transform = '';
      viewport.style.willChange = 'transform';
    }
    const touch = event.touches[0];
    const now = performance.now();
    swipeSamplesRef.current = [{ x: touch.clientX, time: now }];
    swipeStartRef.current = {
      x: touch.clientX,
      y: touch.clientY,
      time: now,
    };
  };

  const handleContentTouchMove = (event: ReactTouchEvent<HTMLDivElement>) => {
    const start = swipeStartRef.current;
    if (!start || event.touches.length !== 1) {
      return;
    }
    if (swipeAxisRef.current === 'y') {
      return;
    }
    const touch = event.touches[0];
    const deltaX = touch.clientX - start.x;
    const deltaY = touch.clientY - start.y;
    if (swipeAxisRef.current === 'none') {
      if (Math.abs(deltaX) < 6 && Math.abs(deltaY) < 6) {
        return;
      }
      if (Math.abs(deltaX) > Math.abs(deltaY) * 1.2) {
        swipeAxisRef.current = 'x';
      } else {
        swipeAxisRef.current = 'y';
        swipeStartRef.current = null;
        return;
      }
    }
    const now = performance.now();
    swipeSamplesRef.current = [
      ...swipeSamplesRef.current.slice(-5),
      { x: touch.clientX, time: now },
    ];
    const offset = Math.max(
      -SWIPE_OFFSET_LIMIT,
      Math.min(SWIPE_OFFSET_LIMIT, deltaX * SWIPE_OFFSET_FACTOR),
    );
    const viewport = scrollViewportRef.current;
    if (viewport) {
      viewport.style.transform = `translate3d(${offset}px, 0, 0)`;
    }

    const baseTab = swipeBaseTabRef.current;
    const currentIndex = swipeTabOrder.indexOf(baseTab);
    const nextTab = swipeTabOrder[currentIndex + (deltaX < 0 ? 1 : -1)];
    swipeNextTabRef.current = nextTab ?? null;
    if (currentIndex >= 0) {
      if (nextTab) {
        const progress = Math.min(1, Math.abs(deltaX) / SWIPE_PROGRESS_DISTANCE);
        applyIndicatorGeometry(baseTab, nextTab, progress);
      } else {
        applyIndicatorGeometry(baseTab, baseTab, 1);
      }
    }
  };

  const handleContentTouchEnd = (event: ReactTouchEvent<HTMLDivElement>) => {
    const start = swipeStartRef.current;
    swipeStartRef.current = null;
    const axis = swipeAxisRef.current;
    swipeAxisRef.current = 'none';
    const baseTab = swipeBaseTabRef.current;
    if (!start) {
      cancelSwipeSpring();
      applyIndicatorGeometry(activeTabRef.current, activeTabRef.current, 1);
      clearSwipeTransform();
      return;
    }
    const touch = event.changedTouches[0];
    const currentIndex = swipeTabOrder.indexOf(baseTab);
    if (!touch || currentIndex < 0) {
      cancelSwipeSpring();
      applyIndicatorGeometry(baseTab, baseTab, 1);
      clearSwipeTransform();
      return;
    }
    const deltaX = touch.clientX - start.x;
    const deltaY = touch.clientY - start.y;
    const now = performance.now();
    const elapsed = Math.max(now - start.time, 1);
    const samples = [...swipeSamplesRef.current, { x: touch.clientX, time: now }];
    let releaseVelocity: number | null = null;
    if (samples.length >= 2) {
      const last = samples[samples.length - 1];
      const first =
        samples.find((sample) => last.time - sample.time <= SWIPE_SAMPLE_WINDOW_MS) ?? samples[0];
      const sampleElapsed = last.time - first.time;
      if (sampleElapsed > 0) {
        releaseVelocity = (last.x - first.x) / sampleElapsed;
      }
    }
    const resolvedReleaseVelocity = releaseVelocity ?? deltaX / elapsed;
    const horizontal = axis === 'x' || Math.abs(deltaX) >= Math.abs(deltaY) * 1.5;
    const flick = Math.abs(deltaX) >= 20 && Math.abs(deltaX) / elapsed > 0.5;
    const nextIndex = deltaX < 0 ? currentIndex + 1 : currentIndex - 1;
    const candidateNext = swipeTabOrder[nextIndex] ?? null;
    const passed =
      horizontal && elapsed <= 800 && candidateNext !== null && (Math.abs(deltaX) >= 36 || flick);
    const nextTab = passed ? candidateNext : null;
    const toTab = nextTab ?? swipeNextTabRef.current ?? candidateNext ?? baseTab;
    const initialProgress =
      toTab === baseTab ? 0 : Math.min(1, Math.abs(deltaX) / SWIPE_PROGRESS_DISTANCE);
    const initialOffset =
      axis === 'x'
        ? Math.max(-SWIPE_OFFSET_LIMIT, Math.min(SWIPE_OFFSET_LIMIT, deltaX * SWIPE_OFFSET_FACTOR))
        : 0;
    const viewport = scrollViewportRef.current;
    if (viewport && axis === 'x') {
      viewport.style.transform = `translate3d(${initialOffset}px, 0, 0)`;
    }
    const direction = deltaX < 0 ? -1 : 1;
    const rawProgressVelocity =
      (direction * resolvedReleaseVelocity * 1000) / SWIPE_PROGRESS_DISTANCE;
    const progressVelocity = Math.max(
      -SWIPE_MAX_PROGRESS_VELOCITY,
      Math.min(SWIPE_MAX_PROGRESS_VELOCITY, rawProgressVelocity),
    );
    const offsetVelocity = Math.max(
      -SWIPE_MAX_OFFSET_VELOCITY,
      Math.min(SWIPE_MAX_OFFSET_VELOCITY, resolvedReleaseVelocity * SWIPE_OFFSET_FACTOR * 1000),
    );
    swipeSamplesRef.current = [];
    if (prefersReducedMotion()) {
      cancelSwipeSpring();
      if (nextTab) {
        applyIndicatorGeometry(nextTab, nextTab, 1);
        setContentTab(nextTab);
        handleTabChange(nextTab, { fromSwipe: true });
      } else {
        applyIndicatorGeometry(baseTab, baseTab, 1);
      }
      clearSwipeTransform();
      swipeNextTabRef.current = null;
      return;
    }
    runSwipeSpring({
      fromTab: baseTab,
      toTab,
      targetProgress: passed ? 1 : 0,
      initialProgress,
      progressVelocity,
      initialOffset,
      offsetVelocity,
      commitTab: nextTab,
    });
  };

  const handleContentTouchCancel = () => {
    cancelSwipeSpring();
    swipeStartRef.current = null;
    swipeAxisRef.current = 'none';
    applyIndicatorGeometry(swipeBaseTabRef.current, swipeBaseTabRef.current, 1);
    clearSwipeTransform();
  };

  useEscapeKey(isOpen && !isPinnedOpen && !suppressEscape, onClose);
  useBackButtonHandler(isOpen && !isPinnedOpen, 50, onClose);

  const resetCloseSwipe = () => {
    closeSwipeRef.current = null;
    closeSwipeAxisRef.current = 'none';
    closeSwipeStartedInHeaderRef.current = false;
  };

  const resetCloseSwipeVisual = useCallback((animate: boolean) => {
    const aside = asideRef.current;
    if (!aside) {
      return;
    }
    const shouldAnimate = animate && !prefersReducedMotion();
    if (shouldAnimate) {
      aside.style.transition = 'none';
      aside.getBoundingClientRect();
      aside.style.transition = 'transform 240ms cubic-bezier(0.32, 0.72, 0, 1)';
    } else {
      aside.style.transition = '';
    }
    aside.style.transform = '';
    aside.style.willChange = '';
    const backdrop = backdropRef.current;
    if (backdrop) {
      backdrop.style.transition = shouldAnimate
        ? 'opacity 240ms cubic-bezier(0.32, 0.72, 0, 1)'
        : '';
      backdrop.style.opacity = '';
    }
  }, []);

  useLayoutEffect(() => {
    const aside = asideRef.current;
    if (!aside) {
      return;
    }
    if (isOpen) {
      closeSwipeExitRef.current = false;
      suppressCloseSwipeClickRef.current = false;
      // Opening always starts from the normal right-edge slide, never from a leftover
      // downward close offset that would make the drawer travel in from the corner.
      resetCloseSwipeVisual(false);
      return;
    }
    if (!closeSwipeExitRef.current) {
      // Ordinary close (X, backdrop, Escape, Back): keep the CSS slide-out transition.
      return;
    }
    // A swipe-down close already animated out; cancel its timer and drop the inline
    // transform without painting it so the closed state and next open start cleanly.
    closeSwipeExitRef.current = false;
    if (closeSwipeExitTimerRef.current !== null) {
      window.clearTimeout(closeSwipeExitTimerRef.current);
      closeSwipeExitTimerRef.current = null;
    }
    closeSwipeClosingRef.current = false;
    closeSwipeRef.current = null;
    closeSwipeAxisRef.current = 'none';
    closeSwipeStartedInHeaderRef.current = false;
    aside.style.transition = 'none';
    aside.style.transform = '';
    aside.style.willChange = '';
    const backdrop = backdropRef.current;
    if (backdrop) {
      backdrop.style.transition = 'none';
      backdrop.style.opacity = '';
    }
  }, [isOpen, resetCloseSwipeVisual]);

  const getCloseSwipeOffset = (deltaY: number) => {
    const fromHeader = closeSwipeStartedInHeaderRef.current;
    const adjusted = Math.max(0, deltaY - (fromHeader ? 0 : 12));
    const resisted = adjusted * (fromHeader ? 1 : 0.55);
    return Math.min(window.innerHeight || 1, resisted);
  };

  const handleCloseSwipeStart = (event: ReactTouchEvent<HTMLElement>) => {
    const wasDraggingVertically = closeSwipeAxisRef.current === 'y';
    if (wasDraggingVertically && !closeSwipeClosingRef.current) {
      resetCloseSwipeVisual(true);
    }
    closeSwipeRef.current = null;
    closeSwipeAxisRef.current = 'none';
    closeSwipeStartedInHeaderRef.current = false;
    suppressCloseSwipeClickRef.current = false;
    if (!isOpen || isPinnedOpen || closeSwipeClosingRef.current || event.touches.length !== 1) {
      return;
    }
    const target = event.target;
    const element = target instanceof Element ? target : null;
    if (
      element?.closest(
        '[data-no-swipe], [data-focus-scope="floating"], input, textarea, select, [contenteditable="true"]',
      )
    ) {
      return;
    }
    closeSwipeStartedInHeaderRef.current = Boolean(element?.closest('[data-activity-header]'));
    const scroll = scrollViewportRef.current;
    if (scroll && scroll.scrollTop > 0 && !closeSwipeStartedInHeaderRef.current) {
      return;
    }
    const touch = event.touches[0];
    closeSwipeRef.current = { x: touch.clientX, y: touch.clientY, time: performance.now() };
  };

  const handleCloseSwipeMove = (event: ReactTouchEvent<HTMLElement>) => {
    const start = closeSwipeRef.current;
    if (!start || closeSwipeClosingRef.current || event.touches.length !== 1) {
      return;
    }
    const touch = event.touches[0];
    const deltaX = touch.clientX - start.x;
    const deltaY = touch.clientY - start.y;
    if (closeSwipeAxisRef.current === 'none') {
      if (Math.abs(deltaX) < 6 && Math.abs(deltaY) < 6) {
        return;
      }
      if (deltaY > 0 && deltaY > Math.abs(deltaX) * 1.2) {
        const scroll = scrollViewportRef.current;
        if (scroll && scroll.scrollTop > 0 && !closeSwipeStartedInHeaderRef.current) {
          closeSwipeRef.current = null;
          return;
        }
        closeSwipeAxisRef.current = 'y';
        suppressCloseSwipeClickRef.current = true;
      } else {
        closeSwipeAxisRef.current = 'x';
        return;
      }
    }
    if (closeSwipeAxisRef.current !== 'y') {
      return;
    }
    event.stopPropagation();
    const aside = asideRef.current;
    if (!aside) {
      return;
    }
    const offset = getCloseSwipeOffset(deltaY);
    aside.style.animation = 'none';
    aside.style.transition = 'none';
    aside.style.willChange = 'transform';
    aside.style.transform = `translate3d(0, ${offset}px, 0)`;
    const backdrop = backdropRef.current;
    if (backdrop) {
      backdrop.style.transition = 'none';
      backdrop.style.opacity = String(
        Math.max(0, 1 - (offset / Math.max(1, window.innerHeight || 1)) * 1.1),
      );
    }
  };

  const closeWithSwipeDown = () => {
    const aside = asideRef.current;
    if (!aside || prefersReducedMotion()) {
      resetCloseSwipe();
      onClose();
      resetCloseSwipeVisual(false);
      return;
    }
    if (closeSwipeClosingRef.current) {
      return;
    }
    closeSwipeClosingRef.current = true;
    closeSwipeExitRef.current = true;
    aside.style.animation = 'none';
    aside.style.willChange = 'transform';
    // Flush the current layout before enabling the transition so X closes with the same
    // downward motion the swipe gesture uses instead of the stock sideways slide.
    aside.getBoundingClientRect();
    aside.style.transition = 'transform 240ms cubic-bezier(0.32, 0.72, 0, 1)';
    aside.style.transform = 'translate3d(0, 100%, 0)';
    const backdrop = backdropRef.current;
    if (backdrop) {
      backdrop.getBoundingClientRect();
      backdrop.style.transition = 'opacity 240ms cubic-bezier(0.32, 0.72, 0, 1)';
      backdrop.style.opacity = '0';
    }
    if (closeSwipeExitTimerRef.current !== null) {
      window.clearTimeout(closeSwipeExitTimerRef.current);
    }
    closeSwipeExitTimerRef.current = window.setTimeout(() => {
      closeSwipeExitTimerRef.current = null;
      closeSwipeClosingRef.current = false;
      resetCloseSwipe();
      onClose();
    }, 260);
  };

  const handleCloseSwipeEnd = (event: ReactTouchEvent<HTMLElement>) => {
    const start = closeSwipeRef.current;
    const axis = closeSwipeAxisRef.current;
    closeSwipeRef.current = null;
    closeSwipeAxisRef.current = 'none';
    if (!start || axis !== 'y' || closeSwipeClosingRef.current) {
      return;
    }
    event.stopPropagation();
    const touch = event.changedTouches[0];
    if (!touch) {
      resetCloseSwipeVisual(true);
      return;
    }
    const deltaY = touch.clientY - start.y;
    const elapsed = Math.max(performance.now() - start.time, 1);
    const offset = getCloseSwipeOffset(deltaY);
    const flick = offset >= 24 && offset / elapsed > 0.55;
    if (offset < 80 && !flick) {
      resetCloseSwipeVisual(true);
      return;
    }
    closeWithSwipeDown();
  };

  const handleCloseSwipeCancel = () => {
    if (closeSwipeClosingRef.current) {
      return;
    }
    resetCloseSwipe();
    resetCloseSwipeVisual(true);
  };

  const handleCloseSwipeClickCapture = (event: ReactMouseEvent<HTMLElement>) => {
    if (suppressCloseSwipeClickRef.current) {
      event.preventDefault();
      event.stopPropagation();
      suppressCloseSwipeClickRef.current = false;
    }
  };

  // React's touchmove listener is passive and its capture handler stops propagation before
  // the drawer's own listener, letting Safari rubber-band the list separately. Claim the
  // gesture at document capture before React runs, once it is clearly vertical.
  useLayoutEffect(() => {
    const aside = asideRef.current;
    if (!aside || !isOpen) {
      return undefined;
    }
    const handleNativeCloseMove = (event: TouchEvent) => {
      const start = closeSwipeRef.current;
      if (!start || closeSwipeClosingRef.current || event.touches.length !== 1) {
        return;
      }
      if (closeSwipeAxisRef.current === 'y') {
        event.preventDefault();
        return;
      }
      if (closeSwipeAxisRef.current !== 'none') {
        return;
      }
      const touch = event.touches[0];
      const deltaX = touch.clientX - start.x;
      const deltaY = touch.clientY - start.y;
      if (Math.abs(deltaX) < 6 && Math.abs(deltaY) < 6) {
        return;
      }
      if (deltaY > 0 && deltaY > Math.abs(deltaX) * 1.2) {
        const scroll = scrollViewportRef.current;
        if (scroll && scroll.scrollTop > 0 && !closeSwipeStartedInHeaderRef.current) {
          return;
        }
        closeSwipeAxisRef.current = 'y';
        suppressCloseSwipeClickRef.current = true;
        event.preventDefault();
      }
    };
    // Document capture runs before React's capture handler on the drawer, so the
    // non-passive preventDefault lands before the inner scroll pane can rubber-band.
    document.addEventListener('touchmove', handleNativeCloseMove, {
      passive: false,
      capture: true,
    });
    return () =>
      document.removeEventListener('touchmove', handleNativeCloseMove, { capture: true });
  }, [isOpen]);

  useMountEffect(() => {
    return () => {
      if (closeSwipeExitTimerRef.current !== null) {
        window.clearTimeout(closeSwipeExitTimerRef.current);
      }
    };
  });

  /** Reopen a rejected request, then reload the list whether or not the call succeeded. */
  const handleRejectedReopen = useCallback(
    (requestId: number) =>
      Promise.resolve(onRequestReopen?.(requestId)).finally(() => {
        void loadRejected();
      }),
    [loadRejected, onRequestReopen],
  );

  const downloadItems = useMemo(() => {
    const items: ActivityItem[] = [];

    DOWNLOAD_STATUS_KEYS.forEach((statusKey) => {
      const bucket = status[statusKey];
      if (!bucket) {
        return;
      }
      Object.values(bucket).forEach((book) => {
        const itemKey = `download:${book.id}`;
        const isTerminalStatus =
          statusKey === 'complete' || statusKey === 'error' || statusKey === 'cancelled';
        if (isTerminalStatus && dismissedKeySet.has(itemKey)) {
          return;
        }
        items.push(downloadToActivityItem(book, statusKey));
      });
    });

    return items.toSorted((left, right) => right.timestamp - left.timestamp);
  }, [dismissedKeySet, status]);

  const visibleRequestItems = useMemo(
    () =>
      requestItems.filter((item) => {
        if (!item.requestId) {
          return true;
        }
        return !dismissedKeySet.has(`request:${item.requestId}`);
      }),
    [dismissedKeySet, requestItems],
  );

  const { mergedRequestItems, mergedDownloadItems } = useMemo(() => {
    const downloadsById = new Map<string, ActivityItem>();
    // downloadItems is newest first, so a retried request keeps its latest download.
    const latestDownloadIdByRequestId = new Map<number, string>();
    downloadItems.forEach((item) => {
      if (item.downloadBookId) {
        downloadsById.set(item.downloadBookId, item);
        if (
          typeof item.requestId === 'number' &&
          !latestDownloadIdByRequestId.has(item.requestId)
        ) {
          latestDownloadIdByRequestId.set(item.requestId, item.downloadBookId);
        }
      }
    });

    const mergedByDownloadId = new Map<string, ActivityItem>();
    const reopenedRequestIds = new Set<number>();

    visibleRequestItems.forEach((item) => {
      if (item.kind !== 'request' || typeof item.requestId !== 'number') {
        return;
      }
      const requestRecord = item.requestRecord;
      const failureReason = requestRecord?.last_failure_reason;
      if (
        requestRecord?.status === 'pending' &&
        typeof failureReason === 'string' &&
        failureReason.trim().length > 0
      ) {
        reopenedRequestIds.add(item.requestId);
      }
    });

    const nextRequestItems = visibleRequestItems.map((requestItem) => {
      const linkedDownloadId = linkedDownloadIdForRequest(requestItem, latestDownloadIdByRequestId);
      if (!linkedDownloadId) {
        return requestItem;
      }

      const matchedDownload = downloadsById.get(linkedDownloadId);
      if (!matchedDownload) {
        return requestItem;
      }

      const merged = mergeRequestWithDownload(requestItem, matchedDownload);
      if (!mergedByDownloadId.has(linkedDownloadId)) {
        mergedByDownloadId.set(linkedDownloadId, merged);
      }
      return merged;
    });

    const nextDownloadItems = downloadItems
      .map((downloadItem) => {
        const downloadId = downloadItem.downloadBookId;
        if (!downloadId) {
          return downloadItem;
        }
        return mergedByDownloadId.get(downloadId) || downloadItem;
      })
      .filter((downloadItem) => {
        if (
          typeof downloadItem.requestId === 'number' &&
          reopenedRequestIds.has(downloadItem.requestId) &&
          (downloadItem.visualStatus === 'error' || downloadItem.visualStatus === 'cancelled')
        ) {
          return false;
        }
        return true;
      });

    return {
      mergedRequestItems: nextRequestItems,
      mergedDownloadItems: nextDownloadItems,
    };
  }, [downloadItems, visibleRequestItems]);

  const allItems = useMemo(() => {
    const combined = dedupeById([...mergedDownloadItems, ...mergedRequestItems]);
    return combined.toSorted((a, b) => b.timestamp - a.timestamp);
  }, [mergedDownloadItems, mergedRequestItems]);

  let baseVisibleItems = mergedDownloadItems;
  if (contentTab === 'all') {
    baseVisibleItems = allItems;
  } else if (contentTab === 'requests') {
    baseVisibleItems = mergedRequestItems.filter((item) => {
      const requestStatus = item.requestRecord?.status;
      if (
        requestStatus === 'pending' ||
        requestStatus === 'rejected' ||
        requestStatus === 'cancelled'
      ) {
        return true;
      }
      return requestStatus === 'fulfilled' && item.kind === 'request';
    });
  } else if (contentTab === 'history') {
    baseVisibleItems = historyItems;
  } else if (contentTab === 'rejected') {
    baseVisibleItems = showHiddenRejected
      ? rejectedItems
      : rejectedItems.filter((item) => !item.hiddenInRejected);
  }
  const isHistoryInitialLoad = contentTab === 'history' && !historyLoaded;
  let emptyStateMessage = 'No activity';
  if (contentTab === 'requests') {
    emptyStateMessage = isRequestsLoading ? 'Loading requests...' : 'No requests';
  } else if (contentTab === 'history') {
    emptyStateMessage =
      historyLoading || isHistoryInitialLoad ? 'Loading history...' : 'No history';
  } else if (contentTab === 'downloads') {
    emptyStateMessage = 'No downloads';
  } else if (contentTab === 'rejected') {
    if (rejectedLoading) {
      emptyStateMessage = 'Loading rejected requests...';
    } else if (hiddenRejectedCount > 0 && !showHiddenRejected) {
      emptyStateMessage = `No rejected requests shown (${hiddenRejectedCount} hidden)`;
    } else {
      emptyStateMessage = 'No rejected requests';
    }
  }

  const availableUsers = useMemo(() => {
    const userMap = new Map<string, string>();
    baseVisibleItems.forEach((item) => {
      const username = getItemUsername(item);
      if (!username) {
        return;
      }
      const lookupKey = username.toLowerCase();
      if (!userMap.has(lookupKey)) {
        userMap.set(lookupKey, username);
      }
    });

    return Array.from(userMap.values()).toSorted((left, right) => left.localeCompare(right));
  }, [baseVisibleItems]);

  const effectiveSelectedUser =
    selectedUser === ALL_USERS_FILTER || availableUsers.includes(selectedUser)
      ? selectedUser
      : ALL_USERS_FILTER;
  if (effectiveSelectedUser !== selectedUser) {
    setSelectedUser(ALL_USERS_FILTER);
  }

  const visibleItems = useMemo(() => {
    if (effectiveSelectedUser === ALL_USERS_FILTER) {
      return baseVisibleItems;
    }
    return baseVisibleItems.filter((item) => getItemUsername(item) === effectiveSelectedUser);
  }, [baseVisibleItems, effectiveSelectedUser]);

  const visiblePendingRequestIds = useMemo(() => {
    const ids = new Set<number>();
    visibleItems.forEach((item) => {
      if (
        item.kind === 'request' &&
        item.requestRecord?.status === 'pending' &&
        typeof item.requestId === 'number'
      ) {
        ids.add(item.requestId);
      }
    });
    return ids;
  }, [visibleItems]);

  const effectiveReviewingRequestId =
    reviewingRequestId !== null && visiblePendingRequestIds.has(reviewingRequestId)
      ? reviewingRequestId
      : null;
  const effectiveRejectingRequest =
    rejectingRequest !== null && visiblePendingRequestIds.has(rejectingRequest.requestId)
      ? rejectingRequest
      : null;
  if (effectiveReviewingRequestId !== reviewingRequestId) {
    setReviewingRequestId(null);
  }
  if (effectiveRejectingRequest === null && rejectingRequest !== null) {
    setRejectingRequest(null);
  }

  const hasUserFilter = isAdmin && availableUsers.length > 1;

  const clearCompletedTargets = useMemo(
    () => getClearCompletedTargets(visibleItems, visibleRequestItems),
    [visibleItems, visibleRequestItems],
  );

  const visibleCategoryOrder = useMemo(() => {
    if (contentTab === 'history' || contentTab === 'rejected') {
      return getVisibleCategoryOrder(contentTab);
    }
    // Keep the same section order across All / Downloads / Requests so switching
    // tabs reuses the existing row DOM instead of moving and repainting whole sections.
    return getVisibleCategoryOrder('all');
  }, [contentTab]);

  const groupedVisibleItems = useMemo(() => {
    if (contentTab === 'history' || contentTab === 'rejected') {
      return [];
    }

    // All and Downloads share the same download row tree so switching between
    // them reuses every download row/img; Downloads then excludes request rows.
    const filteredAllItems =
      effectiveSelectedUser === ALL_USERS_FILTER
        ? allItems
        : allItems.filter((item) => getItemUsername(item) === effectiveSelectedUser);
    const filteredDownloadItems =
      effectiveSelectedUser === ALL_USERS_FILTER
        ? mergedDownloadItems
        : mergedDownloadItems.filter((item) => getItemUsername(item) === effectiveSelectedUser);
    let groupedSourceItems = visibleItems;
    if (contentTab === 'downloads') {
      groupedSourceItems = filteredDownloadItems;
    } else if (contentTab === 'all') {
      groupedSourceItems = filteredAllItems;
    }
    const grouped = new Map<ActivityCategoryKey, ActivityItem[]>();
    visibleCategoryOrder.forEach((key) => grouped.set(key, []));

    groupedSourceItems.forEach((item) => {
      const category = getActivityCategory(item);
      if (!grouped.has(category)) {
        grouped.set(category, []);
      }
      const bucket = grouped.get(category);
      if (bucket) {
        bucket.push(item);
      }
    });

    const groups = visibleCategoryOrder.map((key) => ({
      key,
      label: getCategoryLabel(key, isAdmin),
      hint: getCategoryHint(key, isAdmin),
      items: (grouped.get(key) ?? []).toSorted((left, right) => right.timestamp - left.timestamp),
    }));
    if (contentTab === 'downloads') {
      return groups.map((group) => ({
        ...group,
        items: group.items.filter((item) => item.kind !== 'request'),
      }));
    }
    return groups;
  }, [
    contentTab,
    isAdmin,
    visibleItems,
    visibleCategoryOrder,
    allItems,
    mergedDownloadItems,
    effectiveSelectedUser,
  ]);

  const handleTogglePinned = () => {
    const next = !isPinned;
    setIsPinned(next);
    onPinnedOpenChange?.(next);
    try {
      window.localStorage.setItem(ACTIVITY_SIDEBAR_PINNED_STORAGE_KEY, next ? '1' : '0');
    } catch {
      // Ignore storage failures
    }
  };

  // Tab indicator removed in favour of the rounded segmented tab control.
  const panel = (
    <>
      <div
        data-activity-header
        className="relative px-4 pt-3 pb-0"
        style={{
          borderColor: 'var(--border-muted)',
          paddingTop: 'calc(0.75rem + env(safe-area-inset-top))',
        }}
      >
        <div className="flex items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <h2 className="text-base font-semibold sm:text-lg">
              {effectiveActiveTab === 'history' && 'History'}
              {effectiveActiveTab === 'rejected' && 'Rejected'}
              {effectiveActiveTab !== 'history' && effectiveActiveTab !== 'rejected' && 'Activity'}
            </h2>
          </div>

          <div className="flex items-center gap-1">
            {isDesktop && (
              <button
                type="button"
                onClick={handleTogglePinned}
                className={activityHeaderIconClass(isPinned)}
                title={isPinned ? 'Unpin activity sidebar' : 'Pin activity sidebar'}
                aria-label={isPinned ? 'Unpin activity sidebar' : 'Pin activity sidebar'}
                aria-pressed={isPinned}
              >
                {isPinned ? (
                  <svg
                    className="h-5 w-5"
                    viewBox="0 0 24 24"
                    fill="currentColor"
                    aria-hidden="true"
                  >
                    <path d="M15.804 2.276a.75.75 0 0 0-.336.195l-2 2a.75.75 0 0 0 0 1.062l.47.469-3.572 3.571c-.83-.534-1.773-.808-2.709-.691-1.183.148-2.32.72-3.187 1.587a.75.75 0 0 0 0 1.063L7.938 15l-5.467 5.467a.75.75 0 0 0 0 1.062.75.75 0 0 0 1.062 0L9 16.062l3.468 3.468a.75.75 0 0 0 1.062 0c.868-.868 1.44-2.004 1.588-3.187.117-.935-.158-1.879-.692-2.708L18 10.063l.469.469a.75.75 0 0 0 1.062 0l2-2a.75.75 0 0 0 0-1.062l-5-4.999a.75.75 0 0 0-.726-.195z" />
                  </svg>
                ) : (
                  <svg
                    className="h-5 w-5"
                    viewBox="0 0 24 24"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="1.75"
                    aria-hidden="true"
                  >
                    <path
                      strokeLinecap="round"
                      strokeLinejoin="round"
                      d="m9 15-6 6M15 6l-1-1 2-2 5 5-2 2-1-1-4.5 4.5c1.5 1.5 1 4-.5 5.5l-8-8c1.5-1.5 4-2 5.5-.5z"
                    />
                  </svg>
                )}
              </button>
            )}
            {isAdmin && onOpenSeriesGaps && (
              <button
                type="button"
                onClick={onOpenSeriesGaps}
                className={activityHeaderIconClass(false)}
                title="Series gaps"
                aria-label="Open the series gaps report"
              >
                <svg
                  className="h-5 w-5"
                  viewBox="0 0 24 24"
                  fill="none"
                  strokeWidth="1.75"
                  stroke="currentColor"
                  aria-hidden="true"
                >
                  <path
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    d="M6 6.878V6a2.25 2.25 0 0 1 2.25-2.25h7.5A2.25 2.25 0 0 1 18 6v.878m-12 0c.235-.083.487-.128.75-.128h10.5c.263 0 .515.045.75.128m-12 0A2.25 2.25 0 0 0 4.5 9v.878m13.5-3A2.25 2.25 0 0 1 19.5 9v.878m0 0a2.246 2.246 0 0 0-.75-.128H5.25c-.263 0-.515.045-.75.128m15 0A2.25 2.25 0 0 1 21 12v6a2.25 2.25 0 0 1-2.25 2.25H5.25A2.25 2.25 0 0 1 3 18v-6c0-.98.626-1.813 1.5-2.122"
                  />
                </svg>
              </button>
            )}
            {hasUserFilter && (
              <Dropdown
                align="right"
                widthClassName="w-auto"
                panelClassName="w-40"
                detachedPanel
                renderTrigger={({ isOpen: isDropdownOpen, toggle }) => (
                  <button
                    type="button"
                    onClick={toggle}
                    className={activityHeaderIconClass(
                      effectiveSelectedUser !== ALL_USERS_FILTER,
                      isDropdownOpen,
                    )}
                    title={
                      effectiveSelectedUser === ALL_USERS_FILTER
                        ? 'Filter by user'
                        : `Filtered: ${effectiveSelectedUser}`
                    }
                    aria-label={
                      effectiveSelectedUser === ALL_USERS_FILTER
                        ? 'Filter by user'
                        : `Filtered by user ${effectiveSelectedUser}`
                    }
                    aria-expanded={isDropdownOpen}
                  >
                    <svg
                      className="h-5 w-5"
                      viewBox="0 0 24 24"
                      fill="none"
                      strokeWidth="1.75"
                      stroke="currentColor"
                      aria-hidden="true"
                    >
                      <path
                        strokeLinecap="round"
                        strokeLinejoin="round"
                        d="M12 3c2.755 0 5.455.232 8.083.678.533.09.917.556.917 1.096v1.044a2.25 2.25 0 0 1-.659 1.591l-5.432 5.432a2.25 2.25 0 0 0-.659 1.591v2.927a2.25 2.25 0 0 1-1.244 2.013L9.75 21v-6.568a2.25 2.25 0 0 0-.659-1.591L3.659 7.409A2.25 2.25 0 0 1 3 5.818V4.774c0-.54.384-1.006.917-1.096A48.32 48.32 0 0 1 12 3Z"
                      />
                    </svg>
                  </button>
                )}
              >
                {({ close }) => (
                  <div role="listbox" className="px-1.5 py-2">
                    {[ALL_USERS_FILTER, ...availableUsers].map((value) => {
                      const isSelected = effectiveSelectedUser === value;
                      const label = value === ALL_USERS_FILTER ? 'All users' : value;
                      return (
                        <button
                          type="button"
                          key={value}
                          className={`flex min-h-10 w-full items-center justify-between rounded-md px-3 py-2 text-left text-sm transition-none md:min-h-0 md:py-2 ${
                            isSelected ? 'dropdown-option-selected' : 'hover-surface'
                          }`}
                          onClick={() => {
                            setSelectedUser(value);
                            close();
                          }}
                        >
                          <span>{label}</span>
                          {isSelected && (
                            <span className="dropdown-option-check" aria-hidden="true">
                              <svg
                                className="h-3 w-3"
                                viewBox="0 0 24 24"
                                fill="none"
                                stroke="currentColor"
                                strokeWidth="3"
                              >
                                <path
                                  strokeLinecap="round"
                                  strokeLinejoin="round"
                                  d="m5 13 4 4L19 7"
                                />
                              </svg>
                            </span>
                          )}
                        </button>
                      );
                    })}
                  </div>
                )}
              </Dropdown>
            )}
            {isAdmin && (
              <button
                type="button"
                onClick={() =>
                  handleTabChange(effectiveActiveTab === 'rejected' ? 'all' : 'rejected')
                }
                className={activityHeaderIconClass(effectiveActiveTab === 'rejected')}
                title={
                  effectiveActiveTab === 'rejected' ? 'Back to activity' : 'Open rejected requests'
                }
                aria-label={
                  effectiveActiveTab === 'rejected' ? 'Back to activity' : 'Open rejected requests'
                }
                aria-pressed={effectiveActiveTab === 'rejected'}
              >
                <svg
                  className="h-5 w-5"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="1.75"
                  aria-hidden="true"
                >
                  <circle cx="12" cy="12" r="8.25" />
                  <path strokeLinecap="round" strokeLinejoin="round" d="M6.2 6.2l11.6 11.6" />
                </svg>
              </button>
            )}
            <button
              type="button"
              onClick={() => handleTabChange(effectiveActiveTab === 'history' ? 'all' : 'history')}
              className={activityHeaderIconClass(effectiveActiveTab === 'history')}
              title={effectiveActiveTab === 'history' ? 'Back to activity' : 'Open history'}
              aria-label={effectiveActiveTab === 'history' ? 'Back to activity' : 'Open history'}
              aria-pressed={effectiveActiveTab === 'history'}
            >
              <svg
                className="h-5 w-5"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="1.75"
                aria-hidden="true"
              >
                <path strokeLinecap="round" strokeLinejoin="round" d="M12 6v6l3.75 2.25" />
                <path strokeLinecap="round" strokeLinejoin="round" d="M3 3v4.5h4.5" />
                <path
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  d="M3.75 12a8.25 8.25 0 1 0 3.37-6.63"
                />
              </svg>
            </button>
            <button
              type="button"
              onClick={closeWithSwipeDown}
              className={activityHeaderIconClass(false)}
              aria-label="Close activity sidebar"
            >
              <svg
                className="h-5 w-5"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="1.75"
                aria-hidden="true"
              >
                <path strokeLinecap="round" strokeLinejoin="round" d="M6 18L18 6M6 6l12 12" />
              </svg>
            </button>
          </div>
        </div>

        {effectiveActiveTab === 'rejected' && (
          <div className="mt-2 flex items-center justify-end text-sm">
            <label className="inline-flex cursor-pointer items-center gap-2 opacity-80">
              <input
                type="checkbox"
                checked={showHiddenRejected}
                onChange={(event) => setShowHiddenRejected(event.target.checked)}
              />
              Show hidden ({hiddenRejectedCount})
            </label>
          </div>
        )}

        {effectiveActiveTab !== 'history' && effectiveActiveTab !== 'rejected' && (
          <div className="-mx-4 mt-2 border-b border-(--border-muted) px-4">
            <div className="relative flex gap-1">
              <button
                type="button"
                ref={(el) => {
                  tabRefs.current.all = el;
                }}
                onClick={() => handleTabChange('all')}
                className={`relative z-10 inline-flex min-h-11 items-center gap-1.5 rounded-t-xl border-b-2 border-transparent px-3 py-2 text-sm font-medium whitespace-nowrap transition-none ${
                  effectiveActiveTab === 'all'
                    ? 'text-(--direct-accent-text)'
                    : 'press-gray-text text-gray-600 dark:text-gray-400'
                }`}
                aria-current={effectiveActiveTab === 'all' ? 'page' : undefined}
              >
                <span>All</span>
              </button>
              <button
                type="button"
                ref={(el) => {
                  tabRefs.current.downloads = el;
                }}
                onClick={() => handleTabChange('downloads')}
                className={`relative z-10 inline-flex min-h-11 items-center gap-1.5 rounded-t-xl border-b-2 border-transparent px-3 py-2 text-sm font-medium whitespace-nowrap transition-none ${
                  effectiveActiveTab === 'downloads'
                    ? 'text-(--direct-accent-text)'
                    : 'press-gray-text text-gray-600 dark:text-gray-400'
                }`}
                aria-current={effectiveActiveTab === 'downloads' ? 'page' : undefined}
              >
                <span>Downloads</span>
                {mergedDownloadItems.length > 0 && (
                  <span className="inline-flex h-[18px] min-w-[18px] items-center justify-center rounded-full bg-(--direct-accent-soft) px-1 text-[11px] leading-none font-semibold text-(--direct-accent-text)">
                    {mergedDownloadItems.length}
                  </span>
                )}
              </button>
              {showRequestsTab && (
                <button
                  type="button"
                  ref={(el) => {
                    tabRefs.current.requests = el;
                  }}
                  onClick={() => handleTabChange('requests')}
                  className={`relative z-10 inline-flex min-h-11 items-center gap-1.5 rounded-t-xl border-b-2 border-transparent px-3 py-2 text-sm font-medium whitespace-nowrap transition-none ${
                    effectiveActiveTab === 'requests'
                      ? 'text-(--direct-accent-text)'
                      : 'press-gray-text text-gray-600 dark:text-gray-400'
                  }`}
                  aria-current={effectiveActiveTab === 'requests' ? 'page' : undefined}
                >
                  <span>Requests</span>
                  {pendingRequestCount > 0 && (
                    <span
                      className={`inline-flex h-[18px] min-w-[18px] items-center justify-center rounded-full px-1 text-[11px] leading-none font-semibold ${
                        effectiveActiveTab === 'requests'
                          ? 'bg-amber-500/20 text-amber-700 dark:text-amber-300'
                          : 'bg-amber-500/15 text-amber-700 dark:text-amber-300'
                      }`}
                    >
                      {pendingRequestCount}
                    </span>
                  )}
                </button>
              )}
              <span
                ref={indicatorRef}
                aria-hidden="true"
                className="pointer-events-none absolute bottom-0 left-0 h-0.5 bg-(--sky-selection-bg)"
              />
            </div>
          </div>
        )}
      </div>

      <div
        ref={scrollViewportRef}
        className="flex-1 touch-pan-y touch-pinch-zoom overflow-y-auto overscroll-y-contain px-4 pt-3"
        style={{ paddingBottom: 'calc(1rem + env(safe-area-inset-bottom))' }}
        onTouchStart={handleContentTouchStart}
        onTouchMove={handleContentTouchMove}
        onTouchEnd={handleContentTouchEnd}
        onTouchCancel={handleContentTouchCancel}
      >
        {(() => {
          if (visibleItems.length === 0) {
            return <p className="mt-8 text-center text-sm opacity-70">{emptyStateMessage}</p>;
          }

          if (contentTab === 'rejected') {
            return (
              <div className="divide-y divide-[color-mix(in_srgb,var(--border-muted)_60%,transparent)]">
                {visibleItems.map((item) => (
                  <ActivityCard
                    key={item.id}
                    item={item}
                    isAdmin={isAdmin}
                    onShowBookDetails={onShowBookDetails}
                    canOpenBookDetails={canOpenBookDetails}
                    showToast={showToast}
                    onRequestReopen={onRequestReopen ? handleRejectedReopen : undefined}
                    onRequestSetHidden={setRejectedHidden}
                  />
                ))}
              </div>
            );
          }

          if (contentTab === 'history') {
            return (
              <div className="divide-y divide-[color-mix(in_srgb,var(--border-muted)_60%,transparent)]">
                {visibleItems.map((item) => (
                  <ActivityCard
                    key={item.id}
                    item={item}
                    isAdmin={isAdmin}
                    onShowBookDetails={onShowBookDetails}
                    canOpenBookDetails={canOpenBookDetails}
                    showToast={showToast}
                    onRequestReopen={onRequestReopen}
                  />
                ))}
                {historyHasMore && (
                  <div className="pt-3 text-center">
                    <button
                      type="button"
                      onClick={() => onHistoryLoadMore?.()}
                      disabled={historyLoading}
                      className="press-link inline-flex min-h-11 items-center justify-center rounded-xl px-3 text-sm text-(--direct-accent-text) disabled:opacity-60 sm:min-h-9"
                    >
                      {historyLoading ? 'Loading...' : 'Load more'}
                    </button>
                  </div>
                )}
              </div>
            );
          }

          return groupedVisibleItems.map((group) => {
            const rowLimit = rowLimits[group.key] ?? INITIAL_ACTIVITY_ROWS;
            const isCollapsed = contentTab !== 'downloads' && (collapsedGroups[group.key] ?? false);
            return (
              <section
                key={group.key}
                className={group.items.length === 0 ? 'hidden' : 'mb-4 last:mb-0'}
              >
                <button
                  type="button"
                  onClick={() =>
                    setCollapsedGroups((prev) => ({ ...prev, [group.key]: !prev[group.key] }))
                  }
                  className={`press-opacity mb-2 flex w-full cursor-pointer items-center justify-between text-xs font-semibold tracking-wider uppercase opacity-70 transition-opacity ${
                    contentTab === 'downloads' ? 'hidden' : ''
                  }`}
                >
                  <div className="flex items-center gap-1.5">
                    <svg
                      className={`h-3 w-3 transition-transform ${collapsedGroups[group.key] ? '-rotate-90' : ''}`}
                      fill="none"
                      stroke="currentColor"
                      viewBox="0 0 24 24"
                      strokeWidth="1.5"
                    >
                      <path
                        strokeLinecap="round"
                        strokeLinejoin="round"
                        d="m19.5 8.25-7.5 7.5-7.5-7.5"
                      />
                    </svg>
                    <span>{group.label}</span>
                  </div>
                  <span className="inline-flex h-5 min-w-5 items-center justify-center rounded-full bg-gray-500/10 px-1.5 text-[11px] leading-none dark:bg-gray-400/10">
                    {group.items.length}
                  </span>
                </button>
                {group.hint && !isCollapsed && (
                  <p className="px-0 pb-1.5 text-xs leading-snug opacity-60">{group.hint}</p>
                )}
                {!isCollapsed && (
                  <div
                    key="rows"
                    className="divide-y divide-[color-mix(in_srgb,var(--border-muted)_60%,transparent)]"
                  >
                    {group.items.slice(0, rowLimit).map((item) => {
                      const showRequestActions = contentTab === 'requests' || contentTab === 'all';
                      const requestId = item.requestId;
                      const shouldShowRejectDialog =
                        showRequestActions &&
                        effectiveRejectingRequest !== null &&
                        requestId === effectiveRejectingRequest.requestId;
                      const requestRecord = item.requestRecord;
                      const canShowRequestReview =
                        showRequestActions &&
                        isAdmin &&
                        item.kind === 'request' &&
                        typeof requestId === 'number' &&
                        requestRecord?.status === 'pending';
                      const shouldShowRequestReview =
                        canShowRequestReview &&
                        effectiveReviewingRequestId !== null &&
                        requestId === effectiveReviewingRequestId &&
                        requestRecord !== undefined;

                      return (
                        <div key={item.id}>
                          <ActivityCard
                            item={item}
                            isAdmin={isAdmin}
                            onShowBookDetails={onShowBookDetails}
                            canOpenBookDetails={canOpenBookDetails}
                            showToast={showToast}
                            onDownloadCancel={onCancel}
                            onDownloadRetry={onRetry}
                            onDownloadDismiss={onDownloadDismiss}
                            onRequestCancel={
                              onRequestCancel
                                ? (nextRequestId) => {
                                    void onRequestCancel(nextRequestId);
                                  }
                                : undefined
                            }
                            onRequestApprove={onRequestApprove}
                            onRequestDismiss={onRequestDismiss}
                            onRequestReject={
                              showRequestActions && onRequestReject
                                ? (nextRequestId) => {
                                    setReviewingRequestId(null);
                                    setRejectingRequest({ requestId: nextRequestId });
                                  }
                                : undefined
                            }
                            onRequestReopen={onRequestReopen}
                            showRequestDetailsToggle={canShowRequestReview}
                            isRequestDetailsOpen={shouldShowRequestReview}
                            isSelected={shouldShowRequestReview || shouldShowRejectDialog}
                            onRequestReviewApprove={
                              onRequestApprove
                                ? async (approvedRequestId, record, options) => {
                                    await onRequestApprove(approvedRequestId, record, options);
                                    setReviewingRequestId(null);
                                  }
                                : undefined
                            }
                            isRequestRejectOpen={shouldShowRejectDialog}
                            onRequestRejectClose={() => setRejectingRequest(null)}
                            onRequestRejectConfirm={
                              onRequestReject
                                ? async (rejectedRequestId, adminNote) => {
                                    await onRequestReject(rejectedRequestId, adminNote);
                                    setRejectingRequest(null);
                                  }
                                : undefined
                            }
                            onRequestDetailsToggle={
                              canShowRequestReview && typeof requestId === 'number'
                                ? () => {
                                    if (shouldShowRejectDialog) {
                                      setRejectingRequest(null);
                                      return;
                                    }
                                    setRejectingRequest(null);
                                    setReviewingRequestId((current) =>
                                      current === requestId ? null : requestId,
                                    );
                                  }
                                : undefined
                            }
                            onRequestDetailsOpen={
                              canShowRequestReview && typeof requestId === 'number'
                                ? () => {
                                    setRejectingRequest(null);
                                    setReviewingRequestId(requestId);
                                  }
                                : undefined
                            }
                          />
                        </div>
                      );
                    })}
                  </div>
                )}
                {!isCollapsed && group.items.length > rowLimit && (
                  <div className="pt-2 text-center">
                    <button
                      type="button"
                      onClick={() =>
                        setRowLimits((limits) => ({
                          ...limits,
                          [group.key]:
                            (limits[group.key] ?? INITIAL_ACTIVITY_ROWS) + ACTIVITY_ROW_STEP,
                        }))
                      }
                      className="press-link inline-flex min-h-11 items-center justify-center rounded-xl px-3 text-sm text-(--direct-accent-text) sm:min-h-9"
                    >
                      Show {Math.min(ACTIVITY_ROW_STEP, group.items.length - rowLimit)} more
                    </button>
                  </div>
                )}
              </section>
            );
          });
        })()}
      </div>

      {(contentTab === 'downloads' || contentTab === 'all' || contentTab === 'requests') &&
        clearCompletedTargets.length > 0 && (
          <div
            className="flex items-center justify-center border-t p-3"
            style={{
              borderColor: 'var(--border-muted)',
              paddingBottom: 'calc(0.75rem + env(safe-area-inset-bottom))',
            }}
          >
            <button
              type="button"
              onClick={() => onClearCompleted(clearCompletedTargets)}
              className="hover-surface press-gray-soft-text inline-flex min-h-11 items-center justify-center rounded-xl px-4 text-sm font-medium text-gray-500 transition-none sm:min-h-9 dark:text-gray-400"
            >
              Clear Completed
            </button>
          </div>
        )}

      {contentTab === 'history' && historyItems.length > 0 && (
        <div
          className="flex items-center justify-center border-t p-3"
          style={{
            borderColor: 'var(--border-muted)',
            paddingBottom: 'calc(0.75rem + env(safe-area-inset-bottom))',
          }}
        >
          <button
            type="button"
            onClick={onClearHistory}
            className="hover-surface press-gray-soft-text inline-flex min-h-11 items-center justify-center rounded-xl px-4 text-sm font-medium text-gray-500 transition-none sm:min-h-9 dark:text-gray-400"
          >
            Clear History
          </button>
        </div>
      )}
    </>
  );

  if (isPinnedOpen) {
    const handlePinnedWheel = (event: WheelEvent<HTMLElement>) => {
      const viewport = scrollViewportRef.current;
      if (!viewport) {
        return;
      }
      // Keep wheel/trackpad scrolling contained to the pinned activity panel.
      event.preventDefault();
      event.stopPropagation();
      viewport.scrollTop += event.deltaY;
    };

    return (
      <aside
        className="fixed right-0 z-30 hidden w-96 flex-col overflow-hidden rounded-2xl border border-(--border-muted) bg-(--pinned-panel-bg) shadow-lg lg:flex"
        style={{
          top: `${pinnedTopOffset}px`,
          height: `calc(100dvh - ${pinnedTopOffset}px - 0.75rem)`,
          right: '0.75rem',
        }}
        onWheel={handlePinnedWheel}
        aria-hidden={!isOpen}
      >
        {panel}
      </aside>
    );
  }

  return (
    <>
      <button
        ref={backdropRef}
        type="button"
        className={`fixed inset-0 z-45 bg-black/60 transition-opacity duration-300 ease-[cubic-bezier(0.32,0.72,0,1)] max-sm:bg-transparent ${
          drawerVisible ? 'opacity-100' : 'pointer-events-none opacity-0'
        }`}
        onClick={onClose}
        aria-label="Close activity sidebar"
        tabIndex={-1}
      />

      <aside
        ref={asideRef}
        data-activity-drawer-open={drawerVisible ? 'true' : 'false'}
        className={`activity-drawer fixed top-0 right-0 z-50 flex h-full w-full flex-col transition-transform duration-300 ease-[cubic-bezier(0.32,0.72,0,1)] sm:inset-y-3 sm:h-auto sm:w-96 sm:rounded-2xl sm:border sm:border-(--border-muted) ${
          drawerVisible
            ? 'translate-x-0 sm:right-3 sm:shadow-2xl'
            : 'pointer-events-none translate-x-[calc(100%+1rem)] shadow-none sm:right-0'
        }`}
        style={{ background: 'var(--panel-bg)' }}
        aria-hidden={!isOpen}
        onTouchStartCapture={handleCloseSwipeStart}
        onTouchMoveCapture={handleCloseSwipeMove}
        onTouchEndCapture={handleCloseSwipeEnd}
        onTouchCancelCapture={handleCloseSwipeCancel}
        onClickCapture={handleCloseSwipeClickCapture}
      >
        {panel}
      </aside>
    </>
  );
};
