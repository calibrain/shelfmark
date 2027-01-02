import { describe, it, expect } from 'vitest';

import {
  buildQueryTargets,
  findQueryTarget,
  getDefaultQueryTargetKey,
  resolveRememberedQueryTarget,
} from '../utils/queryTargets';

describe('queryTargets', () => {
  it('builds direct-mode query targets', () => {
    const targets = buildQueryTargets({ searchMode: 'direct' });

    expect(targets.map((target) => target.key)).toEqual(['general', 'isbn', 'author', 'title']);
  });

  it('builds universal query targets from provider fields', () => {
    const targets = buildQueryTargets({
      searchMode: 'universal',
      metadataSearchFields: [
        {
          key: 'author',
          label: 'Author',
          type: 'TextSearchField',
          description: 'Search by author name',
        },
        {
          key: 'hardcover_list',
          label: 'List',
          type: 'DynamicSelectSearchField',
          options_endpoint: '/api/metadata/field-options?provider=hardcover&field=hardcover_list',
          description: 'Browse books from a list',
        },
      ],
      manualSearchAllowed: true,
    });

    expect(targets.map((target) => target.key)).toEqual([
      'general',
      'author',
      'hardcover_list',
      'manual',
    ]);
    expect(targets[1]?.source).toBe('provider-field');
    expect(targets[3]?.source).toBe('manual');
  });

  it('falls back to general when choosing a default target', () => {
    expect(getDefaultQueryTargetKey([])).toBe('general');
  });
});

describe('findQueryTarget', () => {
  const targets = buildQueryTargets({ searchMode: 'direct' });

  it('returns undefined for a missing or empty key', () => {
    expect(findQueryTarget(targets, undefined)).toBeUndefined();
    expect(findQueryTarget(targets, '')).toBeUndefined();
    expect(findQueryTarget(targets, 'series')).toBeUndefined();
  });

  it('matches an exact key', () => {
    expect(findQueryTarget(targets, 'author')?.key).toBe('author');
  });

  it('falls back to a case-insensitive match for custom provider field keys', () => {
    const providerTargets = buildQueryTargets({
      searchMode: 'universal',
      metadataSearchFields: [
        {
          key: 'hardcoverList',
          label: 'List',
          type: 'TextSearchField',
        },
      ],
    });

    expect(findQueryTarget(providerTargets, 'hardcoverlist')?.key).toBe('hardcoverList');
    expect(findQueryTarget(providerTargets, 'hardcoverList')?.key).toBe('hardcoverList');
  });
});

describe('resolveRememberedQueryTarget', () => {
  const targets = buildQueryTargets({ searchMode: 'direct' });

  it('returns the remembered target for the active scope', () => {
    expect(
      resolveRememberedQueryTarget({
        targets,
        scopedTargets: { 'ebook:hardcover': 'author', 'audiobook:hardcover': 'title' },
        scope: 'ebook:hardcover',
        legacyTarget: 'general',
      }),
    ).toBe('author');
  });

  it('returns general when a series browse override is cleared from general', () => {
    expect(
      resolveRememberedQueryTarget({
        targets,
        scopedTargets: { 'ebook:hardcover': 'general' },
        scope: 'ebook:hardcover',
        legacyTarget: 'series',
      }),
    ).toBe('general');
  });

  it('falls back to the default when the remembered target is unavailable', () => {
    expect(
      resolveRememberedQueryTarget({
        targets,
        scopedTargets: { 'ebook:hardcover': 'removed_target' },
        scope: 'ebook:hardcover',
        legacyTarget: 'author',
      }),
    ).toBe('general');
  });

  it('uses the legacy target only when no scoped choice exists', () => {
    expect(
      resolveRememberedQueryTarget({
        targets,
        scopedTargets: {},
        scope: 'ebook:hardcover',
        legacyTarget: 'title',
      }),
    ).toBe('title');
    expect(
      resolveRememberedQueryTarget({
        targets,
        scopedTargets: { 'audiobook:hardcover': 'author' },
        scope: 'ebook:hardcover',
        legacyTarget: 'title',
      }),
    ).toBe('general');
  });
});
