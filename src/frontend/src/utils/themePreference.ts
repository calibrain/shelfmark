import type { SelectFieldConfig } from '../types/settings';

export const THEME_PREFERENCE_KEY = 'preferred-theme';

export type ThemePreference = 'auto' | 'light' | 'sepia' | 'dark' | 'oled' | 'midnight' | 'dracula';
export type EffectiveTheme = 'light' | 'sepia' | 'dark' | 'oled' | 'midnight' | 'dracula';

export const DEFAULT_THEME_PREFERENCE: ThemePreference = 'auto';

export const THEME_PREFERENCES = [
  'auto',
  'light',
  'sepia',
  'dark',
  'oled',
  'midnight',
  'dracula',
] as const;

const THEME_BACKGROUNDS: Record<EffectiveTheme, string> = {
  light: '#f8f8f8',
  sepia: '#e8ddcc',
  dark: '#121212',
  oled: '#000000',
  midnight: '#070b1e',
  dracula: '#282a36',
};

export const THEME_FIELD: SelectFieldConfig = {
  type: 'SelectField',
  key: '_THEME',
  label: 'Theme',
  description:
    'Choose your color scheme. Sepia is a warm paper-toned light theme; True Black uses a pure-black background for minimalism; Midnight is a layered ink-navy theme that shares the Shelfmark logo accent palette; Dracula is the classic dark theme with green and purple accents.',
  value: DEFAULT_THEME_PREFERENCE,
  options: [
    { value: 'light', label: 'Light' },
    { value: 'sepia', label: 'Sepia' },
    { value: 'dark', label: 'Dark' },
    { value: 'oled', label: 'True Black' },
    { value: 'midnight', label: 'Midnight' },
    { value: 'dracula', label: 'Dracula' },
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

/** `color-scheme` only accepts light/dark; Dark, OLED, Midnight and Dracula are dark color schemes. */
export function getThemeColorScheme(theme: EffectiveTheme): 'light' | 'dark' {
  return theme === 'dark' || theme === 'oled' || theme === 'midnight' || theme === 'dracula'
    ? 'dark'
    : 'light';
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

let themeTransitionTimer: number | undefined;
let desiredEffectiveTheme: EffectiveTheme | null = null;

function shouldAnimateThemeChange(): boolean {
  try {
    return !window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  } catch {
    return true;
  }
}

function startThemeTransition(): void {
  const root = document.documentElement;
  if (themeTransitionTimer !== undefined) {
    window.clearTimeout(themeTransitionTimer);
  }
  root.classList.add('theme-transition');
  themeTransitionTimer = window.setTimeout(() => {
    root.classList.remove('theme-transition');
    themeTransitionTimer = undefined;
  }, 760);
}

type ViewTransitionDocument = Document & {
  startViewTransition?: (callback: () => void) => { finished: Promise<void> };
};

export function applyThemePreference(theme: string): EffectiveTheme {
  const effectiveTheme = resolveEffectiveTheme(
    normalizeThemePreference(theme),
    prefersDarkScheme(),
  );
  const root = document.documentElement;
  const previousTheme = root.getAttribute('data-theme');
  const baselineTheme = desiredEffectiveTheme ?? previousTheme;
  const shouldAnimate =
    baselineTheme !== null &&
    baselineTheme !== effectiveTheme &&
    !root.classList.contains('preload') &&
    shouldAnimateThemeChange();
  desiredEffectiveTheme = effectiveTheme;

  const commitTheme = () => {
    const latestTheme = desiredEffectiveTheme ?? effectiveTheme;
    root.setAttribute('data-theme', latestTheme);
    root.style.colorScheme = getThemeColorScheme(latestTheme);
    updateThemeColorMeta(latestTheme);
  };

  const viewTransitionDocument = document as ViewTransitionDocument;
  if (shouldAnimate && typeof viewTransitionDocument.startViewTransition === 'function') {
    try {
      const transition = viewTransitionDocument.startViewTransition(commitTheme);
      void transition.finished.catch(() => undefined);
      return effectiveTheme;
    } catch {
      // Fall through to the CSS color fade below.
    }
  }

  if (shouldAnimate) {
    startThemeTransition();
  }
  commitTheme();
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
