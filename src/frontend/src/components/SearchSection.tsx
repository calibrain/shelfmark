import { useRef } from 'react';
import type { ReactNode, TouchEvent as ReactTouchEvent } from 'react';

import { useMediaQuery } from '../hooks/useMediaQuery';
import { useMountEffect } from '../hooks/useMountEffect';
import type {
  ContentType,
  MetadataProviderSummary,
  MetadataSearchField,
  QueryTargetOption,
  SearchMode,
} from '../types';
import { prefersReducedMotion } from '../utils/prefersReducedMotion';
import { SearchBar, type SearchBarHandle } from './SearchBar';

interface SearchSectionProps {
  onSearch: () => void;
  isLoading: boolean;
  isInitialState: boolean;
  searchPageTitle: string;
  logoUrl: string;
  queryValue: string | number | boolean;
  queryValueLabel?: string;
  typedQuery?: string;
  onQueryValueChange: (value: string | number | boolean, label?: string) => void;
  queryTargets: QueryTargetOption[];
  activeQueryTarget: string;
  onQueryTargetChange: (key: string) => void;
  onSearchModeChange?: (mode: SearchMode) => void;
  metadataProviders?: MetadataProviderSummary[];
  activeMetadataProvider?: string | null;
  onMetadataProviderChange?: (provider: string) => void;
  filtersContent?: ReactNode;
  contentType?: ContentType;
  onContentTypeChange?: (type: ContentType) => void;
  allowedContentTypes?: ContentType[];
  combinedMode?: boolean;
  combinedModeLocked?: boolean;
  onCombinedModeChange?: (enabled: boolean) => void;
  activeQueryField?: MetadataSearchField | null;
  isAdmin?: boolean;
}
export const SearchSection = ({
  onSearch,
  isLoading,
  isInitialState,
  searchPageTitle,
  logoUrl,
  queryValue,
  queryValueLabel,
  typedQuery = '',
  onQueryValueChange,
  queryTargets,
  activeQueryTarget,
  onQueryTargetChange,
  onSearchModeChange,
  metadataProviders,
  activeMetadataProvider,
  onMetadataProviderChange,
  filtersContent,
  contentType = 'ebook',
  onContentTypeChange,
  allowedContentTypes,
  combinedMode,
  combinedModeLocked,
  onCombinedModeChange,
  activeQueryField,
  isAdmin = false,
}: SearchSectionProps) => {
  const searchBarRef = useRef<SearchBarHandle>(null);
  const sectionRef = useRef<HTMLElement>(null);
  const isMobileViewport = useMediaQuery('(max-width: 639px)');
  const swipeRef = useRef<{ x: number; y: number; time: number } | null>(null);
  const swipeAxisRef = useRef<'none' | 'x' | 'y'>('none');

  const resetSwipeVisual = (animate: boolean) => {
    const section = sectionRef.current;
    if (!section) {
      return;
    }
    section.style.transition =
      animate && !prefersReducedMotion() ? 'transform 180ms cubic-bezier(0.22, 1, 0.36, 1)' : '';
    section.style.transform = '';
    section.style.willChange = '';
  };

  useMountEffect(() => {
    const section = sectionRef.current;
    const handleNativeTouchMove = (event: TouchEvent) => {
      const start = swipeRef.current;
      if (!start || event.touches.length !== 1) {
        return;
      }
      const touch = event.touches[0];
      const deltaX = touch.clientX - start.x;
      const deltaY = touch.clientY - start.y;
      if (swipeAxisRef.current === 'none') {
        if (Math.abs(deltaX) < 3 && Math.abs(deltaY) < 3) {
          return;
        }
        if (deltaY < 0 && Math.abs(deltaY) > Math.abs(deltaX) * 1.2) {
          swipeAxisRef.current = 'y';
        } else {
          swipeRef.current = null;
          return;
        }
      }
      if (swipeAxisRef.current === 'y') {
        event.preventDefault();
        if (section) {
          const offset = Math.min(12, Math.max(0, Math.abs(deltaY) * 0.16));
          section.style.transition = 'none';
          section.style.willChange = 'transform';
          section.style.transform = `translate3d(0, -${offset}px, 0)`;
        }
      }
    };
    section?.addEventListener('touchmove', handleNativeTouchMove, { passive: false });
    return () => section?.removeEventListener('touchmove', handleNativeTouchMove);
  });

  const handleSwipeStart = (event: ReactTouchEvent<HTMLElement>) => {
    swipeAxisRef.current = 'none';
    resetSwipeVisual(false);
    if (!isInitialState || !isMobileViewport || event.touches.length !== 1) {
      swipeRef.current = null;
      return;
    }
    if (document.querySelector('[role="dialog"][aria-modal="true"]')) {
      swipeRef.current = null;
      return;
    }
    const target = event.target;
    const element = target instanceof Element ? target : null;
    if (element?.closest('button, a, input, select, textarea, [role="button"], [data-no-swipe]')) {
      swipeRef.current = null;
      return;
    }
    const touch = event.touches[0];
    swipeRef.current = { x: touch.clientX, y: touch.clientY, time: performance.now() };
  };

  const handleSwipeEnd = (event: ReactTouchEvent<HTMLElement>) => {
    const start = swipeRef.current;
    swipeRef.current = null;
    const axis = swipeAxisRef.current;
    swipeAxisRef.current = 'none';
    if (!start || axis !== 'y') {
      resetSwipeVisual(true);
      return;
    }
    resetSwipeVisual(true);
    const touch = event.changedTouches[0];
    if (!touch) {
      return;
    }
    const distance = start.y - touch.clientY;
    const elapsed = Math.max(performance.now() - start.time, 1);
    const flick = distance >= 18 && distance / elapsed > 0.4;
    if (elapsed <= 800 && (distance >= 36 || flick)) {
      searchBarRef.current?.openOptions();
    }
  };

  const handleSwipeCancel = () => {
    swipeRef.current = null;
    swipeAxisRef.current = 'none';
    resetSwipeVisual(true);
  };

  return (
    <section
      ref={sectionRef}
      id="search-section"
      className={isInitialState ? 'search-initial-state mb-6' : 'mb-3 sm:mb-4'}
      style={{ touchAction: isInitialState ? 'pan-y pinch-zoom' : undefined }}
      onTouchStart={handleSwipeStart}
      onTouchEnd={handleSwipeEnd}
      onTouchCancel={handleSwipeCancel}
    >
      <div
        className={`flex items-center justify-center gap-3 transition-all duration-300 ${
          isInitialState ? 'mb-6 opacity-100 sm:mb-8' : 'mb-0 h-0 overflow-hidden opacity-0'
        }`}
      >
        <img src={logoUrl} alt="Logo" width={32} height={32} className="h-8 w-8" />
        <h1 className="text-2xl font-semibold">{searchPageTitle}</h1>
      </div>
      <div
        className={`search-wrapper flex flex-col gap-3 transition-all duration-500 ${
          isInitialState ? '' : 'hidden'
        }`}
      >
        <SearchBar
          ref={searchBarRef}
          value={queryValue}
          valueLabel={queryValueLabel}
          typedQuery={typedQuery}
          onChange={onQueryValueChange}
          onSubmit={onSearch}
          isLoading={isLoading}
          isAdmin={isAdmin}
          onSearchModeChange={onSearchModeChange}
          metadataProviders={metadataProviders}
          activeMetadataProvider={activeMetadataProvider}
          onMetadataProviderChange={onMetadataProviderChange}
          filtersContent={isInitialState ? filtersContent : null}
          contentType={contentType}
          onContentTypeChange={onContentTypeChange}
          allowedContentTypes={allowedContentTypes}
          combinedMode={combinedMode}
          combinedModeLocked={combinedModeLocked}
          onCombinedModeChange={onCombinedModeChange}
          queryTargets={queryTargets}
          activeQueryTarget={activeQueryTarget}
          onQueryTargetChange={onQueryTargetChange}
          activeQueryField={activeQueryField}
          optionsLayout="inline"
        />
        {activeQueryTarget === 'manual' && (
          <p className="px-2 text-xs opacity-50">
            Manual search queries release sources directly. Some sources may return limited
            metadata, which can affect file naming templates.
          </p>
        )}
      </div>
    </section>
  );
};
