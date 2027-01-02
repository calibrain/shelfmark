import type { MetadataSearchField, QueryTargetOption, SearchMode, TextSearchField } from '../types';

const makeDirectField = (
  key: 'isbn' | 'author' | 'title',
  label: string,
  description: string,
): TextSearchField => ({
  key,
  label,
  type: 'TextSearchField',
  placeholder: `${label}…`,
  description,
});

const GENERAL_QUERY_TARGET: QueryTargetOption = {
  key: 'general',
  label: 'General',
  description: 'Search across all supported fields.',
  source: 'general',
};

const DIRECT_QUERY_TARGETS: QueryTargetOption[] = [
  GENERAL_QUERY_TARGET,
  {
    key: 'isbn',
    label: 'ISBN',
    description: 'Search for an exact ISBN.',
    source: 'direct-field',
    field: makeDirectField('isbn', 'ISBN', 'Search by ISBN'),
  },
  {
    key: 'author',
    label: 'Author',
    description: 'Search by author name.',
    source: 'direct-field',
    field: makeDirectField('author', 'Author', 'Search by author name'),
  },
  {
    key: 'title',
    label: 'Title',
    description: 'Search by title.',
    source: 'direct-field',
    field: makeDirectField('title', 'Title', 'Search by title'),
  },
];

const mapMetadataFieldToTarget = (field: MetadataSearchField): QueryTargetOption => ({
  key: field.key,
  label: field.label,
  description: field.description,
  source: 'provider-field',
  field,
});

export const buildQueryTargets = ({
  searchMode,
  metadataSearchFields = [],
  manualSearchAllowed = false,
}: {
  searchMode: SearchMode;
  metadataSearchFields?: MetadataSearchField[];
  manualSearchAllowed?: boolean;
}): QueryTargetOption[] => {
  if (searchMode === 'direct') {
    return DIRECT_QUERY_TARGETS;
  }

  const targets: QueryTargetOption[] = [
    GENERAL_QUERY_TARGET,
    ...metadataSearchFields.map(mapMetadataFieldToTarget),
  ];

  if (manualSearchAllowed) {
    targets.push({
      key: 'manual',
      label: 'Manual',
      description: 'Search release sources directly.',
      source: 'manual',
    });
  }

  return targets;
};

export const getDefaultQueryTargetKey = (targets: QueryTargetOption[]): string => {
  return targets[0]?.key || 'general';
};

/**
 * The "Search By" target the user is actually remembered on, ignoring transient
 * programmatic overrides such as a View Series browse or a deep link. Used to restore
 * the search context when a temporary series browse ends.
 */
export const resolveRememberedQueryTarget = ({
  targets,
  scopedTargets,
  scope,
  legacyTarget,
}: {
  targets: QueryTargetOption[];
  scopedTargets: Record<string, string>;
  scope: string | null;
  legacyTarget: string | null;
}): string => {
  const isAvailable = (key: string | null | undefined): key is string =>
    Boolean(key) && targets.some((target) => target.key === key);
  const scopedTarget = scope ? scopedTargets[scope] : undefined;
  if (scopedTarget !== undefined) {
    // Each provider scope remembers its own explicit choice; if that target disappeared
    // from the provider's fields, fall back to the default rather than revive an old one.
    return isAvailable(scopedTarget) ? scopedTarget : getDefaultQueryTargetKey(targets);
  }
  // Legacy single-value preference only applies when no per-scope choice exists yet.
  if (Object.keys(scopedTargets).length === 0 && isAvailable(legacyTarget)) {
    return legacyTarget;
  }
  return getDefaultQueryTargetKey(targets);
};

/**
 * Resolve a "Search By" key (e.g. from a URL hash) against the live targets.
 *
 * Exact match first, then case-insensitive: built-in keys are lowercase, but a
 * custom metadata provider can declare a camelCase field key.
 */
export const findQueryTarget = (
  targets: QueryTargetOption[],
  key: string | undefined,
): QueryTargetOption | undefined => {
  if (!key) {
    return undefined;
  }
  const exact = targets.find((target) => target.key === key);
  if (exact) {
    return exact;
  }
  const lowered = key.toLowerCase();
  return targets.find((target) => target.key.toLowerCase() === lowered);
};
