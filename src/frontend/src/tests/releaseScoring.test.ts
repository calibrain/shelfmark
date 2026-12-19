import { describe, expect, it } from 'vitest';

import type { Release, ReleasesResponse } from '../types';
import {
  getBookAuthorCandidates,
  getBookTitleCandidates,
  sortReleasesByBookMatch,
} from '../utils/releaseScoring';

function book(title: string, author: string): ReleasesResponse['book'] {
  return { provider: 'test', provider_id: 'book', title, authors: [author] };
}

function release(sourceId: string, title: string, author?: string): Release {
  return { source: 'test', source_id: sourceId, title, extra: { author } };
}

describe('sortReleasesByBookMatch', () => {
  it.each([
    { title: '吾輩は猫である', author: '夏目漱石', unrelatedTitle: 'こころ' },
    { title: 'Война и мир', author: 'Лев Толстой', unrelatedTitle: 'Анна Каренина' },
  ])('ranks the matching release for $title first', ({ title, author, unrelatedTitle }) => {
    const target = book(title, author);
    const matching = release('matching', title, author);
    const unrelated = release('unrelated', unrelatedTitle, author);

    const sorted = sortReleasesByBookMatch(
      [unrelated, matching],
      getBookTitleCandidates(null, target),
      getBookAuthorCandidates(null, target),
    );

    expect(sorted).toEqual([matching, unrelated]);
  });

  it('matches canonically equivalent spellings in author metadata', () => {
    const target = book('Selected Works', 'E\u0301mile Zola');
    const matching = release('matching', target.title, 'Émile Zola');
    const unrelated = release('unrelated', target.title, 'Gustave Flaubert');

    const sorted = sortReleasesByBookMatch(
      [unrelated, matching],
      getBookTitleCandidates(null, target),
      getBookAuthorCandidates(null, target),
    );

    expect(sorted).toEqual([matching, unrelated]);
  });

  it('still matches ASCII names with different case and punctuation', () => {
    const target = book('Pride and Prejudice', 'Jane Austen');
    const matching = release('matching', 'PRIDE-AND-PREJUDICE', 'Austen, Jane');
    const unrelated = release('unrelated', target.title, 'Other Author');

    const sorted = sortReleasesByBookMatch(
      [unrelated, matching],
      getBookTitleCandidates(null, target),
      getBookAuthorCandidates(null, target),
    );

    expect(sorted).toEqual([matching, unrelated]);
  });
});
