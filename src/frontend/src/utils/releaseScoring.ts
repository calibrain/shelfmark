import type { Book, Release, ReleasesResponse } from '../types';
import { isRecord } from './objectHelpers';

function normalizeMatchText(value: string): string {
  return value
    .toLowerCase()
    .normalize('NFC')
    .replace(/[^\p{L}\p{M}\p{N}]+/gu, ' ')
    .trim();
}

function collectNormalizedStrings(values: Array<string | null | undefined>): string[] {
  const seen = new Set<string>();
  const normalizedValues: string[] = [];

  for (const value of values) {
    if (!value) continue;
    const normalized = normalizeMatchText(value);
    if (!normalized || seen.has(normalized)) continue;
    seen.add(normalized);
    normalizedValues.push(normalized);
  }

  return normalizedValues;
}

function getLocalizedTitleValues(raw: unknown): string[] {
  if (!isRecord(raw) || Array.isArray(raw)) {
    return [];
  }

  const values: string[] = [];
  for (const value of Object.values(raw)) {
    if (typeof value === 'string' && value.trim()) {
      values.push(value);
    }
  }
  return values;
}

function splitAuthorString(author: string): string[] {
  return author
    .split(',')
    .map((part) => part.trim())
    .filter(Boolean);
}

export function getBookTitleCandidates(
  uiBook: Book | null,
  responseBook: ReleasesResponse['book'] | undefined,
): string[] {
  return collectNormalizedStrings([
    responseBook?.search_title,
    responseBook?.title,
    ...getLocalizedTitleValues(responseBook?.titles_by_language),
    uiBook?.search_title,
    uiBook?.title,
    ...getLocalizedTitleValues(uiBook?.titles_by_language),
  ]);
}

// Display fallbacks for a book with no author (utils/bookTransformers.ts), not names.
const AUTHOR_PLACEHOLDERS = new Set(['unknown', 'unknown author']);

export function getBookAuthorCandidates(
  uiBook: Book | null,
  responseBook: ReleasesResponse['book'] | undefined,
): string[] {
  const responseAuthors = responseBook?.authors ?? [];
  const uiAuthors = uiBook?.authors ?? [];
  const uiAuthorParts = uiBook?.author ? splitAuthorString(uiBook.author) : [];
  return collectNormalizedStrings([
    responseBook?.search_author,
    ...responseAuthors,
    uiBook?.search_author,
    ...uiAuthors,
    ...uiAuthorParts,
  ]).filter((candidate) => !AUTHOR_PLACEHOLDERS.has(candidate));
}

function getReleaseAuthorForMatch(release: Release): string | null {
  const rawAuthor = release.extra?.author;
  if (typeof rawAuthor !== 'string') {
    return null;
  }

  const normalized = normalizeMatchText(rawAuthor);
  return normalized || null;
}

function hasAuthorMatch(release: Release, authorCandidates: string[]): boolean {
  if (authorCandidates.length === 0) {
    return false;
  }

  const releaseAuthor = getReleaseAuthorForMatch(release);
  if (!releaseAuthor) {
    return false;
  }

  const releaseTokens = new Set(releaseAuthor.split(' ').filter(Boolean));
  return authorCandidates.some((candidate) => {
    const candidateTokens = candidate.split(' ').filter(Boolean);
    return candidateTokens.length > 0 && candidateTokens.every((token) => releaseTokens.has(token));
  });
}

const STOP_WORDS = new Set([
  'a',
  'an',
  'the',
  'and',
  'or',
  'of',
  'in',
  'to',
  'for',
  'on',
  'at',
  'by',
  'is',
]);

function removeStopWords(text: string): string {
  return text
    .split(' ')
    .filter((w) => !STOP_WORDS.has(w))
    .join(' ');
}

// Same share of title words that auto-download's strict match requires.
const TITLE_MATCH_THRESHOLD = 0.85;

const GENERATIONAL_SUFFIXES = new Set(['jr', 'sr', 'ii', 'iii', 'iv']);

// Letters NFKD leaves whole, folded as the backend's text_match does ("Nesbø" is "nesbo").
const LETTER_FOLDS: Record<string, string> = {
  ß: 'ss',
  æ: 'ae',
  œ: 'oe',
  ø: 'o',
  ł: 'l',
  đ: 'd',
  ð: 'd',
  þ: 'th',
  ı: 'i',
};

export type ReleaseMatchGrade = 'match' | 'close' | 'other';

const GRADE_RANK: Record<ReleaseMatchGrade, number> = { match: 0, close: 1, other: 2 };

/**
 * Words of already-normalized text, compared without diacritics, and with a possessive
 * "s" kept on its word: "Ender's Game" and "Enders Game" both give "enders game".
 */
function foldedTokens(normalizedText: string): string[] {
  const folded = normalizedText
    .normalize('NFKD')
    .replace(/\p{M}/gu, '')
    .replace(/[ßæœøłđðþı]/g, (letter) => LETTER_FOLDS[letter] ?? letter);
  const tokens: string[] = [];
  for (const token of folded.split(' ')) {
    if (token === 's' && tokens.length > 0) {
      tokens[tokens.length - 1] += 's';
    } else {
      tokens.push(token);
    }
  }
  return tokens;
}

function significantTokens(normalizedText: string): string[] {
  return foldedTokens(normalizedText).filter(
    (token) => !STOP_WORDS.has(token) && token.length >= 2,
  );
}

// Title stop words stay: "An" and "To" are surnames. In "Austen, Jane" the surname
// comes before the comma.
function getSurname(author: string): string | null {
  const name = normalizeMatchText(author.split(',')[0]);
  const tokens = foldedTokens(name).filter(
    (token) => token.length >= 2 && !GENERATIONAL_SUFFIXES.has(token) && !/^\d+$/.test(token),
  );
  return tokens.at(-1) ?? null;
}

