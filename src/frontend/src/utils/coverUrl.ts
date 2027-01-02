/** Cover proxy thumbnail widths supported by the backend. */
export const COVER_THUMB_WIDTH = 160;
export const COVER_CARD_WIDTH = 240;
export const COVER_DETAIL_WIDTH = 960;

/**
 * Return the cover URL with a thumbnail width appended when it points at the
 * local `/api/covers/...` proxy. External URLs and already-sized URLs are left
 * untouched. Never mutate the stored preview value passed to the cover cache.
 */
export const coverUrlWithWidth = (
  url: string | undefined | null,
  width: number,
): string | undefined => {
  if (!url) {
    return undefined;
  }
  if (!url.includes('/api/covers/')) {
    return url;
  }
  if (/[?&]w=/.test(url)) {
    return url;
  }
  const separator = url.includes('?') ? '&' : '?';
  return `${url}${separator}w=${width}`;
};
