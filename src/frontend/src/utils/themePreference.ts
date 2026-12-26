import type { SelectFieldConfig } from '../types/settings';

export const THEME_PREFERENCE_KEY = 'preferred-theme';

export type ThemePreference = 'auto' | 'light' | 'sepia' | 'dark' | 'oled' | 'midnight';
export type EffectiveTheme = 'light' | 'sepia' | 'dark' | 'oled' | 'midnight';

export const DEFAULT_THEME_PREFERENCE: ThemePreference = 'auto';

export const THEME_PREFERENCES = ['auto', 'light', 'sepia', 'dark', 'oled', 'midnight'] as const;

const THEME_BACKGROUNDS: Record<EffectiveTheme, string> = {
  light: '#f8f8f8',
  sepia: '#f1ece3',
  dark: '#121212',
  oled: '#000000',
  midnight: '#000120',
};

export const THEME_FIELD: SelectFieldConfig = {
  type: 'SelectField',
  key: '_THEME',
  label: 'Theme',
  description:
    'Choose your color scheme. Sepia is a warm paper-toned light theme; OLED uses true black for pure-black minimalism; Midnight is a deep-navy theme with bright Hermes Agent teal accents and lavender Direct highlights.',
  value: DEFAULT_THEME_PREFERENCE,
  options: [
    { value: 'light', label: 'Light' },
    { value: 'sepia', label: 'Sepia' },
    { value: 'dark', label: 'Dark' },
    { value: 'oled', label: 'OLED (True Black)' },
    { value: 'midnight', label: 'Midnight' },
    { value: 'auto', label: 'Auto (System)' },
  ],
};

export function isThemePreference(value: unknown): value is ThemePreference {
  return typeof value === 'string' && (THEME_PREFERENCES as readonly string[]).includes(value);
}

export function normalizeThemePreference(value: unknown): ThemePreference {
  return isThemePreference(value) ? value : DEFAULT_THEME_PREFERENCE;
}

export function resolveEffectiveTheme(
  preference: ThemePreference,
  prefersDark: boolean,
): EffectiveTheme {
  if (preference === 'auto') {
    return prefersDark ? 'dark' : 'light';
  }
  return preference;
}

export function getThemeBackground(theme: EffectiveTheme): string {
  return THEME_BACKGROUNDS[theme];
}

/** `color-scheme` only accepts light/dark; Dark, OLED and Midnight are dark color schemes. */
export function getThemeColorScheme(theme: EffectiveTheme): 'light' | 'dark' {
  return theme === 'dark' || theme === 'oled' || theme === 'midnight' ? 'dark' : 'light';
}

function prefersDarkScheme(): boolean {
  try {
    return window.matchMedia('(prefers-color-scheme: dark)').matches;
  } catch {
    return false;
  }
}

function updateThemeColorMeta(theme: EffectiveTheme): void {
  try {
    const background = getThemeBackground(theme);
    const metas = document.querySelectorAll<HTMLMetaElement>('meta[name="theme-color"]');
    if (metas.length > 0) {
      metas.forEach((meta) => meta.setAttribute('content', background));
      return;
    }
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) {
      meta.setAttribute('content', background);
    }
  } catch {
    // document may be unavailable in non-browser contexts
  }
}

export function getStoredThemePreference(): ThemePreference {
  try {
    return normalizeThemePreference(localStorage.getItem(THEME_PREFERENCE_KEY));
  } catch {
    return DEFAULT_THEME_PREFERENCE;
  }
}

export function applyThemePreference(theme: string): EffectiveTheme {
  const effectiveTheme = resolveEffectiveTheme(
    normalizeThemePreference(theme),
    prefersDarkScheme(),
  );
  document.documentElement.setAttribute('data-theme', effectiveTheme);
  document.documentElement.style.colorScheme = getThemeColorScheme(effectiveTheme);
  updateThemeColorMeta(effectiveTheme);
  return effectiveTheme;
}

export function setThemePreference(theme: string): void {
  const normalizedTheme = normalizeThemePreference(theme);
  try {
    localStorage.setItem(THEME_PREFERENCE_KEY, normalizedTheme);
  } catch {
    // localStorage may be unavailable in private browsing
  }
  applyThemePreference(normalizedTheme);
}
