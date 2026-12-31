import type {
  MouseEvent as ReactMouseEvent,
  ReactNode,
  RefCallback,
  TouchEvent as ReactTouchEvent,
} from 'react';
import {
  forwardRef,
  useCallback,
  useId,
  useImperativeHandle,
  useLayoutEffect,
  useRef,
  useState,
} from 'react';
import { createPortal } from 'react-dom';

import { useBackButtonHandler } from '../hooks/useBackButton';
import { useBodyScrollLock } from '../hooks/useBodyScrollLock';
import { useDialogFocus } from '../hooks/useDialogFocus';
import { useEscapeKey } from '../hooks/useEscapeKey';
import { useLatestCallback } from '../hooks/useLatestCallback';
import { useMountEffect } from '../hooks/useMountEffect';
import { prefersReducedMotion } from '../utils/prefersReducedMotion';
import { resolveSheetClose } from '../utils/searchOptionsSheet';

interface SearchOptionsSheetProps {
  open: boolean;
  onClose: () => void;
  children: ReactNode;
  /** Called when the user swipes up anywhere on the sheet at the top of its scroll. */
  onSwipeUp?: () => void;
  /** Optional id so the trigger's aria-controls can reference the dialog. */
  id?: string;
  /**
   * Changes when the menu's contents change size by design (search mode, provider or
   * content type switch); the sheet then animates its height instead of jumping.
   */
  contentKey?: string;
}

/** Safety net in case `animationend` never fires (animations disabled, hidden tab). */
const EXIT_FALLBACK_MS = 400;

export interface SearchOptionsSheetHandle {
  requestClose: () => void;
}

/**
 * Phone presentation of the search-context menu: a modal bottom sheet.
 *
 * The menu used to expand inline under the search bar, which pushed the page around
 * and required the bar itself to move. A fixed sheet scrolls internally instead, so
 * the search layout never shifts and the bar stays put. Mount it only while open so
 * each open starts fresh; closing runs a short slide-down before `onClose` fires.
 */
