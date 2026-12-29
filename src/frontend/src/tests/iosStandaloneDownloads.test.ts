import { describe, expect, it } from 'vitest';

import { filenameFromContentDisposition } from '../utils/iosStandaloneDownloads';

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
