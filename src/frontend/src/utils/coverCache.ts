const loadedCoverUrls = new Set<string>();

export const markCoverLoaded = (url?: string): void => {
  if (url) {
    loadedCoverUrls.add(url);
  }
};

export const isCoverLoaded = (url?: string): boolean => Boolean(url && loadedCoverUrls.has(url));
