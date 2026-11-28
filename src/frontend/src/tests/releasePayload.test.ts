import { describe, it, expect } from 'vitest';

import type { Book, Release } from '../types';
import { buildReleaseDownloadPayload } from '../utils/releasePayload';

const book: Book = {
  id: 'hc-1',
  title: 'Drive',
  author: 'James S. A. Corey',
  year: '2012',
  preview: 'https://img/drive.jpg',
  series_name: 'The Expanse',
  series_position: 2.6,
  subtitle: 'An Expanse Short Story',
  provider: 'hardcover',
  provider_id: 'hc-1',
  source: 'direct_download',
};

const release: Release = {
  source: 'audiobookbay',
  source_id: 'abb-1',
  title: 'James S. A. Corey - The Expanse Complete 2.0',
  format: 'm4b',
  language: 'en',
  download_url: 'https://audiobookbay.lu/abss/expanse/',
};

describe('buildReleaseDownloadPayload', () => {
  it('describes the searched book and the chosen release', () => {
    const payload = buildReleaseDownloadPayload(book, release, 'audiobook');
    expect(payload).toMatchObject({
      source: 'audiobookbay',
      source_id: 'abb-1',
      title: 'Drive',
      author: 'James S. A. Corey',
      series_name: 'The Expanse',
      series_position: 2.6,
      language: 'en',
      content_type: 'audiobook',
    });
    expect(payload.multi_book).toBeUndefined();
    expect(payload.book_plan).toBeUndefined();
  });

  it('uses the release title and author for manual books', () => {
    const manual: Book = { ...book, provider: 'manual', title: 'ignored' };
    const withAuthor = { ...release, extra: { author: 'Release Author' } };
    const payload = buildReleaseDownloadPayload(manual, withAuthor, 'audiobook');
    expect(payload.title).toBe(release.title);
    expect(payload.author).toBe('Release Author');
  });

  it('flags a manual multi-book pack', () => {
    const payload = buildReleaseDownloadPayload(book, release, 'audiobook', { multiBook: true });
    expect(payload.multi_book).toBe(true);
    expect(payload.book_plan).toBeUndefined();
  });

  it('attaches the approved book plan', () => {
    const plan = [{ title: 'Leviathan Wakes', series_position: 1, year: 2011, files: ['a.m4b'] }];
    const payload = buildReleaseDownloadPayload(book, release, 'audiobook', {
      multiBook: true,
      bookPlan: plan,
    });
    expect(payload.multi_book).toBe(true);
    expect(payload.book_plan).toEqual(plan);
  });

  it('names the reopened request a retried release belongs to', () => {
    const payload = buildReleaseDownloadPayload(book, release, 'audiobook', { requestId: 12 });
    expect(payload.request_id).toBe(12);
  });

  it('leaves the request out of a plain download', () => {
    expect(buildReleaseDownloadPayload(book, release, 'audiobook')).not.toHaveProperty(
      'request_id',
    );
  });
});

describe('audiobook destinations', () => {
  it('keeps the library with format and pack selections', () => {
    const payload = buildReleaseDownloadPayload(book, release, 'audiobook', {
      audiobookDestinationId: 'fiction',
      multiBook: true,
      ignoredFiles: ['sample.mp3'],
    });
    expect(payload).toMatchObject({
      audiobook_destination_id: 'fiction',
      multi_book: true,
      ignored_files: ['sample.mp3'],
    });
  });
  it('distinguishes an explicit default from an omitted choice', () => {
    expect(
      buildReleaseDownloadPayload(book, release, 'audiobook').audiobook_destination_id,
    ).toBeUndefined();
    expect(
      buildReleaseDownloadPayload(book, release, 'audiobook', { audiobookDestinationId: '' })
        .audiobook_destination_id,
    ).toBe('');
  });
  it('never routes the ebook in a combined download to an audiobook destination', () => {
    expect(
      buildReleaseDownloadPayload(book, release, 'ebook', { audiobookDestinationId: 'fiction' })
        .audiobook_destination_id,
    ).toBeUndefined();
  });
});
