import {
  useState,
  useCallback,
  useRef,
  useMemo,
  type MouseEvent as ReactMouseEvent,
  type TouchEvent as ReactTouchEvent,
} from 'react';

import { useSearchMode } from '../../contexts/SearchModeContext';
import { useBackButtonHandler } from '../../hooks/useBackButton';
import { useBodyScrollLock } from '../../hooks/useBodyScrollLock';
import { useDialogFocus } from '../../hooks/useDialogFocus';
import { useEscapeKey } from '../../hooks/useEscapeKey';
import { useMediaQuery } from '../../hooks/useMediaQuery';
import { useMountEffect } from '../../hooks/useMountEffect';
import { useSettings } from '../../hooks/useSettings';
import { getAdminSettingsOverridesSummary, getSettingsTab } from '../../services/api';
import { hasOpenFloatingDropdownWithin } from '../../utils/dialogFocus';
import { prefersReducedMotion } from '../../utils/prefersReducedMotion';
import { getNextOidcScopes } from '../../utils/settingsValues';
import { SettingsContent } from './SettingsContent';
import { SettingsHeader } from './SettingsHeader';
import { SettingsSidebar } from './SettingsSidebar';

interface SettingsModalProps {
  isOpen: boolean;
  authMode: string;
  onClose: () => void;
  onShowToast?: (message: string, type: 'success' | 'error' | 'info') => void;
  onSettingsSaved?: () => void;
  onRefreshAuth?: () => Promise<void>;
}

export const SettingsModal = ({
  isOpen,
  authMode,
  onClose,
  onShowToast,
  onSettingsSaved,
  onRefreshAuth,
}: SettingsModalProps) => {
  const isMobile = useMediaQuery('(max-width: 767px)');
  const [isClosing, setIsClosing] = useState(false);
  const [sessionVersion, setSessionVersion] = useState(0);
  const mobileDetailStateRef = useRef<{
    isOpen: boolean;
    closeDetail: (() => void) | null;
  }>({
    isOpen: false,
    closeDetail: null,
  });

  const registerMobileDetailState = useCallback(
    (detailOpen: boolean, closeDetail: (() => void) | null) => {
      mobileDetailStateRef.current = { isOpen: detailOpen, closeDetail };
    },
    [],
  );

  const handleClose = useCallback(() => {
    const surface =
      isMobile && typeof document !== 'undefined'
        ? document.querySelector<HTMLElement>('[data-settings-surface]')
        : null;
    if (surface && !prefersReducedMotion()) {
      surface.style.pointerEvents = 'none';
      surface.style.animation = 'none';
      surface.style.willChange = 'transform';
      surface.style.transition = 'none';
      surface.getBoundingClientRect();
      surface.style.transition = 'transform 240ms cubic-bezier(0.32, 0.72, 0, 1)';
      surface.style.transform = 'translate3d(100%, 0, 0)';
      window.setTimeout(() => {
        onClose();
        setSessionVersion((current) => current + 1);
      }, 240);
      return;
    }
    setIsClosing(true);
    setTimeout(() => {
      onClose();
      setIsClosing(false);
      setSessionVersion((current) => current + 1);
    }, 220);
  }, [isMobile, onClose]);

  const handleEscape = useCallback(() => {
    // Let an open dropdown owned by Settings consume Escape first.
    if (hasOpenFloatingDropdownWithin('[data-settings-surface]')) {
      return;
    }
    if (isMobile && mobileDetailStateRef.current.isOpen) {
      mobileDetailStateRef.current.closeDetail?.();
      return;
    }

    handleClose();
  }, [handleClose, isMobile]);

  useBodyScrollLock(isOpen);
  useEscapeKey(isOpen, handleEscape);
  useBackButtonHandler(isOpen, 50, handleClose);

  if (!isOpen && !isClosing) return null;

  return (
    <SettingsModalSession
      key={sessionVersion}
      isOpen={isOpen}
      isClosing={isClosing}
      isMobile={isMobile}
      authMode={authMode}
      onClose={handleClose}
      onShowToast={onShowToast}
      onSettingsSaved={onSettingsSaved}
      onRefreshAuth={onRefreshAuth}
      onMobileDetailChange={registerMobileDetailState}
    />
  );
};

