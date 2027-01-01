import type { AppConfig } from '../types';

/**
 * Whether the setup wizard should open by itself on page load.
 *
 * `settings_enabled` only says the config folder is writable. The onboarding endpoints
 * are limited to admins, so for anyone else the wizard could only show a load error.
 */
export const shouldAutoOpenOnboarding = (
  config: Pick<AppConfig, 'settings_enabled' | 'onboarding_complete'>,
  isAdmin: boolean,
): boolean => isAdmin && config.settings_enabled && !config.onboarding_complete;
