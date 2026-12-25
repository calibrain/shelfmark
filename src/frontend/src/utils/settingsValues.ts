import type { SelectOption, SettingsField, SettingsTab } from '../types/settings';

export type SettingsValues = Record<string, Record<string, unknown>>;

/**
 * What the backend puts in place of a stored PasswordField value in payloads that
 * list settings. Sent back unchanged on save it means "keep what is stored"; the
 * real value only comes from an explicit reveal request.
 */
export const SECRET_PLACEHOLDER = '********';

/** Set by the server on a table row whose secret cell is saved but was not sent. */
export const SAVED_SECRET_FLAG = '_hasSavedSecret';

type ValueBearingField = Exclude<
  SettingsField,
  { type: 'ActionButton' } | { type: 'HeadingField' } | { type: 'CustomComponentField' }
>;

function getFieldValue(field: SettingsField): unknown {
  if (
    field.type === 'ActionButton' ||
    field.type === 'HeadingField' ||
    field.type === 'CustomComponentField'
  ) {
    return undefined;
  }

  if (field.type === 'TableField') {
    return field.value ?? [];
  }

  return field.value ?? '';
}

export function getValueBearingFields(fields: SettingsField[]): ValueBearingField[] {
  const seen = new Set<string>();
  const valueFields: ValueBearingField[] = [];

  const collect = (items: SettingsField[]) => {
    items.forEach((field) => {
      if (field.type === 'CustomComponentField') {
        if (field.boundFields && field.boundFields.length > 0) {
          collect(field.boundFields);
        }
        return;
      }

      if (field.type === 'ActionButton' || field.type === 'HeadingField') {
        return;
      }

      if (seen.has(field.key)) {
        return;
      }
      seen.add(field.key);
      valueFields.push(field);
    });
  };

  collect(fields);
  return valueFields;
}

export function extractSettingsValues(tabs: SettingsTab[]): SettingsValues {
  const values: SettingsValues = {};

  tabs.forEach((tab) => {
    values[tab.name] = {};
    getValueBearingFields(tab.fields).forEach((field) => {
      values[tab.name][field.key] = getFieldValue(field);
    });
  });

  return values;
}

export function getRestartRequiredFieldKeys(
  fields: SettingsField[],
  changedValues: Record<string, unknown>,
): string[] {
  return getValueBearingFields(fields)
    .filter(
      (field) =>
        field.requiresRestart && Object.prototype.hasOwnProperty.call(changedValues, field.key),
    )
    .map((field) => field.key);
}

/** A submitted table as the server reads it back: a removed secret is blank and unflagged. */
function asSavedRows(value: unknown): unknown {
  if (!Array.isArray(value)) {
    return value;
  }

  return value.map((row: Record<string, unknown>) => {
    if (row[SAVED_SECRET_FLAG] !== true || !Object.values(row).includes(null)) {
      return row;
    }
    return Object.fromEntries(
      Object.entries(row)
        .filter(([key]) => key !== SAVED_SECRET_FLAG)
        .map(([key, cell]) => [key, cell ?? '']),
    );
  });
}

export function settingsTabMatchesSavedValues(
  tabName: string,
  tabs: SettingsTab[],
  expectedValues: Record<string, unknown>,
): boolean {
  const tab = tabs.find((entry) => entry.name === tabName);
  if (!tab) {
    return false;
  }

  let verifiedFieldCount = 0;

  for (const field of getValueBearingFields(tab.fields)) {
    if (!Object.prototype.hasOwnProperty.call(expectedValues, field.key)) {
      continue;
    }

    const expected = expectedValues[field.key];

    // Passwords are intentionally not returned by the backend, so only a removal
    // can be verified from a follow-up fetch.
    if (field.type === 'PasswordField') {
      if (expected === null) {
        if (field.hasValue !== false) {
          return false;
        }
        verifiedFieldCount += 1;
      }
      continue;
    }

    verifiedFieldCount += 1;
    const submitted = field.type === 'TableField' ? asSavedRows(expected) : expected;
    if (JSON.stringify(getFieldValue(field)) !== JSON.stringify(submitted)) {
      return false;
    }
  }

  return verifiedFieldCount > 0;
}

export function cloneSettingsValues(values: SettingsValues): SettingsValues {
  return structuredClone(values);
}