interface SettingsModalSessionProps {
  isOpen: boolean;
  isClosing: boolean;
  isMobile: boolean;
  authMode: string;
  onClose: () => void;
  onShowToast?: (message: string, type: 'success' | 'error' | 'info') => void;
  onSettingsSaved?: () => void;
  onRefreshAuth?: () => Promise<void>;
  onMobileDetailChange: (isOpen: boolean, closeDetail: (() => void) | null) => void;
}

interface SettingsModalTabSyncProps {
  selectedTab: string;
  refreshOverrideSummaryForTab: (tabName: string) => Promise<void>;
  setSecurityAccessError: (message: string | null) => void;
}

const SettingsModalTabSync = ({
  selectedTab,
  refreshOverrideSummaryForTab,
  setSecurityAccessError,
}: SettingsModalTabSyncProps) => {
  useMountEffect(() => {
    let cancelled = false;

    void refreshOverrideSummaryForTab(selectedTab);

    if (selectedTab !== 'security') {
      setSecurityAccessError(null);
    } else {
      void getSettingsTab('security')
        .then(() => {
          if (!cancelled) {
            setSecurityAccessError(null);
          }
        })
        .catch((err) => {
          if (cancelled) {
            return;
          }

          const message = err instanceof Error ? err.message : 'Failed to load security settings';
          if (message.toLowerCase().includes('admin access required')) {
            setSecurityAccessError(message);
            return;
          }

          setSecurityAccessError(null);
        });
    }

    return () => {
      cancelled = true;
    };
  });

  return null;
};

const SWIPE_EDGE_GUARD_PX = 28;

const resetRootSwipeVisual = (root: HTMLDivElement | null, animate: boolean) => {
  if (!root) {
    return;
  }
  if (animate && !prefersReducedMotion()) {
    root.style.transition = 'none';
    root.getBoundingClientRect();
    root.style.transition = 'transform 240ms cubic-bezier(0.32, 0.72, 0, 1)';
  } else {
    root.style.transition = '';
  }
  root.style.transform = '';
  root.style.willChange = '';
};

