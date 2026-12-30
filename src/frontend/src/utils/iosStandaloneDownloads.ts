import { withBasePath } from './basePath';

const STANDALONE_QUERY = '(display-mode: standalone), (display-mode: fullscreen)';

const MIME_EXTENSIONS: Record<string, string> = {
  'application/epub+zip': '.epub',
  'application/pdf': '.pdf',
  'audio/flac': '.flac',
  'audio/mp4': '.m4b',
  'audio/mpeg': '.mp3',
  'audio/x-m4b': '.m4b',
  'audio/x-mpeg': '.mp3',
  'text/plain': '.txt',
};

export function isIosStandalone(): boolean {
  if (typeof document === 'undefined') {
    return false;
  }
  return (
    document.documentElement.classList.contains('ios-standalone') ||
    window.matchMedia(STANDALONE_QUERY).matches
  );
}

export function isIosDevice(): boolean {
  if (typeof navigator === 'undefined') {
    return false;
  }
  const userAgent = navigator.userAgent ?? '';
  const platform = navigator.platform ?? '';
  return (
    /iPad|iPhone|iPod/.test(userAgent) || (platform === 'MacIntel' && navigator.maxTouchPoints > 1)
  );
}

export function supportsFileShare(): boolean {
  return (
    typeof navigator.share === 'function' &&
    typeof navigator.canShare === 'function' &&
    typeof File === 'function'
  );
}

export function shouldShareIosDownloads(): boolean {
  return isIosDevice() && supportsFileShare();
}

function sanitizeFilename(name: string): string {
  const cleaned = name
    .replace(/[\\/:*?"<>|]+/g, ' ')
    .replace(/\s+/g, ' ')
    .trim();
  return cleaned || 'download';
}

function extensionForMimeType(mimeType: string | undefined): string {
  if (!mimeType) {
    return '';
  }
  const baseType = mimeType.split(';')[0]?.trim().toLowerCase() ?? '';
  return MIME_EXTENSIONS[baseType] ?? '';
}

export function filenameFromContentDisposition(
  header: string | null,
  fallbackName: string,
  mimeType?: string,
): string {
  let filename = '';
  if (header) {
    const utf8Match = /filename\*\s*=\s*(?:UTF-8'')?([^;]+)/i.exec(header);
    if (utf8Match?.[1]) {
      const raw = utf8Match[1].trim().replace(/^"|"$/g, '');
      try {
        filename = decodeURIComponent(raw);
      } catch {
        filename = raw;
      }
    }
    if (!filename) {
      const quotedMatch = /filename\s*=\s*"((?:\\.|[^"])*)"/i.exec(header);
      const plainMatch = /filename\s*=\s*([^;]+)/i.exec(header);
      const raw = quotedMatch?.[1] ?? plainMatch?.[1] ?? '';
      filename = raw.replace(/^"|"$/g, '').replace(/\\(.)/g, '$1').trim();
    }
  }
  if (!filename) {
    filename = fallbackName;
  }
  const sanitized = sanitizeFilename(filename);
  if (/\.[a-z0-9]{1,8}$/i.test(sanitized)) {
    return sanitized;
  }
  return `${sanitized}${extensionForMimeType(mimeType)}`;
}

export async function shareDownloadedFile(
  url: string,
  fallbackName: string,
): Promise<'shared' | 'unsupported'> {
  if (!supportsFileShare()) {
    return 'unsupported';
  }
  const response = await fetch(url, { credentials: 'same-origin' });
  if (!response.ok) {
    throw new Error(`Download failed with status ${response.status}`);
  }
  const blob = await response.blob();
  const filename = filenameFromContentDisposition(
    response.headers.get('content-disposition'),
    fallbackName,
    blob.type,
  );
  const file = new File([blob], filename, {
    type: blob.type || 'application/octet-stream',
  });
  if (!navigator.canShare({ files: [file] })) {
    return 'unsupported';
  }
  try {
    await navigator.share({ files: [file], title: filename });
  } catch (error) {
    if (error instanceof DOMException && error.name === 'NotAllowedError') {
      return 'unsupported';
    }
    if (!(error instanceof DOMException && error.name === 'AbortError')) {
      throw error;
    }
  }
  return 'shared';
}

export function buildLocalDownloadUrl(bookId: string): string {
  return withBasePath(`/api/localdownload?id=${encodeURIComponent(bookId)}`);
}

export function triggerBrowserDownload(url: string, filename = ''): void {
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
}