function toComparableSelectValue(value: unknown): string | undefined {
  if (typeof value === 'string') {
    return value;
  }
  if (typeof value === 'number' || typeof value === 'boolean') {
    return String(value);
  }
  return undefined;
}

function getFilteredSelectOptions(
  options: SelectOption[],
  filterValue: string | undefined,
): SelectOption[] {
  if (!filterValue) {
    return options.filter((option) => !option.childOf);
  }

  return options.filter((option) => !option.childOf || option.childOf === filterValue);
}

export function normalizeDependentSelectValues(
  fields: SettingsField[],
  values: Record<string, unknown>,
): Record<string, unknown> {
  const valueFields = getValueBearingFields(fields);
  let nextValues = values;
  let changed = false;

  do {
    changed = false;

    for (const field of valueFields) {
      if (field.type !== 'SelectField' || !field.filterByField) {
        continue;
      }

      const currentValue = toComparableSelectValue(nextValues[field.key]);
      if (!currentValue) {
        continue;
      }

      const filterValue = toComparableSelectValue(nextValues[field.filterByField]);
      const filteredOptions = getFilteredSelectOptions(field.options, filterValue);
      const isCurrentValueValid = filteredOptions.some((option) => option.value === currentValue);

      if (!isCurrentValueValid) {
        if (nextValues === values) {
          nextValues = { ...values };
        }
        nextValues[field.key] = '';
        changed = true;
      }
    }
  } while (changed);

  return nextValues;
}

export function mergeFetchedSettingsWithDirtyValues(
  fetchedValues: SettingsValues,
  currentValues: SettingsValues,
  originalValues: SettingsValues,
): SettingsValues {
  const mergedValues: SettingsValues = {};

  for (const [tabName, fetchedTabValues] of Object.entries(fetchedValues)) {
    mergedValues[tabName] = { ...fetchedTabValues };
    const currentTabValues = currentValues[tabName] ?? {};
    const originalTabValues = originalValues[tabName] ?? {};

    for (const [key, currentValue] of Object.entries(currentTabValues)) {
      if (!(key in fetchedTabValues)) {
        continue;
      }

      const originalValue = originalTabValues[key];
      if (JSON.stringify(currentValue) !== JSON.stringify(originalValue)) {
        mergedValues[tabName][key] = currentValue;
      }
    }
  }

  return mergedValues;
}

function getStringValue(value: unknown, fallback = ''): string {
  return typeof value === 'string' ? value : fallback;
}

function getStringArrayValue(value: unknown): string[] {
  return Array.isArray(value) && value.every((entry) => typeof entry === 'string') ? value : [];
}

function getBooleanValue(value: unknown, fallback = false): boolean {
  return typeof value === 'boolean' ? value : fallback;
}

export function getNextOidcScopes(
  tabValues: Record<string, unknown>,
  changedKey: string,
  changedValue: unknown,
): string[] | null {
  const currentScopes = getStringArrayValue(tabValues['OIDC_SCOPES']);
  const groupClaim = getStringValue(tabValues['OIDC_GROUP_CLAIM'], 'groups');
  const nextUseAdmin =
    changedKey === 'OIDC_USE_ADMIN_GROUP'
      ? changedValue
      : getBooleanValue(tabValues['OIDC_USE_ADMIN_GROUP']);
  const nextRequestScope =
    changedKey === 'OIDC_REQUEST_GROUP_SCOPE'
      ? changedValue
      : getBooleanValue(tabValues['OIDC_REQUEST_GROUP_SCOPE'], true);

  if (
    (changedKey === 'OIDC_USE_ADMIN_GROUP' || changedKey === 'OIDC_REQUEST_GROUP_SCOPE') &&
    typeof changedValue === 'boolean'
  ) {
    if (nextUseAdmin === true && nextRequestScope === true) {
      return groupClaim && !currentScopes.includes(groupClaim)
        ? [...currentScopes, groupClaim]
        : null;
    }
    return groupClaim && currentScopes.includes(groupClaim)
      ? currentScopes.filter((s) => s !== groupClaim)
      : null;
  }

  if (changedKey === 'OIDC_GROUP_CLAIM' && typeof changedValue === 'string') {
    if (nextUseAdmin !== true || nextRequestScope !== true) {
      return null;
    }
    const newScopes = currentScopes.filter((s) => s !== groupClaim);
    if (changedValue && !newScopes.includes(changedValue)) {
      newScopes.push(changedValue);
    }
    return newScopes;
  }

  return null;
}
