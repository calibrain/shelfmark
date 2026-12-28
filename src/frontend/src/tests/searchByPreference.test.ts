import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import {
  clearSearchByScopes,
  getSearchByPreference,
  getSearchByScopes,
  migrateLegacySearchByScope,
  removeSearchByScopePreference,
  resolveSearchByScope,
  setSearchByPreference,
  setSearchByScopePreference,
} from '../utils/searchByPreference';

// No jsdom in this project's vitest setup, so stub the slice of localStorage this uses.
const makeStorage = (impl?: Partial<Storage>) => {
  const store = new Map<string, string>();
  return {
    getItem: (key: string) => store.get(key) ?? null,
    setItem: (key: string, value: string) => {
      store.set(key, value);
    },
    removeItem: (key: string) => {
      store.delete(key);
    },
    ...impl,
  };
};

const stubWindow = (storage: unknown) => {
  vi.stubGlobal('window', { localStorage: storage });
};

describe('searchByPreference', () => {
  beforeEach(() => {
    stubWindow(makeStorage());
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('returns null when nothing is stored', () => {
    expect(getSearchByPreference()).toBe(null);
  });

  it('round-trips a value through set/get', () => {
    setSearchByPreference('manual');
    expect(getSearchByPreference()).toBe('manual');
  });

  it('overwrites a previously stored value', () => {
    setSearchByPreference('manual');
    setSearchByPreference('author');
    expect(getSearchByPreference()).toBe('author');
  });

  it('survives storage being unavailable', () => {
    stubWindow(
      makeStorage({
        getItem: () => {
          throw new Error('storage disabled');
        },
        setItem: () => {
          throw new Error('storage disabled');
        },
      }),
    );

    expect(() => setSearchByPreference('author')).not.toThrow();
    expect(getSearchByPreference()).toBe(null);
  });
});

describe('per-scope searchBy memory', () => {
  beforeEach(() => {
    stubWindow(makeStorage());
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('returns an empty map when nothing is stored', () => {
    expect(getSearchByScopes()).toEqual({});
  });

  it('keeps a separate target per provider scope', () => {
    setSearchByScopePreference('audiobook:hardcover', 'series');
    setSearchByScopePreference('audiobook:openlibrary', 'author');

    expect(getSearchByScopes()).toEqual({
      'audiobook:hardcover': 'series',
      'audiobook:openlibrary': 'author',
    });
  });

  it('updates only the scope that changed', () => {
    setSearchByScopePreference('audiobook:hardcover', 'series');
    setSearchByScopePreference('direct', 'isbn');
    setSearchByScopePreference('direct', 'title');

    expect(getSearchByScopes()).toEqual({
      'audiobook:hardcover': 'series',
      direct: 'title',
    });
  });

  it('ignores corrupt or non-object stored values', () => {
    const storage = makeStorage();
    storage.setItem('shelfmark_search_by_scopes', 'not-json');

    stubWindow(storage);
    expect(getSearchByScopes()).toEqual({});

    storage.setItem('shelfmark_search_by_scopes', JSON.stringify(['series']));
    expect(getSearchByScopes()).toEqual({});
  });

  it('drops non-string entries when reading', () => {
    const storage = makeStorage();
    storage.setItem(
      'shelfmark_search_by_scopes',
      JSON.stringify({ 'audiobook:hardcover': 'series', broken: 42 }),
    );

    stubWindow(storage);
    expect(getSearchByScopes()).toEqual({ 'audiobook:hardcover': 'series' });
  });

  it('clearSearchByScopes removes the stored map', () => {
    setSearchByScopePreference('audiobook:hardcover', 'series');
    clearSearchByScopes();
    expect(getSearchByScopes()).toEqual({});
  });

  it('survives storage being unavailable', () => {
    stubWindow(
      makeStorage({
        getItem: () => {
          throw new Error('storage disabled');
        },
        setItem: () => {
          throw new Error('storage disabled');
        },
        removeItem: () => {
          throw new Error('storage disabled');
        },
      }),
    );

    expect(() => setSearchByScopePreference('direct', 'isbn')).not.toThrow();
    expect(() => clearSearchByScopes()).not.toThrow();
    expect(getSearchByScopes()).toEqual({});
  });

  it('does not rewrite storage when the stored value is unchanged', () => {
    const storage = makeStorage();
    stubWindow(storage);
    setSearchByScopePreference('direct', 'isbn');
    let writes = 0;
    const original = storage.setItem;
    storage.setItem = (key: string, value: string) => {
      writes += 1;
      original(key, value);
    };
    setSearchByScopePreference('direct', 'isbn');
    expect(writes).toBe(0);
  });

  it('removes one scope without touching the others', () => {
    setSearchByScopePreference('audiobook:hardcover', 'series');
    setSearchByScopePreference('audiobook:openlibrary', 'author');
    removeSearchByScopePreference('audiobook:hardcover');
    expect(getSearchByScopes()).toEqual({ 'audiobook:openlibrary': 'author' });
  });
});

describe('migrateLegacySearchByScope', () => {
  const base = {
    scopes: {},
    scope: 'ebook:hardcover',
    legacyTarget: 'title',
    availableTargets: ['general', 'title', 'author'],
    configLoaded: true,
    scopeConfigResolved: true,
  };

  it('migrates a valid legacy target once config and fields resolve', () => {
    expect(migrateLegacySearchByScope(base)).toEqual({ 'ebook:hardcover': 'title' });
  });

  it('waits for loaded configuration before consuming the legacy target', () => {
    expect(migrateLegacySearchByScope({ ...base, configLoaded: false })).toBeNull();
  });

  it('waits for resolved scope fields before consuming the legacy target', () => {
    expect(migrateLegacySearchByScope({ ...base, scopeConfigResolved: false })).toBeNull();
  });

  it('does not replace existing scoped choices', () => {
    expect(
      migrateLegacySearchByScope({
        ...base,
        scopes: { 'ebook:hardcover': 'author' },
      }),
    ).toBeNull();
  });

  it('skips legacy targets the resolved scope does not support', () => {
    expect(
      migrateLegacySearchByScope({ ...base, availableTargets: ['general', 'author'] }),
    ).toBeNull();
  });

  it('still migrates Direct scope choices', () => {
    expect(
      migrateLegacySearchByScope({
        ...base,
        scope: 'direct',
        availableTargets: ['general', 'isbn', 'author', 'title'],
      }),
    ).toEqual({ direct: 'title' });
  });

  it('returns null when there is no legacy target or scope', () => {
    expect(migrateLegacySearchByScope({ ...base, legacyTarget: null })).toBeNull();
    expect(migrateLegacySearchByScope({ ...base, scope: null })).toBeNull();
    expect(migrateLegacySearchByScope({ ...base, scope: '' })).toBeNull();
  });
});

describe('resolveSearchByScope', () => {
  it('uses its own scope for Direct mode', () => {
    expect(
      resolveSearchByScope({
        searchMode: 'direct',
        contentType: 'audiobook',
        combinedMode: false,
        metadataProvider: null,
      }),
    ).toBe('direct');
  });

  it('keys universal searches by content type and provider', () => {
    expect(
      resolveSearchByScope({
        searchMode: 'universal',
        contentType: 'audiobook',
        combinedMode: false,
        metadataProvider: 'hardcover',
      }),
    ).toBe('audiobook:hardcover');
    expect(
      resolveSearchByScope({
        searchMode: 'universal',
        contentType: 'ebook',
        combinedMode: false,
        metadataProvider: null,
      }),
    ).toBe('ebook:');
  });

  it('separates combined mode from single content types', () => {
    expect(
      resolveSearchByScope({
        searchMode: 'universal',
        contentType: 'ebook',
        combinedMode: true,
        metadataProvider: 'hardcover',
      }),
    ).toBe('combined:hardcover');
  });
});