/**
 * One surname per author of the book. Each entry of an authors list is one name, so a
 * comma in it marks "Surname, Given". The display string joins several authors with
 * commas, so it is split into names only when there is no authors list.
 */
export function getBookAuthorSurnames(
  uiBook: Book | null,
  responseBook: ReleasesResponse['book'] | undefined,
): string[] {
  const names = [
    responseBook?.search_author,
    ...(responseBook?.authors ?? []),
    uiBook?.search_author,
    ...(uiBook?.authors ?? []),
  ].filter((name): name is string => Boolean(name?.trim()));
  if (names.length === 0 && uiBook?.author) {
    names.push(...splitAuthorString(uiBook.author));
  }
  const surnames = names
    .filter((name) => !AUTHOR_PLACEHOLDERS.has(normalizeMatchText(name)))
    .map(getSurname)
    .filter((surname) => surname !== null);
  return [...new Set(surnames)];
}

/**
 * Grade each release by whether it agrees with the book on title and author surname:
 * both is "match", one is "close", neither is "other". The surname is also looked for
 * in the release title, since many indexers send no author field, and any of the
 * book's authors counts (auto-download checks only the first). Surnames come from
 * getBookAuthorSurnames; with none, the title decides on its own.
 *
 * Returns null when the book's title has no words to grade on (no title, or one like
 * "V."), so callers can leave the list ungraded rather than grade everything down.
 */
export function gradeReleasesByBookMatch(
  releases: Release[],
  titleCandidates: string[],
  surnames: string[],
): Map<Release, ReleaseMatchGrade> | null {
  const wantedTitles = titleCandidates.map(significantTokens).filter((tokens) => tokens.length > 0);
  if (wantedTitles.length === 0) {
    return null;
  }
  const grades = new Map<Release, ReleaseMatchGrade>();
  for (const release of releases) {
    const titleTokens = new Set(foldedTokens(normalizeMatchText(release.title)));
    const titleOk = wantedTitles.some(
      (wanted) =>
        wanted.filter((token) => titleTokens.has(token)).length / wanted.length >=
        TITLE_MATCH_THRESHOLD,
    );

    // With no author to check, the title decides on its own, as in auto-download.
    let authorOk = titleOk;
    if (surnames.length > 0) {
      const authorTokens = new Set([
        ...titleTokens,
        ...foldedTokens(getReleaseAuthorForMatch(release) ?? ''),
      ]);
      authorOk = surnames.some((surname) => authorTokens.has(surname));
    }

    let grade: ReleaseMatchGrade = 'other';
    if (titleOk && authorOk) grade = 'match';
    else if (titleOk || authorOk) grade = 'close';
    grades.set(release, grade);
  }
  return grades;
}

function getTitleMatchScore(title: string, titleCandidate: string): number {
  const normalizedTitle = normalizeMatchText(title);
  if (!normalizedTitle || !titleCandidate) {
    return 0;
  }

  // Exact match on full normalized strings (highest score)
  if (normalizedTitle === titleCandidate) {
    return 10000;
  }

  // Also check with stop words stripped for substring comparisons
  const strippedTitle = removeStopWords(normalizedTitle);
  const strippedCandidate = removeStopWords(titleCandidate);

  let score = 0;

  if (normalizedTitle.startsWith(titleCandidate) || strippedTitle.startsWith(strippedCandidate)) {
    score += 6000;
  } else if (
    normalizedTitle.includes(titleCandidate) ||
    strippedTitle.includes(strippedCandidate)
  ) {
    score += 3000;
  }

  // Token overlap uses stop-word-stripped versions so only meaningful words are compared
  const candidateTokens = strippedCandidate.split(' ').filter((token) => token.length >= 3);
  if (candidateTokens.length > 0) {
    const titleTokens = new Set(strippedTitle.split(' '));
    const matchedTokens = candidateTokens.filter((token) => titleTokens.has(token)).length;
    score += Math.round((matchedTokens / candidateTokens.length) * 2500);
  }

  // Prefer closer-length titles when match quality is otherwise similar.
  score -= Math.min(Math.abs(normalizedTitle.length - titleCandidate.length), 100);

  return score;
}

export function sortReleasesByBookMatch(
  releases: Release[],
  titleCandidates: string[],
  authorCandidates: string[],
  // Grade first when given (see gradeReleasesByBookMatch); omit for the score alone.
  surnames?: string[],
): Release[] {
  if (titleCandidates.length === 0) {
    return releases;
  }

  const grades = surnames ? gradeReleasesByBookMatch(releases, titleCandidates, surnames) : null;
  return releases
    .map((release, index) => {
      const grade = grades?.get(release);
      return {
        release,
        index,
        rank: grade ? GRADE_RANK[grade] : 0,
        // Within a grade, the title score decides, and a full author name in the
        // release's author field still breaks ties ahead of a surname found in the title.
        score:
          titleCandidates.reduce(
            (best, candidate) => Math.max(best, getTitleMatchScore(release.title, candidate)),
            0,
          ) + (hasAuthorMatch(release, authorCandidates) ? 1500 : 0),
      };
    })
    .toSorted((a, b) => {
      const rankDiff = a.rank - b.rank;
      if (rankDiff !== 0) {
        return rankDiff;
      }
      const scoreDiff = b.score - a.score;
      if (scoreDiff !== 0) {
        return scoreDiff;
      }
      return a.index - b.index;
    })
    .map(({ release }) => release);
}
