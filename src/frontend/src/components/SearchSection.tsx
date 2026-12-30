import { useRef } from 'react';
import type { ReactNode } from 'react';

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
  genreOptions?: DynamicFieldOption[];
  onGenreSelect?: (value: string, label: string) => void;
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
  genreOptions,
  onGenreSelect,
}: SearchSectionProps) => {
  const searchBarRef = useRef<SearchBarHandle>(null);
  const sectionRef = useRef<HTMLElement>(null);
  const isMobileViewport = useMediaQuery('(max-width: 639px)');
  const canStartSwipe = useLatestCallback(() => isInitialState && isMobileViewport);
  const swipeRef = useRef<{ x: number; y: number; time: number } | null>(null);
  const swipeAxisRef = useRef<'none' | 'x' | 'y'>('none');
  const suppressSwipeClickRef = useRef(false);

  const resetSwipeVisual = (animate: boolean) => {
    const section = sectionRef.current;
    if (!section) {
      return;
    }
    if (animate && !prefersReducedMotion()) {
      section.style.transition = 'none';
      section.getBoundingClientRect();
      section.style.transition = 'transform 220ms cubic-bezier(0.32, 0.72, 0, 1)';
    } else {
      section.style.transition = '';
    }
    section.style.transform = '';
    section.style.willChange = '';
  };

  const handleSwipeStart = (event: TouchEvent) => {
    const wasLifting = swipeAxisRef.current === 'y';
    swipeAxisRef.current = 'none';
    suppressSwipeClickRef.current = false;
    if (wasLifting) {
      resetSwipeVisual(true);
    }
    if (!canStartSwipe() || event.touches.length !== 1) {
      swipeRef.current = null;
      return;
    }
    if (document.querySelector('[role="dialog"][aria-modal="true"]')) {
      swipeRef.current = null;
      return;
    }
    const target = event.target;
    const element = target instanceof Element ? target : null;
    // Allow the lift to begin on the search input and on the footer link too,
    // but never on buttons/links/selects elsewhere.
    const inFooter = Boolean(element?.closest('footer'));
    if (
      !inFooter &&
      element?.closest('button, a, select, textarea, [role="button"], [data-no-swipe]')
    ) {
      swipeRef.current = null;
      return;
    }
    const touch = event.touches[0];
    swipeRef.current = { x: touch.clientX, y: touch.clientY, time: performance.now() };
  };

  const handleSwipeEnd = (event: TouchEvent) => {
    const start = swipeRef.current;
    swipeRef.current = null;
    const axis = swipeAxisRef.current;
    swipeAxisRef.current = 'none';
    if (!start || axis !== 'y') {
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
    if (suppressSwipeClickRef.current) {
      suppressSwipeClickRef.current = false;
      resetSwipeVisual(true);
    }
  };

  useMountEffect(() => {
    const section = sectionRef.current;
    const main = section?.closest('main') ?? null;
    const footer = document.querySelector('footer');
    const targets = [main, footer].filter((el): el is HTMLElement => el instanceof HTMLElement);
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
          suppressSwipeClickRef.current = true;
        } else {
          swipeRef.current = null;
          return;
        }
      }
      if (swipeAxisRef.current === 'y') {
        event.preventDefault();
        if (section) {
          // Capped lift + spring-back is the affordance for the Search options pop.
          const offset = Math.min(12, Math.max(0, -deltaY * 0.16));
          section.style.transition = 'none';
          section.style.willChange = 'transform';
          section.style.transform = `translate3d(0, -${offset}px, 0)`;
        }
      }
    };
    const handleSuppressClick = (event: MouseEvent) => {
      if (suppressSwipeClickRef.current) {
        event.preventDefault();
        event.stopPropagation();
        suppressSwipeClickRef.current = false;
      }
    };
    for (const target of targets) {
      target.addEventListener('touchstart', handleSwipeStart, { passive: true });
      target.addEventListener('touchmove', handleNativeTouchMove, { passive: false });
      target.addEventListener('touchend', handleSwipeEnd, { passive: true });
      target.addEventListener('touchcancel', handleSwipeCancel, { passive: true });
      target.addEventListener('click', handleSuppressClick, true);
    }
    return () => {
      for (const target of targets) {
        target.removeEventListener('touchstart', handleSwipeStart);
        target.removeEventListener('touchmove', handleNativeTouchMove);
        target.removeEventListener('touchend', handleSwipeEnd);
        target.removeEventListener('touchcancel', handleSwipeCancel);
        target.removeEventListener('click', handleSuppressClick, true);
      }
    };
  });

  return (
    <section
      ref={sectionRef}
      id="search-section"
      className={isInitialState ? 'search-initial-state mb-6' : 'mb-0'}
      style={{ touchAction: isInitialState ? 'pan-y pinch-zoom' : undefined }}
    >
      <div
        className={`flex items-center justify-center gap-3 transition-all duration-300 ${
          isInitialState ? 'mb-6 opacity-100 sm:mb-8' : 'mb-0 h-0 overflow-hidden opacity-0'
        }`}
      >
        <img
          src={logoUrl}
          alt="Logo"
          width={56}
          height={56}
          className="h-10 w-10 sm:h-14 sm:w-14"
        />
        <h1 className="text-2xl font-semibold tracking-tight sm:text-4xl">{searchPageTitle}</h1>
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
          optionsLayout="popover"
        />
        {activeQueryTarget === 'manual' && (
          <p className="px-2 text-xs opacity-50">
            Manual search queries release sources directly. Some sources may return limited
            metadata, which can affect file naming templates.
          </p>
        )}
        {genreOptions && genreOptions.length > 0 && onGenreSelect && (
          <div className="genre-browse-cloud animate-pop-up w-full">
            <div
              role="group"
              aria-label="Browse by genre"
              className="scrollbar-hide -mx-4 -my-1 flex w-[calc(100%+2rem)] scroll-px-4 flex-nowrap gap-2 overflow-x-auto px-4 py-1 sm:hidden"
            >
              {genreOptions.map((option) => (
                <button
                  key={option.value}
                  type="button"
                  onClick={() => onGenreSelect(option.value, option.label)}
                  className="press-hover-action inline-flex h-9 shrink-0 items-center rounded-full border border-(--border-muted) bg-(--bg-soft) px-2.5 text-xs font-medium text-(--text) transition-none focus:outline-hidden focus-visible:ring-2 focus-visible:ring-emerald-500/50"
                >
                  {option.label}
                </button>
              ))}
            </div>
            <div
              role="group"
              aria-label="Browse by genre"
              className="mx-auto hidden w-full max-w-3xl flex-wrap justify-center gap-1.5 sm:flex"
            >
              {genreOptions.map((option) => (
                <button
                  key={option.value}
                  type="button"
                  onClick={() => onGenreSelect(option.value, option.label)}
                  className="press-hover-action inline-flex h-9 shrink-0 items-center rounded-full border border-(--border-muted) bg-(--bg-soft) px-2 text-xs font-medium text-(--text) transition-none focus:outline-hidden focus-visible:ring-2 focus-visible:ring-emerald-500/50"
                >
                  {option.label}
                </button>
              ))}
            </div>
          </div>
        )}
      </div>
    </section>
  );
};
