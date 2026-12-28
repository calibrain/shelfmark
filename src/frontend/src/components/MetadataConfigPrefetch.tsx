import { useMountEffect } from '@/hooks/useMountEffect';
import { getMetadataSearchConfig } from '@/services/api';
import type { ContentType, MetadataSearchField } from '@/types';

interface MetadataConfigPrefetchProps {
  contentType: ContentType;
  metadataProviders: string[];
  /** The active provider is already loaded by MetadataConfigSession; skip its fetch. */
  skipProvider?: string | null;
  /** Scopes already present in the fields cache (read once at mount via the keyed remount). */
  cachedScopes?: Record<string, unknown>;
  onResolved: (scope: string, fields: MetadataSearchField[]) => void;
}

/**
 * Fetches every enabled metadata provider's search fields in the background for the
 * current content type so switching providers in the menu is instant: the new
 * provider's "Search by" targets are already cached and never collapse/pop back in.
 */
export const MetadataConfigPrefetch = ({
  contentType,
  metadataProviders,
  skipProvider,
  cachedScopes,
  onResolved,
}: MetadataConfigPrefetchProps) => {
  useMountEffect(() => {
    let cancelled = false;

    const contentTypes: ContentType[] = ['ebook', 'audiobook'];
    for (const targetContentType of contentTypes) {
      for (const provider of metadataProviders) {
        const scope = `${targetContentType}:${provider}`;
        // The active provider is already being fetched by MetadataConfigSession for the
        // current content type; everything else (including the other content type) is
        // prefetched so switching content type or provider never collapses Search by.
        if (
          (targetContentType === contentType && provider === skipProvider) ||
          cachedScopes?.[scope]
        ) {
          continue;
        }
        void getMetadataSearchConfig(targetContentType, provider)
          .then((config) => {
            if (cancelled || !config || !Array.isArray(config.search_fields)) {
              return;
            }
            onResolved(scope, config.search_fields);
          })
          .catch((error) => {
            console.error('Failed to prefetch metadata search fields:', error);
          });
      }
    }

    return () => {
      cancelled = true;
    };
  });

  return null;
};
