import type { ReactNode } from 'react';
import { useCallback, useId, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';

import { useBackButtonHandler } from '../hooks/useBackButton';
import { useDismiss } from '../hooks/useDismiss';

const FIXED_DROPDOWN_Z_INDEX = 1050;
const DROPDOWN_GAP_PX = 8;
const PANEL_BORDER_PX = 2;
const FOCUSABLE_SELECTOR =
  'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

const getFocusableElements = (container: HTMLElement | null): HTMLElement[] => {
  if (!container) return [];
  return Array.from(container.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR)).filter(
    (element) => element.getClientRects().length > 0,
  );
};

function getPositioningAncestor(element: HTMLElement | null): HTMLElement | null {
  let current = element?.parentElement;

  while (current) {
    const style = getComputedStyle(current);
    const overflowY = style.overflowY;
    if (overflowY === 'auto' || overflowY === 'scroll' || overflowY === 'hidden') {
      return current;
    }
    current = current.parentElement;
  }

  return null;
}

interface DropdownProps {
  label?: string;
  summary?: ReactNode;
  children: (helpers: { close: () => void }) => ReactNode;
  align?: 'left' | 'right' | 'auto';
  widthClassName?: string;
  buttonClassName?: string;
  panelClassName?: string;
  /** Override the outer panel corner radius (CSS length). */
  panelRadius?: string;
  /** Override the trigger corner radius (CSS length). */
  triggerRadius?: string;
  disabled?: boolean;
  renderTrigger?: (props: { isOpen: boolean; toggle: () => void }) => ReactNode;
  /** Render the panel in normal flow beneath the trigger instead of overlaying content. */
  inline?: boolean;
  /** Disable max-height and overflow scrolling (for panels with nested dropdowns) */
  noScrollLimit?: boolean;
  maxMenuHeight?: number;
  triggerChrome?: 'default' | 'minimal';
  positionStrategy?: 'absolute' | 'fixed';
  /** Render the panel as its own rounded card with a small gap instead of a joined menu. */
  detachedPanel?: boolean;
  onOpenChange?: (isOpen: boolean) => void;
  /** Identity that changes when the option list is replaced (e.g. loading -> loaded). */
  contentKey?: unknown;
}

