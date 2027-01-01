import { describe, it, expect } from 'vitest';

import { shouldAutoOpenOnboarding } from '../utils/onboarding';

const unfinished = { settings_enabled: true, onboarding_complete: false };

describe('shouldAutoOpenOnboarding', () => {
  it('opens for an admin while setup is unfinished', () => {
    expect(shouldAutoOpenOnboarding(unfinished, true)).toBe(true);
  });

  it('stays closed for a user who is not an admin', () => {
    expect(shouldAutoOpenOnboarding(unfinished, false)).toBe(false);
  });

  it('stays closed once setup is finished or skipped', () => {
    expect(shouldAutoOpenOnboarding({ ...unfinished, onboarding_complete: true }, true)).toBe(
      false,
    );
  });

  it('stays closed when settings cannot be saved', () => {
    expect(shouldAutoOpenOnboarding({ ...unfinished, settings_enabled: false }, true)).toBe(false);
  });
});
