import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';

import { SettingsSidebar } from '../components/settings/SettingsSidebar';

const noop = () => undefined;

const renderSidebar = (mode: 'list' | 'sidebar', onOpenAccount?: () => void) =>
  renderToStaticMarkup(
    createElement(SettingsSidebar, {
      tabs: [],
      groups: [],
      selectedTab: null,
      onSelectTab: noop,
      mode,
      onOpenAccount,
    }),
  );

describe('SettingsSidebar account shortcut', () => {
  it('shows My Account in the mobile settings list when a handler is provided', () => {
    expect(renderSidebar('list', noop)).toContain('My Account');
  });

  it('shows My Account in the desktop sidebar when a handler is provided', () => {
    expect(renderSidebar('sidebar', noop)).toContain('My Account');
  });

  it('does not show My Account without a handler', () => {
    expect(renderSidebar('list')).not.toContain('My Account');
    expect(renderSidebar('sidebar')).not.toContain('My Account');
  });
});