const SettingsModalSession = ({
  isOpen,
  isClosing,
  isMobile,
  authMode,
  onClose,
  onShowToast,
  onSettingsSaved,
  onRefreshAuth,
  onMobileDetailChange,
}: SettingsModalSessionProps) => {
  const {
    tabs,
    groups,
    isLoading,
    error,
    selectedTab,
    setSelectedTab,
    values,
    updateValue,
    hasChanges,
    saveTab,
    executeAction,
    isSaving,
  } = useSettings();

  const { isUniversalMode } = useSearchMode();

  const [showMobileDetail, setShowMobileDetail] = useState(false);
  const [isDetailBackClosing, setIsDetailBackClosing] = useState(false);
  const mobileDetailRef = useRef<HTMLDivElement | null>(null);
  const detailSwipeRef = useRef<{ x: number; y: number; time: number } | null>(null);
  const detailSwipeAxisRef = useRef<'none' | 'x' | 'y'>('none');
  const detailSwipeExitTimerRef = useRef<number | null>(null);
  const detailBackTimerRef = useRef<number | null>(null);
  const detailSwipeClosingRef = useRef(false);
  const suppressSwipeClickRef = useRef(false);
  const rootSwipeRef = useRef<{ x: number; y: number; time: number } | null>(null);
  const rootSwipeAxisRef = useRef<'none' | 'x' | 'y'>('none');
  const [securityAccessError, setSecurityAccessError] = useState<string | null>(null);
  const [tabOverrideSummaries, setTabOverrideSummaries] = useState<
    Record<
      string,
      Record<
        string,
        { count: number; users: Array<{ userId: number; username: string; value: unknown }> }
      >
    >
  >({});
  const overrideSummaryRequestIdRef = useRef(0);
  const dialogFocus = useDialogFocus();

  const handleClose = useCallback(() => {
    // Keep the current view (including an open sub-setting) mounted through the modal's
    // fade-out; resetting showMobileDetail here would flash the root list behind the fade.
    onMobileDetailChange(false, null);
    onClose();
  }, [onClose, onMobileDetailChange]);

  const refreshOverrideSummaryForTab = useCallback(async (tabName: string) => {
    const requestId = ++overrideSummaryRequestIdRef.current;
    try {
      const data = await getAdminSettingsOverridesSummary(tabName);
      if (overrideSummaryRequestIdRef.current !== requestId) {
        return;
      }
      setTabOverrideSummaries((prev) => ({
        ...prev,
        [tabName]: data.keys || {},
      }));
    } catch {
      if (overrideSummaryRequestIdRef.current !== requestId) {
        return;
      }
      setTabOverrideSummaries((prev) => ({
        ...prev,
        [tabName]: {},
      }));
    }
  }, []);

  const finishBack = useCallback(() => {
    if (detailBackTimerRef.current !== null) {
      window.clearTimeout(detailBackTimerRef.current);
      detailBackTimerRef.current = null;
    }
    setIsDetailBackClosing(false);
    detailSwipeClosingRef.current = false;
    setShowMobileDetail(false);
    onMobileDetailChange(false, null);
  }, [onMobileDetailChange]);

  const handleBack = useCallback(() => {
    if (detailSwipeExitTimerRef.current !== null) {
      window.clearTimeout(detailSwipeExitTimerRef.current);
      detailSwipeExitTimerRef.current = null;
    }
    if (!showMobileDetail || prefersReducedMotion()) {
      finishBack();
      return;
    }
    if (isDetailBackClosing) {
      return;
    }
    // A tap on Back bubbles through touchstart; make sure any inline swipe/reset
    // styles left on the detail cannot suppress the CSS exit animation.
    const detail = mobileDetailRef.current;
    if (detail) {
      detail.style.animation = '';
      detail.style.transition = '';
      detail.style.transform = '';
      detail.style.opacity = '';
      detail.style.willChange = '';
    }
    setIsDetailBackClosing(true);
    detailBackTimerRef.current = window.setTimeout(finishBack, 300);
  }, [finishBack, isDetailBackClosing, showMobileDetail]);

  useBackButtonHandler(isMobile && showMobileDetail, 50, handleBack);

  useMountEffect(() => () => {
    if (detailSwipeExitTimerRef.current !== null) {
      window.clearTimeout(detailSwipeExitTimerRef.current);
      detailSwipeExitTimerRef.current = null;
    }
    if (detailBackTimerRef.current !== null) {
      window.clearTimeout(detailBackTimerRef.current);
      detailBackTimerRef.current = null;
    }
    detailSwipeClosingRef.current = false;
  });

  const resetDetailSwipeVisual = (animate: boolean) => {
    const detail = mobileDetailRef.current;
    if (!detail) {
      return;
    }
    if (animate && !prefersReducedMotion()) {
      detail.style.transition = 'none';
      detail.getBoundingClientRect();
      detail.style.transition = 'transform 240ms cubic-bezier(0.32, 0.72, 0, 1)';
    } else {
      detail.style.transition = '';
    }
    detail.style.transform = '';
    detail.style.opacity = '';
    detail.style.willChange = '';
  };

  const handleSwipeClickCapture = (event: ReactMouseEvent<HTMLDivElement>) => {
    if (suppressSwipeClickRef.current) {
      event.preventDefault();
      event.stopPropagation();
      suppressSwipeClickRef.current = false;
    }
  };

  const handleDetailTouchStart = (event: ReactTouchEvent<HTMLDivElement>) => {
    detailSwipeAxisRef.current = 'none';
    suppressSwipeClickRef.current = false;
    if (!showMobileDetail || detailSwipeClosingRef.current || event.touches.length !== 1) {
      detailSwipeRef.current = null;
      return;
    }
    const target = event.target;
    const element = target instanceof Element ? target : null;
    if (
      element?.closest(
        '[data-no-swipe], [data-focus-scope="floating"], input, textarea, select, [contenteditable="true"]',
      )
    ) {
      detailSwipeRef.current = null;
      return;
    }
    const touch = event.touches[0];
    if (
      touch.clientX <= SWIPE_EDGE_GUARD_PX ||
      touch.clientX >= (window.innerWidth || 0) - SWIPE_EDGE_GUARD_PX
    ) {
      detailSwipeRef.current = null;
      return;
    }
    detailSwipeRef.current = {
      x: touch.clientX,
      y: touch.clientY,
      time: performance.now(),
    };
  };

  const handleDetailTouchMove = (event: ReactTouchEvent<HTMLDivElement>) => {
    const start = detailSwipeRef.current;
    if (!start || event.touches.length !== 1 || detailSwipeAxisRef.current === 'y') {
      return;
    }
    const touch = event.touches[0];
    const deltaX = touch.clientX - start.x;
    const deltaY = touch.clientY - start.y;
    if (detailSwipeAxisRef.current === 'none') {
      if (Math.abs(deltaX) < 6 && Math.abs(deltaY) < 6) {
        return;
      }
      if (deltaX > 0 && deltaX > Math.abs(deltaY) * 1.2) {
        detailSwipeAxisRef.current = 'x';
        suppressSwipeClickRef.current = true;
      } else {
        detailSwipeAxisRef.current = 'y';
        detailSwipeRef.current = null;
        return;
      }
    }
    const detail = mobileDetailRef.current;
    if (!detail) {
      return;
    }
    const width = window.innerWidth || 1;
    const offset = Math.max(0, Math.min(width, deltaX));
    detail.style.animation = 'none';
    detail.style.transition = 'none';
    detail.style.willChange = 'transform';
    detail.style.transform = `translate3d(${offset}px, 0, 0)`;
  };

  const handleDetailTouchEnd = (event: ReactTouchEvent<HTMLDivElement>) => {
    const start = detailSwipeRef.current;
    detailSwipeRef.current = null;
    const axis = detailSwipeAxisRef.current;
    detailSwipeAxisRef.current = 'none';
    if (!start) {
      if (!detailSwipeClosingRef.current) {
        resetDetailSwipeVisual(true);
      }
      return;
    }
    const touch = event.changedTouches[0];
    const elapsed = Math.max(performance.now() - start.time, 1);
    const deltaX = touch ? touch.clientX - start.x : 0;
    const deltaY = touch ? touch.clientY - start.y : 0;
    const horizontal = axis === 'x' || (deltaX > 0 && deltaX >= Math.abs(deltaY) * 1.5);
    const flick = deltaX >= 20 && deltaX / elapsed > 0.5;
    const passed =
      showMobileDetail &&
      horizontal &&
      elapsed <= 800 &&
      (deltaX >= Math.min(90, (window.innerWidth || 1) * 0.25) || flick);
    if (!passed) {
      resetDetailSwipeVisual(true);
      return;
    }
    if (prefersReducedMotion()) {
      resetDetailSwipeVisual(false);
      finishBack();
      return;
    }
    const detail = mobileDetailRef.current;
    if (!detail) {
      finishBack();
      return;
    }
    const easing = 'cubic-bezier(0.32, 0.72, 0, 1)';
    detail.style.willChange = 'transform';
    detail.style.transition = 'none';
    detail.getBoundingClientRect();
    detail.style.transition = `transform 240ms ${easing}`;
    detail.style.transform = 'translate3d(100%, 0, 0)';
    detailSwipeClosingRef.current = true;
    detailSwipeExitTimerRef.current = window.setTimeout(() => {
      detailSwipeExitTimerRef.current = null;
      detailSwipeClosingRef.current = false;
      finishBack();
    }, 260);
  };

  const handleDetailTouchCancel = () => {
    detailSwipeRef.current = null;
    detailSwipeAxisRef.current = 'none';
    if (!detailSwipeClosingRef.current) {
      resetDetailSwipeVisual(true);
    }
  };

  const handleRootTouchStart = (event: ReactTouchEvent<HTMLDivElement>) => {
    if (showMobileDetail) {
      return;
    }
    rootSwipeAxisRef.current = 'none';
    suppressSwipeClickRef.current = false;
    if (event.touches.length !== 1) {
      rootSwipeRef.current = null;
      return;
    }
    const target = event.target;
    const element = target instanceof Element ? target : null;
    if (
      element?.closest(
        '[data-no-swipe], [data-focus-scope="floating"], input, textarea, select, [contenteditable="true"]',
      )
    ) {
      rootSwipeRef.current = null;
      return;
    }
    const root = event.currentTarget;
    root.style.animation = 'none';
    root.style.transition = '';
    root.style.transform = '';
    root.style.willChange = '';
    const touch = event.touches[0];
    if (
      touch.clientX <= SWIPE_EDGE_GUARD_PX ||
      touch.clientX >= (window.innerWidth || 0) - SWIPE_EDGE_GUARD_PX
    ) {
      rootSwipeRef.current = null;
      return;
    }
    rootSwipeRef.current = {
      x: touch.clientX,
      y: touch.clientY,
      time: performance.now(),
    };
  };

  const handleRootTouchMove = (event: ReactTouchEvent<HTMLDivElement>) => {
    const start = rootSwipeRef.current;
    if (
      !start ||
      showMobileDetail ||
      event.touches.length !== 1 ||
      rootSwipeAxisRef.current === 'y'
    ) {
      return;
    }
    const touch = event.touches[0];
    const deltaX = touch.clientX - start.x;
    const deltaY = touch.clientY - start.y;
    if (rootSwipeAxisRef.current === 'none') {
      if (Math.abs(deltaX) < 6 && Math.abs(deltaY) < 6) {
        return;
      }
      if (deltaX > 0 && deltaX > Math.abs(deltaY) * 1.2) {
        rootSwipeAxisRef.current = 'x';
        suppressSwipeClickRef.current = true;
      } else {
        rootSwipeAxisRef.current = 'y';
        rootSwipeRef.current = null;
        return;
      }
    }
    const root = event.currentTarget;
    const offset = Math.max(0, deltaX);
    root.style.willChange = 'transform';
    root.style.transform = `translate3d(${offset}px, 0, 0)`;
  };

  const handleRootTouchEnd = (event: ReactTouchEvent<HTMLDivElement>) => {
    if (showMobileDetail) {
      return;
    }
    const start = rootSwipeRef.current;
    rootSwipeRef.current = null;
    const axis = rootSwipeAxisRef.current;
    rootSwipeAxisRef.current = 'none';
    if (!start) {
      resetRootSwipeVisual(event.currentTarget, true);
      return;
    }
    const touch = event.changedTouches[0];
    const elapsed = Math.max(performance.now() - start.time, 1);
    const deltaX = touch ? touch.clientX - start.x : 0;
    const deltaY = touch ? touch.clientY - start.y : 0;
    const horizontal = axis === 'x' || (deltaX > 0 && deltaX >= Math.abs(deltaY) * 1.5);
    const flick = deltaX >= 20 && deltaX / elapsed > 0.5;
    const passed =
      !showMobileDetail &&
      horizontal &&
      elapsed <= 800 &&
      (deltaX >= Math.min(90, (window.innerWidth || 1) * 0.25) || flick);
    if (passed) {
      handleClose();
      return;
    }
    resetRootSwipeVisual(event.currentTarget, true);
  };

  const handleRootTouchCancel = (event: ReactTouchEvent<HTMLDivElement>) => {
    if (showMobileDetail) {
      return;
    }
    rootSwipeRef.current = null;
    rootSwipeAxisRef.current = 'none';
    resetRootSwipeVisual(event.currentTarget, true);
  };

  const handleSelectTab = useCallback(
    (tabName: string) => {
      setSelectedTab(tabName);
      if (isMobile) {
        setIsDetailBackClosing(false);
        setShowMobileDetail(true);
        onMobileDetailChange(true, handleBack);
      }
    },
    [handleBack, isMobile, onMobileDetailChange, setSelectedTab],
  );

  const handleRefreshCurrentTabOverrideSummary = useCallback(() => {
    if (!selectedTab) {
      return;
    }
    void refreshOverrideSummaryForTab(selectedTab);
  }, [selectedTab, refreshOverrideSummaryForTab]);

  const handleSave = useCallback(async () => {
    if (!selectedTab) return;
    const result = await saveTab(selectedTab);
    if (result.success) {
      void refreshOverrideSummaryForTab(selectedTab);
      onShowToast?.(result.message, 'success');
      onSettingsSaved?.();
      if (result.requiresRestart) {
        setTimeout(() => {
          onShowToast?.('Some settings require a container restart to take effect', 'info');
        }, 500);
      }
    } else {
      onShowToast?.(result.message, 'error');
    }
  }, [selectedTab, saveTab, onShowToast, onSettingsSaved, refreshOverrideSummaryForTab]);

  const handleAction = useCallback(
    async (actionKey: string) => {
      if (!selectedTab) {
        return { success: false, message: 'No tab selected' };
      }

      if (selectedTab === 'security' && actionKey === 'open_users_tab') {
        setSelectedTab('users');
        if (isMobile) {
          setShowMobileDetail(true);
          onMobileDetailChange(true, handleBack);
        }
        return { success: true, message: 'Opening Users tab...' };
      }
      const result = await executeAction(selectedTab, actionKey);
      if (result.success) {
        void refreshOverrideSummaryForTab(selectedTab);
      }
      return result;
    },
    [
      handleBack,
      isMobile,
      onMobileDetailChange,
      refreshOverrideSummaryForTab,
      executeAction,
      selectedTab,
      setSelectedTab,
    ],
  );

  const handleFieldChange = useCallback(
    (key: string, value: unknown) => {
      if (!selectedTab) return;
      updateValue(selectedTab, key, value);

      if (selectedTab === 'security') {
        const nextScopes = getNextOidcScopes(values[selectedTab] || {}, key, value);
        if (nextScopes !== null) {
          updateValue(selectedTab, 'OIDC_SCOPES', nextScopes);
        }
      }
    },
    [selectedTab, updateValue, values],
  );

  const currentTabHasChanges = useMemo(
    () => (selectedTab ? hasChanges(selectedTab) : false),
    [selectedTab, hasChanges],
  );

  if (!isOpen && !isClosing) return null;

  const currentTab = tabs.find((t) => t.name === selectedTab);
  const currentTabDisplayName = currentTab?.displayName || 'Settings';
  const selectedTabSyncKey = isOpen && selectedTab ? selectedTab : null;
  const tabSync = selectedTabSyncKey ? (
    <SettingsModalTabSync
      key={selectedTabSyncKey}
      selectedTab={selectedTabSyncKey}
      refreshOverrideSummaryForTab={refreshOverrideSummaryForTab}
      setSecurityAccessError={setSecurityAccessError}
    />
  ) : null;
  const selectedAuthMethod = values.security?.AUTH_METHOD;
  const usersAuthMode = typeof selectedAuthMethod === 'string' ? selectedAuthMethod : authMode;
  const currentTabContent = currentTab ? (
    selectedTab === 'security' && securityAccessError ? (
      <div className="flex flex-1 flex-col items-center justify-center gap-3 p-8">
        <p className="text-sm opacity-60">{securityAccessError}</p>
      </div>
    ) : (
      <SettingsContent
        tab={currentTab}
        values={values[currentTab.name] || {}}
        onChange={handleFieldChange}
        onSave={handleSave}
        onAction={handleAction}
        isSaving={isSaving}
        hasChanges={currentTabHasChanges}
        isUniversalMode={isUniversalMode}
        overrideSummary={tabOverrideSummaries[currentTab.name]}
        customFieldContext={{
          authMode: usersAuthMode,
          onShowToast,
          onRefreshOverrideSummary: handleRefreshCurrentTabOverrideSummary,
          onRefreshAuth,
          onSettingsSaved,
        }}
      />
    )
  ) : null;

  if (isLoading) {
    return (
      <div className="fixed inset-0 z-50 flex items-center justify-center">
        {tabSync}
        <button
          type="button"
          className="absolute inset-0 bg-black/60"
          style={{ willChange: 'opacity', contain: 'strict' }}
          onClick={handleClose}
          tabIndex={-1}
          aria-label="Close settings"
        />
        <div
          className="relative rounded-2xl bg-(--panel-bg) p-8 shadow-2xl"
          {...dialogFocus}
          style={{ background: 'var(--panel-bg)' }}
          role="dialog"
          aria-modal="true"
          aria-label="Settings"
        >
          <div className="flex items-center gap-3">
            <svg className="h-5 w-5 animate-spin" viewBox="0 0 24 24">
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
            <span>Loading settings...</span>
          </div>
        </div>
      </div>
    );
  }

  if (error) {
    return (
      <div className="fixed inset-0 z-50 flex items-center justify-center">
        {tabSync}
        <button
          type="button"
          className="absolute inset-0 bg-black/60"
          style={{ willChange: 'opacity', contain: 'strict' }}
          onClick={handleClose}
          tabIndex={-1}
          aria-label="Close settings"
        />
        <div
          className="relative max-w-md rounded-2xl bg-(--panel-bg) p-8 shadow-2xl"
          {...dialogFocus}
          style={{ background: 'var(--panel-bg)' }}
          role="dialog"
          aria-modal="true"
          aria-label="Settings"
        >
          <div className="space-y-4 text-center">
            <div className="text-red-500">
              <svg
                className="mx-auto h-12 w-12"
                xmlns="http://www.w3.org/2000/svg"
                fill="none"
                viewBox="0 0 24 24"
                strokeWidth={1.5}
                stroke="currentColor"
              >
                <path
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  d="M12 9v3.75m9-.75a9 9 0 11-18 0 9 9 0 0118 0zm-9 3.75h.008v.008H12v-.008z"
                />
              </svg>
            </div>
            <p className="text-sm">{error}</p>
            <button
              type="button"
              onClick={handleClose}
              className="press-hover-surface rounded-xl border border-(--border-muted) bg-(--bg-soft) px-4 py-2 text-sm font-medium transition-colors"
            >
              Close
            </button>
          </div>
        </div>
      </div>
    );
  }

  if (isMobile) {
    return (
      <>
        {tabSync}
        <div
          data-settings-surface
          className="settings-root-enter fixed inset-0 z-50 flex touch-pan-y touch-pinch-zoom flex-col"
          {...dialogFocus}
          style={{ background: 'var(--panel-bg)' }}
          role="dialog"
          aria-modal="true"
          aria-label="Settings"
          onTouchStart={handleRootTouchStart}
          onTouchMove={handleRootTouchMove}
          onTouchEnd={handleRootTouchEnd}
          onTouchCancel={handleRootTouchCancel}
          onClickCapture={handleSwipeClickCapture}
        >
          <div
            className="settings-root-list flex min-h-0 flex-1 flex-col"
            aria-hidden={showMobileDetail || undefined}
            inert={showMobileDetail || undefined}
          >
            <SettingsHeader title="Settings" onClose={handleClose} />
            <SettingsSidebar
              tabs={tabs}
              groups={groups}
              selectedTab={selectedTab}
              onSelectTab={handleSelectTab}
              mode="list"
            />
          </div>
          {showMobileDetail && (
            <div
              key={selectedTab ?? 'settings-detail'}
              ref={mobileDetailRef}
              className={`absolute inset-0 z-10 flex min-h-0 touch-pan-y touch-pinch-zoom flex-col ${
                isDetailBackClosing ? 'settings-detail-exit' : 'settings-detail-enter'
              }`}
              style={{ background: 'var(--panel-bg)' }}
              onTouchStart={handleDetailTouchStart}
              onTouchMove={handleDetailTouchMove}
              onTouchEnd={handleDetailTouchEnd}
              onTouchCancel={handleDetailTouchCancel}
              onClickCapture={handleSwipeClickCapture}
              onAnimationEnd={(event) => {
                if (
                  event.target === event.currentTarget &&
                  event.animationName === 'settings-detail-exit' &&
                  isDetailBackClosing
                ) {
                  finishBack();
                }
              }}
            >
              <SettingsHeader
                title={currentTabDisplayName}
                showBack
                showClose={false}
                onBack={() => handleBack()}
                onClose={handleClose}
              />
              {currentTabContent}
            </div>
          )}
        </div>
      </>
    );
  }

  return (
    <div data-settings-surface className="fixed inset-0 z-50 flex items-center justify-center p-4">
      {tabSync}
      <button
        type="button"
        className={`absolute inset-0 bg-black/60 transition-opacity duration-[220ms] ${isClosing ? 'opacity-0' : 'opacity-100'}`}
        style={{ willChange: 'opacity', contain: 'strict' }}
        onClick={handleClose}
        tabIndex={-1}
        aria-label="Close settings"
      />

      <div
        className={`relative flex h-[85vh] max-h-[750px] w-full max-w-4xl flex-col overflow-hidden rounded-2xl border border-(--border-muted) shadow-2xl ${isClosing ? 'settings-modal-exit' : 'settings-modal-enter'}`}
        {...dialogFocus}
        style={{ background: 'var(--panel-bg)' }}
        role="dialog"
        aria-modal="true"
        aria-label="Settings"
      >
        <SettingsHeader title="Settings" onClose={handleClose} />

        <div className="flex min-h-0 flex-1">
          <SettingsSidebar
            tabs={tabs}
            groups={groups}
            selectedTab={selectedTab}
            onSelectTab={handleSelectTab}
            mode="sidebar"
          />

          {currentTabContent ? (
            <div
              key={selectedTab ?? 'settings-tab'}
              className="settings-tab-enter flex min-h-0 flex-1 flex-col"
            >
              {currentTabContent}
            </div>
          ) : (
            <div className="flex flex-1 items-center justify-center text-sm opacity-60">
              Select a category to configure
            </div>
          )}
        </div>
      </div>
    </div>
  );
};
