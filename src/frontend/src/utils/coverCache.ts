const loadedCoverUrls = new Set<string>();
const loadedCoverImages = new Map<string, HTMLImageElement>();
const MAX_LOADED_COVER_IMAGES = 120;

export const getLoadedCoverImage = (url?: string): HTMLImageElement | undefined =>
  url ? loadedCoverImages.get(url) : undefined;
const inFlightCoverLoads = new Map<string, Promise<boolean>>();

export const markCoverLoaded = (url?: string): void => {
  if (url) {
    loadedCoverUrls.add(url);
  }
};

export const isCoverLoaded = (url?: string): boolean => Boolean(url && loadedCoverUrls.has(url));

/** Eagerly fetch/decode a cover and remember it so result cards render without a fade. */
export const preloadCover = (url?: string, timeoutMs = 1500): Promise<boolean> => {
  if (!url) {
    return Promise.resolve(false);
  }
  if (loadedCoverUrls.has(url)) {
    return Promise.resolve(true);
  }
  const existing = inFlightCoverLoads.get(url);
  if (existing) {
    return existing;
  }
  let resolvePromise: ((loaded: boolean) => void) | undefined;
  const promise = new Promise<boolean>((resolve) => {
    resolvePromise = resolve;
  });
  inFlightCoverLoads.set(url, promise);
  const image = new Image();
  let settled = false;
  let timeoutId: number | undefined;
  const finish = (loaded: boolean) => {
    if (settled) {
      return;
    }
    settled = true;
    if (timeoutId !== undefined) {
      window.clearTimeout(timeoutId);
    }
    if (loaded) {
      loadedCoverUrls.add(url);
      loadedCoverImages.set(url, image);
      while (loadedCoverImages.size > MAX_LOADED_COVER_IMAGES) {
        const oldest = loadedCoverImages.keys().next().value;
        if (oldest === undefined) {
          break;
        }
        loadedCoverImages.delete(oldest);
      }
    }
    inFlightCoverLoads.delete(url);
    resolvePromise?.(loaded);
  };
  image.addEventListener(
    'load',
    () => {
      if (typeof image.decode === 'function') {
        image.decode().then(
          () => finish(true),
          () => finish(true),
        );
      } else {
        finish(true);
      }
    },
    { once: true },
  );
  image.addEventListener('error', () => finish(false), { once: true });
  timeoutId = window.setTimeout(() => finish(false), timeoutMs);
  image.src = url;
  if (image.complete && image.naturalWidth > 0) {
    if (typeof image.decode === 'function') {
      image.decode().then(
        () => finish(true),
        () => finish(true),
      );
    } else {
      finish(true);
    }
  } else if (image.complete) {
    finish(false);
  }
  return promise;
};

/** Preload a batch concurrently, bounded by a per-image timeout. */
export const preloadCovers = async (
  urls: Array<string | undefined>,
  timeoutMs = 1500,
): Promise<void> => {
  const unique = [...new Set(urls.filter((url): url is string => Boolean(url)))];
  await Promise.all(unique.map((url) => preloadCover(url, timeoutMs)));
};

const DETAILS_SIMILAR_COVER_BATCH = 12;
const DETAILS_COVER_PRELOAD_BUDGET_MS = 2500;
const DETAILS_COVER_BACKGROUND_TIMEOUT_MS = 2500;

/** Preload the main cover and visible Similar Books covers before opening Info. */
export const preloadDetailsCovers = async (
  coverUrl?: string,
  similarCoverUrls: Array<string | undefined> = [],
): Promise<void> => {
  const similar = similarCoverUrls.filter((url): url is string => Boolean(url));
  const rest = similar.slice(DETAILS_SIMILAR_COVER_BATCH);
  if (rest.length > 0) {
    void preloadCovers(rest, DETAILS_COVER_BACKGROUND_TIMEOUT_MS);
  }
  await Promise.all([
    preloadCover(coverUrl, DETAILS_COVER_PRELOAD_BUDGET_MS),
    preloadCovers(similar.slice(0, DETAILS_SIMILAR_COVER_BATCH), DETAILS_COVER_PRELOAD_BUDGET_MS),
  ]);
};
