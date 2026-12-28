import type { ContentType } from '../types';

/**
 * Compares two metadata search-field lists by value so an identical response from a
 * refetch (e.g. the config session resolving after the prefetch) keeps the cached array
 * reference and doesn't force a re-render / queryTargets rebuild.
 */
export const sameMetadataSearchFields = (
  a: readonly unknown[],
  b: readonly unknown[],
): boolean => {
  if (a === b) {
    return true;
  }
  if (a.length !== b.length) {
    return false;
  }
  try {
    return JSON.stringify(a) === JSON.stringify(b);
  } catch {
    return false;
  }
};

export const getConfiguredMetadataProviderForContentType = ({
  contentType,
  configuredMetadataProvider,
  configuredAudiobookMetadataProvider,
}: {
  contentType: ContentType;
  configuredMetadataProvider: string | null;
  configuredAudiobookMetadataProvider: string | null;
}): string | null => {
  if (contentType === 'audiobook') {
    return configuredAudiobookMetadataProvider || configuredMetadataProvider || null;
  }

  return configuredMetadataProvider || null;
};