export const SearchOptionsSheet = forwardRef<SearchOptionsSheetHandle, SearchOptionsSheetProps>(
  function SearchOptionsSheet({ open, onClose, children, onSwipeUp, id, contentKey = '' }, ref) {
    const titleId = useId();
    const [isClosing, setIsClosing] = useState(false);
    const [isSwipeClosing, setIsSwipeClosing] = useState(false);
    const closeTimerRef = useRef<number | null>(null);
    const closingRef = useRef(false);
    const swipeRef = useRef<{ x: number; y: number; time: number } | null>(null);
    const swipeAxisRef = useRef<'none' | 'x' | 'y' | 'up'>('none');
    const swipeDraggingRef = useRef(false);
    const swipeStartedOnHeaderRef = useRef(false);
    const suppressSheetClickRef = useRef(false);
    const notifiedCloseRef = useRef(false);
    const notifyClose = useLatestCallback(onClose);
    const notifySwipeUp = useLatestCallback(() => {
      onSwipeUp?.();
    });
    const canSwipeUp = useLatestCallback(() => Boolean(onSwipeUp));
    const sheetRef = useRef<HTMLDivElement>(null);
    const resizeObserverRef = useRef<ResizeObserver | null>(null);
    const heightTimerRef = useRef<number | null>(null);
    const heightAnimatingRef = useRef(false);
    const lastContentKeyRef = useRef(contentKey);
    const lastHeightRef = useRef<number | null>(null);
    const openAnimationDoneRef = useRef(prefersReducedMotion());

    const clearHeightAnimation = (el: HTMLDivElement) => {
      if (heightTimerRef.current !== null) {
        window.clearTimeout(heightTimerRef.current);
        heightTimerRef.current = null;
      }
      heightAnimatingRef.current = false;
      el.style.transition = '';
      el.style.height = '';
      el.style.overflow = '';
    };

    const animateSheetHeight = (
      el: HTMLDivElement,
      from: number,
      to: number,
      allowFollowUp = true,
    ) => {
      el.style.transition = 'none';
      el.style.height = `${from}px`;
      el.style.overflow = 'hidden';
      // Reading layout after the inline height commits it before the transition starts.
      lastHeightRef.current = el.getBoundingClientRect().height;
      el.style.transition = 'height 0.24s cubic-bezier(0.22, 1, 0.36, 1)';
      el.style.height = `${to}px`;
      heightAnimatingRef.current = true;
      if (heightTimerRef.current !== null) {
        window.clearTimeout(heightTimerRef.current);
      }
      heightTimerRef.current = window.setTimeout(() => {
        heightAnimatingRef.current = false;
        heightTimerRef.current = null;
        el.style.transition = '';
        el.style.height = '';
        el.style.overflow = '';
        const natural = el.getBoundingClientRect().height;
        lastHeightRef.current = natural;
        if (allowFollowUp && !closingRef.current && Math.abs(natural - to) > 2) {
          // The content changed size while animating (late field/label update, font load):
          // ease to the natural height instead of snapping when inline styles are released.
          animateSheetHeight(el, to, natural, false);
        }
      }, 280);
    };

    useLayoutEffect(() => {
      const el = sheetRef.current;
      if (!el) {
        return;
      }
      // Re-attach the height tracker here as well as in the ref callback: under React
      // StrictMode dev remounts the mount-effect cleanup disconnects the observer without
      // the ref callback firing again.
      if (!resizeObserverRef.current && typeof ResizeObserver !== 'undefined') {
        const observer = new ResizeObserver(() => {
          if (!heightAnimatingRef.current) {
            lastHeightRef.current = el.getBoundingClientRect().height;
          }
        });
        observer.observe(el);
        resizeObserverRef.current = observer;
      }
      if (lastContentKeyRef.current === contentKey) {
        return;
      }
      lastContentKeyRef.current = contentKey;
      // Don't run a height transition while the slide-up animation owns the sheet's
      // transform layer: Safari can paint the footer separately from the sheet.
      if (!openAnimationDoneRef.current) {
        lastHeightRef.current = el.getBoundingClientRect().height;
        return;
      }
      // Track the visual height: if a previous height transition is still running, start
      // the new one from wherever it currently is (instead of snapping back to its target).
      let from = lastHeightRef.current;
      if (heightAnimatingRef.current) {
        from = el.getBoundingClientRect().height;
        clearHeightAnimation(el);
      }
      const to = el.getBoundingClientRect().height;
      lastHeightRef.current = to;
      if (from === null || Math.abs(from - to) <= 2 || prefersReducedMotion() || isClosing) {
        return;
      }
      animateSheetHeight(el, from, to);
    });

    const finishClose = () => {
      if (notifiedCloseRef.current) {
        return;
      }
      notifiedCloseRef.current = true;
      if (closeTimerRef.current !== null) {
        window.clearTimeout(closeTimerRef.current);
        closeTimerRef.current = null;
      }
      notifyClose();
    };

    useMountEffect(() => () => {
      if (closeTimerRef.current !== null) {
        window.clearTimeout(closeTimerRef.current);
      }
      if (heightTimerRef.current !== null) {
        window.clearTimeout(heightTimerRef.current);
      }
      // Clear any inline height left from a close that started mid height-animation.
      if (sheetRef.current) {
        sheetRef.current.style.transition = '';
        sheetRef.current.style.transform = '';
        sheetRef.current.style.height = '';
        sheetRef.current.style.overflow = '';
        sheetRef.current.style.willChange = '';
        sheetRef.current.style.animation = '';
      }
      resizeObserverRef.current?.disconnect();
      resizeObserverRef.current = null;
      sheetRef.current = null;
      // If the sheet unmounts mid-close (e.g. the viewport crosses the desktop
      // breakpoint), the animation can never finish — settle the parent state here so
      // the desktop menu does not appear already open.
      if (closingRef.current && !notifiedCloseRef.current) {
        notifiedCloseRef.current = true;
        notifyClose();
      }
    });
    useMountEffect(() => {
      const openTimer = window.setTimeout(() => {
        openAnimationDoneRef.current = true;
      }, 280);
      return () => window.clearTimeout(openTimer);
    });

    useBodyScrollLock(open);

    const requestClose = (floatingPanelOpen = false) => {
      // Two close requests in one tick (e.g. Done + Escape/backdrop before re-render) must
      // only start one exit animation and one fallback timer.
      if (closingRef.current) {
        return;
      }
      const action = resolveSheetClose({
        isClosing,
        reducedMotion: prefersReducedMotion(),
        floatingPanelOpen,
      });
      if (action === 'ignore') {
        return;
      }
      if (action === 'close-now') {
        finishClose();
        return;
      }
      if (heightAnimatingRef.current && sheetRef.current) {
        // Freeze the sheet at its current visual height instead of releasing the inline
        // height (which would snap to the natural height just before it slides away).
        const el = sheetRef.current;
        const currentHeight = el.getBoundingClientRect().height;
        if (heightTimerRef.current !== null) {
          window.clearTimeout(heightTimerRef.current);
          heightTimerRef.current = null;
        }
        heightAnimatingRef.current = false;
        el.style.transition = 'none';
        el.style.height = `${currentHeight}px`;
        el.style.overflow = 'hidden';
      }
      if (sheetRef.current) {
        sheetRef.current.style.animation = '';
      }
      closingRef.current = true;
      setIsClosing(true);
      closeTimerRef.current = window.setTimeout(finishClose, EXIT_FALLBACK_MS);
    };

    const resetSwipeVisual = (animate: boolean) => {
      const sheet = sheetRef.current;
      if (!sheet) {
        return;
      }
      if (animate && !prefersReducedMotion()) {
        sheet.style.transition = 'none';
        sheet.getBoundingClientRect();
        sheet.style.transition = 'transform 240ms cubic-bezier(0.32, 0.72, 0, 1)';
      } else {
        sheet.style.transition = '';
      }
      sheet.style.transform = '';
      sheet.style.willChange = '';
      sheet.style.animation = '';
    };

    const dismissFromSwipe = () => {
      const sheet = sheetRef.current;
      if (!sheet || closingRef.current) {
        return;
      }
      closingRef.current = true;
      setIsSwipeClosing(true);
      sheet.style.animation = '';
      sheet.style.transition = 'none';
      sheet.getBoundingClientRect();
      sheet.style.transition = prefersReducedMotion()
        ? 'none'
        : 'transform 240ms cubic-bezier(0.32, 0.72, 0, 1)';
      sheet.style.transform = 'translate3d(0, 100%, 0)';
      sheet.style.willChange = 'transform';
      closeTimerRef.current = window.setTimeout(finishClose, 240);
    };

    const handleSheetTouchStart = (event: ReactTouchEvent<HTMLDivElement>) => {
      swipeAxisRef.current = 'none';
      swipeDraggingRef.current = false;
      swipeStartedOnHeaderRef.current = false;
      suppressSheetClickRef.current = false;
      if (closingRef.current || event.touches.length !== 1) {
        swipeRef.current = null;
        return;
      }
      const target = event.target;
      const element = target instanceof Element ? target : null;
      if (element?.closest('[data-no-swipe], [data-focus-scope="floating"]')) {
        swipeRef.current = null;
        return;
      }
      swipeStartedOnHeaderRef.current =
        Boolean(onSwipeUp) && element?.closest('[data-sheet-header]') != null;
      const scroll = sheetRef.current?.querySelector('[data-sheet-scroll]');
      if (
        scroll instanceof HTMLElement &&
        scroll.scrollTop > 0 &&
        !swipeStartedOnHeaderRef.current
      ) {
        swipeRef.current = null;
        return;
      }
      const touch = event.touches[0];
      swipeRef.current = {
        x: touch.clientX,
        y: touch.clientY,
        time: performance.now(),
      };
    };

    const handleSheetTouchMove = (event: ReactTouchEvent<HTMLDivElement>) => {
      const start = swipeRef.current;
      if (!start || closingRef.current || event.touches.length !== 1) {
        return;
      }
      const touch = event.touches[0];
      const deltaX = touch.clientX - start.x;
      const deltaY = touch.clientY - start.y;
      if (swipeAxisRef.current === 'none') {
        if (Math.abs(deltaX) < 6 && Math.abs(deltaY) < 6) {
          return;
        }
        if (deltaY > 0 && deltaY > Math.abs(deltaX) * 1.2) {
          const scroll = sheetRef.current?.querySelector('[data-sheet-scroll]');
          if (scroll instanceof HTMLElement && scroll.scrollTop > 0) {
            swipeRef.current = null;
            return;
          }
          swipeAxisRef.current = 'y';
          suppressSheetClickRef.current = true;
        } else if (deltaY < 0 && Math.abs(deltaY) > Math.abs(deltaX) * 1.2 && Boolean(onSwipeUp)) {
          swipeAxisRef.current = 'up';
          suppressSheetClickRef.current = true;
        } else {
          swipeRef.current = null;
          return;
        }
      }
      if (swipeAxisRef.current === 'up') {
        return;
      }
      const sheet = sheetRef.current;
      if (!sheet || swipeAxisRef.current !== 'y') {
        return;
      }
      if (heightAnimatingRef.current) {
        clearHeightAnimation(sheet);
      }
      swipeDraggingRef.current = true;
      sheet.style.animation = 'none';
      sheet.style.transition = 'none';
      sheet.style.willChange = 'transform';
      sheet.style.transform = `translate3d(0, ${Math.max(0, deltaY)}px, 0)`;
    };

    const handleSheetTouchEnd = (event: ReactTouchEvent<HTMLDivElement>) => {
      const start = swipeRef.current;
      swipeRef.current = null;
      const axis = swipeAxisRef.current;
      swipeAxisRef.current = 'none';
      const wasDragging = swipeDraggingRef.current;
      swipeDraggingRef.current = false;
      if (!start) {
        return;
      }
      const touch = event.changedTouches[0];
      if (!touch) {
        if (wasDragging) {
          resetSwipeVisual(true);
        }
        return;
      }
      const deltaX = touch.clientX - start.x;
      const deltaY = touch.clientY - start.y;
      const elapsed = Math.max(performance.now() - start.time, 1);
      if (axis === 'up') {
        const upward = -deltaY;
        if (upward >= 32 || (upward >= 16 && upward / elapsed > 0.35)) {
          notifySwipeUp();
        }
        return;
      }
      const vertical = axis === 'y' || (deltaY > 0 && deltaY > Math.abs(deltaX) * 1.2);
      const flick = deltaY >= 24 && deltaY / elapsed > 0.5;
      if (wasDragging && vertical && (deltaY >= 80 || flick)) {
        dismissFromSwipe();
        return;
      }
      if (wasDragging) {
        resetSwipeVisual(true);
      }
    };

    const handleSheetTouchCancel = () => {
      const wasDragging = swipeDraggingRef.current;
      swipeRef.current = null;
      swipeAxisRef.current = 'none';
      swipeDraggingRef.current = false;
      if (wasDragging) {
        resetSwipeVisual(true);
      }
    };

    useImperativeHandle(ref, () => ({ requestClose: () => requestClose() }));

    // Escape dismisses the nested filter dropdown first (it has its own dismiss hook);
    // only a second Escape, with no floating panel open, closes the sheet.
    useEscapeKey(open, () =>
      requestClose(!!document.querySelector('[data-focus-scope="floating"]')),
    );
    useBackButtonHandler(open, 70, () =>
      requestClose(!!document.querySelector('[data-focus-scope="floating"]')),
    );
    // React's touchmove listener is passive, so Safari can cancel the gesture for native
    // scroll bounce when a downward swipe starts inside the sheet's scroll area. A
    // non-passive listener claims the gesture once it is clearly a downward sheet drag.
    useLayoutEffect(() => {
      const el = sheetRef.current;
      if (!el) {
        return undefined;
      }
      const handleNativeTouchMove = (event: TouchEvent) => {
        const start = swipeRef.current;
        if (!start || closingRef.current || event.touches.length !== 1) {
          return;
        }
        if (swipeAxisRef.current === 'y' || swipeAxisRef.current === 'up') {
          event.preventDefault();
          return;
        }
        if (swipeAxisRef.current !== 'none') {
          return;
        }
        const touch = event.touches[0];
        const deltaX = touch.clientX - start.x;
        const deltaY = touch.clientY - start.y;
        if (Math.abs(deltaX) < 6 && Math.abs(deltaY) < 6) {
          return;
        }
        const scroll = el.querySelector('[data-sheet-scroll]');
        const scrollAtTop = !(scroll instanceof HTMLElement) || scroll.scrollTop <= 0;
        if (deltaY > 0 && deltaY > Math.abs(deltaX) * 1.2) {
          if (!scrollAtTop && !swipeStartedOnHeaderRef.current) {
            return;
          }
          swipeAxisRef.current = 'y';
          suppressSheetClickRef.current = true;
          event.preventDefault();
        } else if (
          deltaY < 0 &&
          Math.abs(deltaY) > Math.abs(deltaX) * 1.2 &&
          canSwipeUp() &&
          (scrollAtTop || swipeStartedOnHeaderRef.current)
        ) {
          swipeAxisRef.current = 'up';
          suppressSheetClickRef.current = true;
          event.preventDefault();
        }
      };
      el.addEventListener('touchmove', handleNativeTouchMove, { passive: false });
      return () => el.removeEventListener('touchmove', handleNativeTouchMove);
    }, [canSwipeUp]);

    const handleSheetClickCapture = (event: ReactMouseEvent<HTMLDivElement>) => {
      if (suppressSheetClickRef.current) {
        event.preventDefault();
        event.stopPropagation();
        suppressSheetClickRef.current = false;
      }
    };

    const { ref: setDialogRef, tabIndex: dialogTabIndex } = useDialogFocus();
    const setSheetRef = useCallback<RefCallback<HTMLDivElement>>(
      (node) => {
        sheetRef.current = node;
        setDialogRef(node);
        resizeObserverRef.current?.disconnect();
        resizeObserverRef.current = null;
        if (!node) {
          return;
        }
        lastHeightRef.current = node.getBoundingClientRect().height;
        if (typeof ResizeObserver !== 'undefined') {
          const observer = new ResizeObserver(() => {
            // Keep the tracked height current for CSS-driven size changes (e.g. the
            // Advanced disclosure) unless our own height transition is running.
            if (!heightAnimatingRef.current) {
              lastHeightRef.current = node.getBoundingClientRect().height;
            }
          });
          observer.observe(node);
          resizeObserverRef.current = observer;
        }
      },
      [setDialogRef],
    );

    let sheetStateClass = 'animate-sheet-up';
    if (isClosing) {
      sheetStateClass = 'animate-sheet-down pointer-events-none';
    } else if (isSwipeClosing) {
      sheetStateClass = 'pointer-events-none';
    }

    if (!open) {
      return null;
    }

    return createPortal(
      <div className="fixed inset-0 z-[70]" style={{ contain: 'layout' }}>
        <button
          type="button"
          aria-label="Close search options"
          tabIndex={-1}
          onClick={() => requestClose()}
          className={`fixed inset-0 cursor-default bg-black/50 ${
            isClosing || isSwipeClosing ? 'sheet-backdrop-exit' : 'sheet-backdrop-enter'
          }`}
        />
        <div
          ref={setSheetRef}
          id={id}
          tabIndex={dialogTabIndex}
          role="dialog"
          aria-modal="true"
          aria-labelledby={titleId}
          inert={isClosing || isSwipeClosing || undefined}
          onTouchStart={handleSheetTouchStart}
          onTouchMove={handleSheetTouchMove}
          onTouchEnd={handleSheetTouchEnd}
          onTouchCancel={handleSheetTouchCancel}
          onClickCapture={handleSheetClickCapture}
          onAnimationEnd={(event) => {
            if (event.target !== event.currentTarget) {
              return;
            }
            if (event.animationName === 'sheet-up') {
              openAnimationDoneRef.current = true;
            }
            if (event.animationName === 'sheet-down') {
              finishClose();
            }
          }}
          className={`sheet-max-height fixed inset-x-0 bottom-0 isolate flex flex-col overflow-hidden rounded-t-2xl border-t border-(--border-muted) bg-(--panel-bg) shadow-2xl ${sheetStateClass}`}
        >
          <div className="shrink-0 px-5 pt-2 pb-3" data-sheet-header>
            <div aria-hidden="true" className="mx-auto mb-2 h-1 w-10 rounded-full bg-(--text)/25" />
            <div className="flex items-center gap-3">
              <h2
                id={titleId}
                className="flex-1 text-base font-semibold"
                style={{ color: 'var(--text)' }}
              >
                Search options
              </h2>
              <button
                type="button"
                onClick={() => requestClose()}
                aria-label="Close search options"
                className="press-hover-action -my-2 -mr-2 inline-flex h-11 w-11 shrink-0 items-center justify-center rounded-full transition-none"
              >
                <svg
                  className="h-5 w-5"
                  xmlns="http://www.w3.org/2000/svg"
                  fill="none"
                  viewBox="0 0 24 24"
                  strokeWidth={1.5}
                  stroke="currentColor"
                >
                  <path strokeLinecap="round" strokeLinejoin="round" d="M6 18L18 6M6 6l12 12" />
                </svg>
              </button>
            </div>
          </div>

          <div
            data-sheet-scroll
            className="min-h-0 flex-1 overflow-y-auto overscroll-contain px-5 pt-1 pb-8"
          >
            {children}
          </div>
        </div>
        <div aria-hidden="true" className="search-sheet-bar-tint" />
      </div>,
      document.body,
    );
  },
);
