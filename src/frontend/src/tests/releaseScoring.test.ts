import { describe, expect, it } from 'vitest';

import type { Book, Release, ReleasesResponse } from '../types';
import {
  getBookAuthorCandidates,
  getBookAuthorSurnames,
  getBookTitleCandidates,
  gradeReleasesByBookMatch,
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

function grade(target: ReleasesResponse['book'], item: Release) {
  return gradeReleasesByBookMatch(
    [item],
    getBookTitleCandidates(null, target),
    getBookAuthorSurnames(null, target),
  )?.get(item);
}

describe('gradeReleasesByBookMatch', () => {
  const traveler = book('The Traveler', 'Andrea Wulf');

  it('finds the surname in the release title when there is no author field', () => {
    expect(grade(traveler, release('r', 'Wulf, Andrea - The Traveler'))).toBe('match');
  });

  it('finds the surname in the author field', () => {
    expect(grade(traveler, release('r', 'The Traveler', 'Andrea Wulf'))).toBe('match');
  });

  it('grades the same title by nobody, or by someone else, as close', () => {
    expect(grade(traveler, release('r', 'The Traveler'))).toBe('close');
    expect(grade(traveler, release('r', 'The Traveler', 'John Twelve Hawks'))).toBe('close');
  });

  it('grades the right author on another title as close', () => {
    expect(grade(traveler, release('r', 'Andrea Wulf - The Invention of Nature'))).toBe('close');
  });

  it('grades a release that agrees on neither as other', () => {
    expect(grade(traveler, release('r', 'Paulo Coelho - The Alchemist'))).toBe('other');
  });

  it('needs nearly every title word', () => {
    const seven = book('Alpha Bravo Charlie Delta Echo Foxtrot Golf', 'Ann Writer');
    const six = book('Alpha Bravo Charlie Delta Echo Foxtrot', 'Ann Writer');
    const missingOne = release('r', 'Writer - Alpha Bravo Charlie Delta Echo Foxtrot');
    const missingOfSix = release('r', 'Writer - Alpha Bravo Charlie Delta Echo');
    expect(grade(seven, missingOne)).toBe('match');
    expect(grade(six, missingOfSix)).toBe('close');
  });

  it('grades on the title alone when the book has no author', () => {
    const noAuthor = { provider: 'test', provider_id: 'book', title: 'The Traveler' };
    expect(grade(noAuthor, release('r', 'The Traveler'))).toBe('match');
    expect(grade(noAuthor, release('r', 'The Alchemist'))).toBe('other');
  });

  it("accepts any of the book's authors", () => {
    const omens = {
      provider: 'test',
      provider_id: 'book',
      title: 'Good Omens',
      authors: ['Terry Pratchett', 'Neil Gaiman'],
    };
    expect(grade(omens, release('r', 'Gaiman - Good Omens'))).toBe('match');
  });

  it('ignores accents and folded letters the release leaves out', () => {
    const solitude = book('Cien años de soledad', 'Gabriel García Márquez');
    const bat = book('The Bat', 'Jo Nesbø');
    expect(grade(solitude, release('r', 'Garcia Marquez - Cien anos de soledad'))).toBe('match');
    expect(grade(bat, release('r', 'Nesbo - The Bat'))).toBe('match');
  });

  it('reads a possessive with or without its apostrophe', () => {
    const ender = book("Ender's Game", 'Orson Scott Card');
    expect(grade(ender, release('r', 'Card - Enders Game'))).toBe('match');
    expect(grade(ender, release('r', "Card - Ender's Game"))).toBe('match');
  });

  it('skips a generational suffix when picking the surname', () => {
    const gates = book('Colored People', 'Henry Louis Gates III');
    expect(grade(gates, release('r', 'Gates - Colored People'))).toBe('match');
  });

  it('keeps a surname that is also a title stop word', () => {
    const an = book('Example Book', 'John An');
    expect(grade(an, release('r', 'An - Example Book'))).toBe('match');
    expect(grade(an, release('r', 'John - Example Book'))).toBe('close');
  });

  it('reads "Surname, Given" as one author', () => {
    const pride = book('Pride and Prejudice', 'Austen, Jane');
    expect(grade(pride, release('r', 'Jane Smith - Pride and Prejudice'))).toBe('close');
    expect(grade(pride, release('r', 'Austen - Pride and Prejudice'))).toBe('match');
  });

  it('splits the display author string only when there is no authors list', () => {
    const omens: Book = { id: 'b', title: 'Good Omens', author: 'Terry Pratchett, Neil Gaiman' };
    const wulf: Book = { ...omens, author: 'Wulf, Andrea', authors: ['Wulf, Andrea'] };
    expect(getBookAuthorSurnames(omens, undefined)).toEqual(['pratchett', 'gaiman']);
    expect(getBookAuthorSurnames(wulf, undefined)).toEqual(['wulf']);
  });

  it('treats an "Unknown" author as no author', () => {
    const unknown: Book = { id: 'b', title: 'The Traveler', author: 'Unknown' };
    const item = release('r', 'The Traveler');
    expect(
      gradeReleasesByBookMatch(
        [item],
        getBookTitleCandidates(unknown, undefined),
        getBookAuthorSurnames(unknown, undefined),
      )?.get(item),
    ).toBe('match');
  });

  it('leaves the list ungraded when the title has no words to grade on', () => {
    const pynchon = book('V.', 'Thomas Pynchon');
    const item = release('r', 'Pynchon - V.');
    expect(
      gradeReleasesByBookMatch(
        [item],
        getBookTitleCandidates(null, pynchon),
        getBookAuthorSurnames(null, pynchon),
      ),
    ).toBeNull();
  });

  it('matches an unspaced CJK title only as a whole', () => {
    const neko = book('吾輩は猫である', '夏目漱石');
    expect(grade(neko, release('r', '吾輩は猫である', '夏目漱石'))).toBe('match');
    expect(grade(neko, release('r', '吾輩は猫である 上巻', '夏目漱石'))).toBe('match');
    expect(grade(neko, release('r', '吾輩は猫である上巻', '夏目漱石'))).toBe('close');
  });
});

describe('sortReleasesByBookMatch by grade', () => {
  it('prefers the right author over the closest title', () => {
    const target = book('The Traveler', 'Andrea Wulf');
    const exactOther = release('exact', 'The Traveler');
    const prefixOther = release('prefix', "The Traveler's Gift", 'Andy Andrews');
    const theBook = release('book', 'Wulf, Andrea - The Traveler');

    const sorted = sortReleasesByBookMatch(
      [exactOther, prefixOther, theBook],
      getBookTitleCandidates(null, target),
      getBookAuthorCandidates(null, target),
      getBookAuthorSurnames(null, target),
    );

    expect(sorted).toEqual([theBook, exactOther, prefixOther]);
  });

  it('keeps the score-only order without surnames', () => {
    const target = book('The Traveler', 'Andrea Wulf');
    const exactOther = release('exact', 'The Traveler');
    const theBook = release('book', 'Wulf, Andrea - The Traveler');

    const sorted = sortReleasesByBookMatch(
      [theBook, exactOther],
      getBookTitleCandidates(null, target),
      getBookAuthorCandidates(null, target),
    );

    expect(sorted).toEqual([exactOther, theBook]);
  });
});