export const Dropdown = ({
  label,
  summary,
  children,
  align = 'left',
  widthClassName = 'w-full',
  buttonClassName = '',
  panelClassName = '',
  panelRadius,
  triggerRadius,
  disabled = false,
  renderTrigger,
  inline = false,
  noScrollLimit = false,
  maxMenuHeight = 256,
  triggerChrome = 'default',
  positionStrategy = 'absolute',
  detachedPanel = false,
  onOpenChange,
  contentKey,
}: DropdownProps) => {
  const [isOpen, setIsOpen] = useState(false);
  const dropdownId = useId();
  const containerRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLDivElement>(null);
  const panelRef = useRef<HTMLDivElement>(null);
  const scrollBodyRef = useRef<HTMLDivElement>(null);
  // Keyboard sessions for portalled panels: focus moves into the option list, Tab stops
  // at its ends, and focus returns to the trigger when the panel closes.
  const [keyboardOpen, setKeyboardOpen] = useState(false);
  const [keyboardTrigger, setKeyboardTrigger] = useState<HTMLElement | null>(null);
  const [panelDirection, setPanelDirection] = useState<'down' | 'up'>('down');
  const [resolvedAlign, setResolvedAlign] = useState<'left' | 'right'>(
    align === 'right' ? 'right' : 'left',
  );

  let triggerBorderRadius = triggerRadius ?? (inline ? (panelRadius ?? '0.75rem') : '0.75rem');
  if (triggerChrome === 'minimal') {
    triggerBorderRadius = '0';
  } else if (isOpen && !detachedPanel && !inline) {
    triggerBorderRadius = panelDirection === 'down' ? '0.75rem 0.75rem 0 0' : '0 0 0.75rem 0.75rem';
  }

  let panelBorderRadius = panelRadius ?? '0.75rem';
  if (detachedPanel || inline) {
    panelBorderRadius = panelRadius ?? '0.75rem';
  } else if (!renderTrigger) {
    panelBorderRadius = panelDirection === 'down' ? '0 0 0.75rem 0.75rem' : '0.75rem 0.75rem 0 0';
  }

  let panelOffsetClassName = 'top-full -mt-px';
  if (detachedPanel) {
    panelOffsetClassName = panelDirection === 'down' ? 'top-full mt-1' : 'bottom-full mb-1';
  } else if (panelDirection === 'down') {
    panelOffsetClassName = renderTrigger ? 'top-full mt-2' : 'top-full -mt-px';
  } else {
    panelOffsetClassName = renderTrigger ? 'bottom-full mb-2' : 'bottom-full -mb-px';
  }

  const toggleOpen = () => {
    if (disabled) return;
    setIsOpen((prev) => {
      const next = !prev;
      onOpenChange?.(next);
      return next;
    });
  };

  const getTriggerElement = useCallback(
    () =>
      triggerRef.current?.querySelector<HTMLElement>('button, [role="button"], a[href]') ?? null,
    [],
  );

  const close = useCallback(() => {
    if (keyboardOpen) {
      setKeyboardOpen(false);
      setKeyboardTrigger(null);
      // Keyboard sessions hand focus back to the trigger so the next Tab resumes there.
      keyboardTrigger?.focus();
    }
    setIsOpen(false);
    onOpenChange?.(false);
  }, [keyboardOpen, keyboardTrigger, onOpenChange]);

  useDismiss(isOpen, [containerRef, panelRef], close);
  // Back closes an open dropdown/floating panel before any overlay underneath it.
  useBackButtonHandler(isOpen, 1200, close);

  useLayoutEffect(() => {
    if (!isOpen || !keyboardOpen) {
      return;
    }
    const panel = panelRef.current;
    if (!panel || panel.contains(document.activeElement)) {
      return;
    }
    const activeElement = document.activeElement;
    const focusBelongsToDropdown =
      activeElement === null ||
      activeElement === document.body ||
      containerRef.current?.contains(activeElement);
    if (!focusBelongsToDropdown) {
      return;
    }
    // `contentKey` is the option-list identity: when the list is replaced (loading ->
    // loaded) its focused row unmounts, activeElement falls to body and this step
    // restores focus to the first option. Focus that moved to another control after
    // Tab is left alone.
    getFocusableElements(panel)[0]?.focus();
    // oxlint-disable-next-line react/exhaustive-effect-dependencies -- contentKey re-runs focus on list replacement
  }, [contentKey, isOpen, keyboardOpen]);

  // Portalled option lists live at the end of <body>, so Tab has to be bridged at the
  // list ends: Shift+Tab on the first option and Tab on the last close the list instead
  // of stranding focus. Options still tab in DOM order (no modal focus trap).
  useLayoutEffect(() => {
    if (!isOpen || positionStrategy !== 'fixed') {
      return undefined;
    }
    const handleTabKey = (event: KeyboardEvent) => {
      if (event.key !== 'Tab' || !panelRef.current) {
        return;
      }
      const focusable = getFocusableElements(panelRef.current);
      if (focusable.length === 0) {
        return;
      }
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      const active = document.activeElement;
      if (event.shiftKey && active === first) {
        event.preventDefault();
        const trigger = getTriggerElement();
        setKeyboardOpen(false);
        setKeyboardTrigger(null);
        setIsOpen(false);
        onOpenChange?.(false);
        trigger?.focus();
        return;
      }
      if (!event.shiftKey && active === last) {
        event.preventDefault();
        const trigger = getTriggerElement();
        const outside = getFocusableElements(document.body).filter(
          (element) => !panelRef.current?.contains(element),
        );
        const triggerIndex = trigger ? outside.indexOf(trigger) : -1;
        const next = triggerIndex >= 0 ? outside[triggerIndex + 1] : undefined;
        setKeyboardOpen(false);
        setKeyboardTrigger(null);
        setIsOpen(false);
        onOpenChange?.(false);
        (next ?? trigger)?.focus();
      }
    };
    document.addEventListener('keydown', handleTabKey);
    return () => document.removeEventListener('keydown', handleTabKey);
  }, [getTriggerElement, isOpen, onOpenChange, positionStrategy]);

  const updatePanelLayout = useCallback(() => {
    if (inline || !triggerRef.current || !panelRef.current) return;

    const rect = triggerRef.current.getBoundingClientRect();
    const panelElement = panelRef.current;
    const boundaryRect =
      positionStrategy === 'absolute'
        ? getPositioningAncestor(containerRef.current)?.getBoundingClientRect()
        : undefined;

    if (positionStrategy === 'fixed' && !panelClassName) {
      panelElement.style.width = `${rect.width}px`;
    } else {
      panelElement.style.removeProperty('width');
    }

    const bodyElement = scrollBodyRef.current;
    const clampBody = positionStrategy === 'fixed' && !noScrollLimit && bodyElement !== null;
    // Measure the unclamped content height so a previous body clamp can never feed
    // back into the open-direction decision (that would oscillate between sides).
    const naturalPanelHeight = clampBody
      ? Math.min(maxMenuHeight, bodyElement.scrollHeight) + PANEL_BORDER_PX
      : panelElement.offsetHeight || panelElement.scrollHeight;
    const panelWidth = panelElement.offsetWidth || panelElement.scrollWidth;
    const boundaryTop = boundaryRect?.top ?? 0;
    const boundaryRight = boundaryRect?.right ?? window.innerWidth;
    const visualViewportHeight = window.visualViewport?.height ?? window.innerHeight;
    const boundaryBottom = boundaryRect?.bottom ?? visualViewportHeight;
    const boundaryLeft = boundaryRect?.left ?? 0;

    // Direction: flip up if it does not fit below and above has room. When neither side
    // fits the full list, only clamped (fixed) panels fall back to the roomier side —
    // absolute panels must keep the plain rule so they never open above their
    // scroll container's origin.
    const spaceBelow = boundaryBottom - rect.bottom - DROPDOWN_GAP_PX;
    const spaceAbove = rect.top - boundaryTop - DROPDOWN_GAP_PX;
    const fitsAbove = spaceAbove >= naturalPanelHeight;
    const roomierAbove = clampBody && spaceAbove > spaceBelow;
    const shouldOpenUp = spaceBelow < naturalPanelHeight && (fitsAbove || roomierAbove);
    const nextDirection = shouldOpenUp ? 'up' : 'down';
    setPanelDirection((current) => (current === nextDirection ? current : nextDirection));

    // Fixed panels can open where a short viewport has less room than the 256px body cap;
    // clamp the scrolling body to the chosen side's space (minus the panel border).
    if (clampBody) {
      const chosenSpace = shouldOpenUp ? spaceAbove : spaceBelow;
      const availableHeight = Math.max(0, Math.min(maxMenuHeight, chosenSpace - PANEL_BORDER_PX));
      bodyElement.style.maxHeight = `${availableHeight}px`;
    }
    const renderedPanelHeight = panelElement.offsetHeight || naturalPanelHeight;

    let nextAlign: 'left' | 'right';
    if (align === 'auto') {
      const overflowsRight = rect.left + panelWidth > boundaryRight - DROPDOWN_GAP_PX;
      const overflowsLeft = rect.right - panelWidth < boundaryLeft + DROPDOWN_GAP_PX;
      nextAlign = overflowsRight && !overflowsLeft ? 'right' : 'left';
    } else {
      nextAlign = align === 'right' ? 'right' : 'left';
    }
    setResolvedAlign((current) => (current === nextAlign ? current : nextAlign));

    if (positionStrategy !== 'fixed') {
      panelElement.style.removeProperty('top');
      panelElement.style.removeProperty('left');
      return;
    }

    // Absolute panels use mt-1/mb-1 for detached panels and mt-2/mb-2 for attached
    // renderTrigger panels. Fixed panels must use the same offset, or they appear
    // to "drop" farther than the absolute Sort menu beside them.
    let panelGap = 0;
    if (detachedPanel) {
      panelGap = 4;
    } else if (renderTrigger) {
      panelGap = DROPDOWN_GAP_PX;
    }
    const usesGap = renderTrigger || detachedPanel;
    let top: number;
    if (shouldOpenUp) {
      top = usesGap
        ? rect.top - renderedPanelHeight - panelGap
        : rect.top - renderedPanelHeight + 1;
    } else {
      top = usesGap ? rect.bottom + panelGap : rect.bottom - 1;
    }

    // Fixed panels must stay within the visible viewport so iOS Safari's bottom
    // toolbar cannot cover the panel's lower edge.
    const maxTop = visualViewportHeight - renderedPanelHeight - 12;
    if (top > maxTop) {
      top = Math.max(12, maxTop);
    }

    let left: number;
    if (nextAlign === 'right') {
      left = rect.right - Math.max(panelWidth, rect.width);
    } else {
      left = rect.left;
    }

    // Keep fixed panels inside the horizontal viewport as well; a right-aligned
    // panel under a left-side trigger could otherwise start off-screen.
    left = Math.min(Math.max(left, 12), Math.max(12, boundaryRight - panelWidth - 12));

    panelElement.style.top = `${top}px`;
    panelElement.style.left = `${left}px`;
  }, [
    align,
    detachedPanel,
    inline,
    maxMenuHeight,
    noScrollLimit,
    panelClassName,
    positionStrategy,
    renderTrigger,
  ]);

  useLayoutEffect(() => {
    if (!isOpen || inline) {
      return undefined;
    }

    updatePanelLayout();
    window.addEventListener('resize', updatePanelLayout);
    window.addEventListener('scroll', updatePanelLayout, true);

    const resizeObserver =
      typeof ResizeObserver === 'undefined'
        ? null
        : new ResizeObserver(() => {
            updatePanelLayout();
          });
    if (resizeObserver) {
      if (triggerRef.current) {
        resizeObserver.observe(triggerRef.current);
      }
      if (panelRef.current) {
        resizeObserver.observe(panelRef.current);
      }
    }

    return () => {
      resizeObserver?.disconnect();
      window.removeEventListener('resize', updatePanelLayout);
      window.removeEventListener('scroll', updatePanelLayout, true);
    };
  }, [inline, isOpen, updatePanelLayout]);

  // Render-prop helper: keeps the ref-reading close handler out of the render path.
  const childClose = useCallback(() => {
    close();
  }, [close]);

  const panelChromeClassName = `border ${detachedPanel || panelDirection === 'down' ? 'shadow-lg' : ''}`;
  const panelContent = (
    <div
      ref={scrollBodyRef}
      className={noScrollLimit ? '' : 'overflow-auto'}
      style={noScrollLimit ? undefined : { maxHeight: maxMenuHeight }}
    >
      {children({ close: childClose })}
    </div>
  );

  const absolutePanel =
    isOpen && !inline && positionStrategy === 'absolute' ? (
      <div
        ref={panelRef}
        data-dropdown-id={dropdownId}
        data-focus-scope="floating"
        className={`dropdown-panel-enter absolute ${resolvedAlign === 'right' ? 'right-0' : 'left-0'} ${panelOffsetClassName} z-50 ${panelChromeClassName} ${panelClassName || widthClassName}`}
        style={{
          background: 'var(--panel-bg)',
          borderColor: 'var(--border-muted)',
          borderRadius: panelBorderRadius,
        }}
      >
        {panelContent}
      </div>
    ) : null;

  const fixedPanel =
    isOpen && !inline && positionStrategy === 'fixed' && typeof document !== 'undefined'
      ? createPortal(
          <div
            ref={panelRef}
            data-dropdown-id={dropdownId}
            data-focus-scope="floating"
            className={`dropdown-panel-enter ${panelChromeClassName} ${panelClassName ?? ''}`}
            style={{
              position: 'fixed',
              top: 0,
              left: 0,
              zIndex: FIXED_DROPDOWN_Z_INDEX,
              background: 'var(--panel-bg)',
              borderColor: 'var(--border-muted)',
              borderRadius: panelBorderRadius,
            }}
          >
            {panelContent}
          </div>,
          document.body,
        )
      : null;

  const inlinePanel =
    isOpen && inline ? (
      <div
        ref={panelRef}
        className={`dropdown-panel-enter mt-1 overflow-hidden border shadow-lg ${panelClassName || 'w-full'}`}
        style={{
          background: 'var(--panel-bg)',
          borderColor: 'var(--border-muted)',
          borderRadius: panelBorderRadius,
        }}
      >
        {panelContent}
      </div>
    ) : null;

  return (
    <div className={widthClassName} ref={containerRef} data-dropdown-root={dropdownId}>
      {label && (
        <label
          htmlFor={dropdownId}
          className="mb-1.5 block cursor-pointer text-xs font-semibold tracking-wider text-(--text) uppercase opacity-70"
        >
          {label}
        </label>
      )}
      <div
        ref={triggerRef}
        className="relative"
        onClickCapture={(event) => {
          // Clicks inside the panel (absolute panels render inside this wrapper) must not
          // start or clear the trigger's keyboard session.
          const eventTarget = event.target;
          if (eventTarget instanceof Node && panelRef.current?.contains(eventTarget)) {
            return;
          }
          // Keyboard activation (Enter/Space on a button produces a click with detail 0)
          // is detected here so both the default trigger and renderTrigger controls start
          // the keyboard focus session for portalled panels.
          const keyboard = event.detail === 0 && positionStrategy === 'fixed';
          setKeyboardOpen(keyboard);
          setKeyboardTrigger(keyboard ? getTriggerElement() : null);
        }}
      >
        {renderTrigger ? (
          renderTrigger({ isOpen, toggle: toggleOpen })
        ) : (
          <button
            id={dropdownId}
            type="button"
            onClick={toggleOpen}
            disabled={disabled}
            className={`flex min-h-11 w-full items-center justify-between gap-2 border px-3 py-2 text-left text-sm focus:outline-hidden focus-visible:ring-0 focus-visible:ring-offset-0 focus-visible:outline-hidden md:min-h-0 ${triggerChrome !== 'minimal' ? 'dropdown-trigger' : ''} ${buttonClassName}`}
            style={{
              color: 'var(--text)',
              borderColor: triggerChrome === 'minimal' ? 'transparent' : 'var(--border-muted)',
              borderWidth: triggerChrome === 'minimal' ? 0 : undefined,
              borderRadius: triggerBorderRadius,
            }}
          >
            <span className="min-w-0 flex-1 truncate">
              {summary ?? <span className="opacity-60">Select an option</span>}
            </span>
            <svg
              className={`h-4 w-4 shrink-0 transition-transform ${isOpen ? 'rotate-180' : ''}`}
              fill="none"
              stroke="currentColor"
              viewBox="0 0 24 24"
              strokeWidth="1.5"
            >
              <path strokeLinecap="round" strokeLinejoin="round" d="m19.5 8.25-7.5 7.5-7.5-7.5" />
            </svg>
          </button>
        )}
        {absolutePanel}
        {fixedPanel}
      </div>
      {inlinePanel}
    </div>
  );
};
