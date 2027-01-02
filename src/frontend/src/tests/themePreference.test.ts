import { describe, expect, it } from 'vitest';

import {
  DEFAULT_THEME_PREFERENCE,
  THEME_FIELD,
  THEME_PREFERENCES,
  getThemeBackground,
  getThemeColorScheme,
  normalizeThemePreference,
  resolveEffectiveTheme,
} from '../utils/themePreference';

describe('theme preferences', () => {
  it('exposes the two light and four dark themes plus auto in the theme field', () => {
    const themeValues = THEME_FIELD.options.map((option) => option.value);
    expect(themeValues).toEqual(['light', 'sepia', 'dark', 'oled', 'midnight', 'dracula', 'auto']);
    expect(themeValues.toSorted()).toEqual([...THEME_PREFERENCES].toSorted());
    expect(THEME_PREFERENCES).toContain(DEFAULT_THEME_PREFERENCE);
  });

  it('resolves auto from the system color scheme', () => {
    expect(resolveEffectiveTheme('auto', true)).toBe('dark');
    expect(resolveEffectiveTheme('auto', false)).toBe('light');
  });

  it('keeps explicit themes including Sepia and OLED regardless of the system scheme', () => {
    expect(resolveEffectiveTheme('light', true)).toBe('light');
    expect(resolveEffectiveTheme('sepia', true)).toBe('sepia');
    expect(resolveEffectiveTheme('dark', false)).toBe('dark');
    expect(resolveEffectiveTheme('oled', false)).toBe('oled');
    expect(resolveEffectiveTheme('oled', true)).toBe('oled');
    expect(resolveEffectiveTheme('midnight', false)).toBe('midnight');
    expect(resolveEffectiveTheme('midnight', true)).toBe('midnight');
    expect(resolveEffectiveTheme('dracula', false)).toBe('dracula');
    expect(resolveEffectiveTheme('dracula', true)).toBe('dracula');
  });

  it('maps backgrounds and color schemes for every theme', () => {
    expect(getThemeBackground('light')).toBe('#f8f8f8');
    expect(getThemeBackground('sepia')).toBe('#e8ddcc');
    expect(getThemeBackground('dark')).toBe('#121212');
    expect(getThemeBackground('oled')).toBe('#000000');
    expect(getThemeBackground('midnight')).toBe('#070b1e');
    expect(getThemeBackground('dracula')).toBe('#282a36');
    expect(getThemeColorScheme('light')).toBe('light');
    expect(getThemeColorScheme('sepia')).toBe('light');
    expect(getThemeColorScheme('dark')).toBe('dark');
    expect(getThemeColorScheme('oled')).toBe('dark');
    expect(getThemeColorScheme('midnight')).toBe('dark');
    expect(getThemeColorScheme('dracula')).toBe('dark');
  });

  it('ignores unknown stored values and falls back to defaults', () => {
    expect(normalizeThemePreference('neon')).toBe(DEFAULT_THEME_PREFERENCE);
    expect(normalizeThemePreference(null)).toBe(DEFAULT_THEME_PREFERENCE);
    expect(normalizeThemePreference('oled')).toBe('oled');
    expect(normalizeThemePreference('sepia')).toBe('sepia');
    expect(normalizeThemePreference('midnight')).toBe('midnight');
    expect(normalizeThemePreference('dracula')).toBe('dracula');
  });
});
