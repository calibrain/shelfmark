const SEARCH_BY_STORAGE_KEY = 'shelfmark_search_by';
const SEARCH_BY_SCOPES_STORAGE_KEY = 'shelfmark_search_by_scopes';

/**
 * Reads the client-side default "Search By" target the user last picked.
 *
 * localStorage (not a user account/setting) so it works without any server-side
 * user management, and unlike a cookie it isn't sent on every HTTP request -
 * it's a purely browser-side UI preference.
 */
export const getSearchByPreference = (): string | null => {
  try {
    return window.localStorage.getItem(SEARCH_BY_STORAGE_KEY);
  } catch {
    // localStorage can throw when storage is disabled or the quota is exhausted
    return null;
  }
};

export const setSearchByPreference = (value: string): void => {
  try {
    if (window.localStorage.getItem(SEARCH_BY_STORAGE_KEY) === value) {
      return;
    }
    window.localStorage.setItem(SEARCH_BY_STORAGE_KEY, value);
  } catch {
    // Preference is best-effort - a failure here must not break search
  }
};

/** Search By targets remembered per provider scope (e.g. "audiobook:hardcover", "direct"). */
export type SearchByScopes = Record<string, string>;

/**
 * Reads the per-scope Search By memory so each metadata provider keeps its own target:
 * switching providers never inherits a target the new provider doesn't support (such as
 * Hardcover's Series on Open Library), while switching back restores the provider's own
 * choice. Scopes are keyed `${contentType}:${provider}`, plus `direct` for Direct mode.
 */
export const getSearchByScopes = (): SearchByScopes => {
  try {
    const raw = window.localStorage.getItem(SEARCH_BY_SCOPES_STORAGE_KEY);
    if (!raw) {
      return {};
    }
    const parsed: unknown = JSON.parse(raw);
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
      return {};
    }
    const scopes: SearchByScopes = {};
    for (const [scope, value] of Object.entries(parsed)) {
      if (typeof value === 'string' && value) {
        scopes[scope] = value;
      }
    }
    return scopes;
  } catch {
    // Storage disabled or a corrupt value: fall back to no per-scope memory.
    return {};
  }
};

export const setSearchByScopePreference = (scope: string, value: string): void => {
  try {
    const scopes = getSearchByScopes();
    if (scopes[scope] === value) {
      return;
    }
    window.localStorage.setItem(
      SEARCH_BY_SCOPES_STORAGE_KEY,
      JSON.stringify({ ...scopes, [scope]: value }),
    );
  } catch {
    // Preference is best-effort - a failure here must not break search
  }
};

/**
 * The pre-scope single-value Search By choice is migrated into the first scope whose
 * configuration and search fields have resolved. Waiting for both prevents a temporary
 * Direct loading state from claiming the legacy choice before Universal config arrives.
 */
export const migrateLegacySearchByScope = ({
  scopes,
  scope,
  legacyTarget,
  availableTargets,
  configLoaded,
  scopeConfigResolved,
}: {
  scopes: SearchByScopes;
  scope: string | null;
  legacyTarget: string | null;
  availableTargets: readonly string[];
  configLoaded: boolean;
  scopeConfigResolved: boolean;
}): SearchByScopes | null => {
  if (!configLoaded || !scopeConfigResolved || !scope || !legacyTarget) {
    return null;
  }
  if (Object.keys(scopes).length > 0 || !availableTargets.includes(legacyTarget)) {
    return null;
  }
  return { [scope]: legacyTarget };
};

export const removeSearchByScopePreference = (scope: string): void => {
  try {
    const scopes = getSearchByScopes();
    if (!(scope in scopes)) {
      return;
    }
    const next = { ...scopes };
    delete next[scope];
    window.localStorage.setItem(SEARCH_BY_SCOPES_STORAGE_KEY, JSON.stringify(next));
  } catch {
    // Preference is best-effort - a failure here must not break search
  }
};

export const clearSearchByScopes = (): void => {
  try {
    window.localStorage.removeItem(SEARCH_BY_SCOPES_STORAGE_KEY);
  } catch {
    // Preference is best-effort - a failure here must not break search
  }
};

/**
 * Scope key for the Search By memory: providers are remembered per content type (or a
 * separate `combined` namespace, since combined mode can use a different provider),
 * and Direct mode has its own `direct` scope.
 */
export const resolveSearchByScope = ({
  searchMode,
  contentType,
  combinedMode,
  metadataProvider,
}: {
  searchMode: string;
  contentType: string;
  combinedMode: boolean;
  metadataProvider: string | null;
}): string => {
  if (searchMode === 'direct') {
    return 'direct';
  }
  const namespace = combinedMode ? 'combined' : contentType;
  return `${namespace}:${metadataProvider ?? ''}`;
};
