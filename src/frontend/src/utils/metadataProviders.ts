import type { ContentType } from '../types';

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

/** A provider switch must clear provider-scoped search state, but initial config loading must not. */
export const shouldResetSearchOnProviderChange = (
  previousProvider: string | null,
  nextProvider: string | null,
): boolean => Boolean(previousProvider && nextProvider && previousProvider !== nextProvider);
