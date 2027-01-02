import { afterEach, describe, expect, it, vi } from 'vitest';

import {
  filenameFromContentDisposition,
  shareDownloadedFile,
} from '../utils/iosStandaloneDownloads';

describe('filenameFromContentDisposition', () => {
  it('uses a UTF-8 filename* header', () => {
    expect(
      filenameFromContentDisposition(
        'attachment; filename="fallback.mp3"; filename*=UTF-8\'\'Harry%20Potter.mp3',
        'Book',
      ),
    ).toBe('Harry Potter.mp3');
  });

  it('uses a quoted filename header', () => {
    expect(filenameFromContentDisposition('attachment; filename="The Ice Limit.m4b"', 'Book')).toBe(
      'The Ice Limit.m4b',
    );
  });

  it('falls back to the book title and adds an extension from the MIME type', () => {
    expect(filenameFromContentDisposition(null, 'Harry Potter', 'audio/mpeg')).toBe(
      'Harry Potter.mp3',
    );
  });

  it('strips characters that are unsafe in filenames', () => {
    expect(filenameFromContentDisposition('attachment; filename="a/b:c?d.epub"', 'Book')).toBe(
      'a b c d.epub',
    );
  });
});

describe('shareDownloadedFile', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('treats NotAllowedError as unsupported so callers can fall back to a download', async () => {
    const share = vi
      .fn()
      .mockRejectedValue(new DOMException('Not allowed without a gesture', 'NotAllowedError'));
    vi.stubGlobal('navigator', { share, canShare: () => true });
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue({
        ok: true,
        status: 200,
        headers: new Headers({ 'content-disposition': 'attachment; filename="Dune.mp3"' }),
        blob: async () => new Blob(['audio'], { type: 'audio/mpeg' }),
      }),
    );

    await expect(shareDownloadedFile('/api/localdownload?id=1', 'Dune')).resolves.toBe(
      'unsupported',
    );
  });
});
