import { describe, it, expect } from 'vitest';

import {
  getConfiguredMetadataProviderForContentType,
  sameMetadataSearchFields,
} from '../utils/metadataProviders';

describe('metadataProviders', () => {
  it('uses the audiobook-specific provider when one is configured', () => {
    expect(
      getConfiguredMetadataProviderForContentType({
        contentType: 'audiobook',
        configuredMetadataProvider: 'openlibrary',
        configuredAudiobookMetadataProvider: 'hardcover',
      }),
    ).toBe('hardcover');
  });

  it('falls back to the main provider for audiobooks when needed', () => {
    expect(
      getConfiguredMetadataProviderForContentType({
        contentType: 'audiobook',
        configuredMetadataProvider: 'hardcover',
        configuredAudiobookMetadataProvider: null,
      }),
    ).toBe('hardcover');
  });

  it('uses the main provider for ebook searches', () => {
    expect(
      getConfiguredMetadataProviderForContentType({
        contentType: 'ebook',
        configuredMetadataProvider: 'hardcover',
        configuredAudiobookMetadataProvider: 'openlibrary',
      }),
    ).toBe('hardcover');
  });
});

describe('sameMetadataSearchFields', () => {
  it('treats identical field lists with different array identities as equal', () => {
    const a = [{ key: 'author', label: 'Author' }];
    const b = [{ key: 'author', label: 'Author' }];
    expect(sameMetadataSearchFields(a, b)).toBe(true);
  });

  it('returns true for the same array reference', () => {
    const fields = [{ key: 'title', label: 'Title' }];
    expect(sameMetadataSearchFields(fields, fields)).toBe(true);
  });

  it('detects added, removed or changed fields', () => {
    expect(sameMetadataSearchFields([{ key: 'a' }], [])).toBe(false);
    expect(sameMetadataSearchFields([{ key: 'a' }], [{ key: 'b' }])).toBe(false);
    expect(
      sameMetadataSearchFields(
        [{ key: 'series', label: 'Series' }],
        [{ key: 'series', label: 'Series name' }],
      ),
    ).toBe(false);
  });
});
