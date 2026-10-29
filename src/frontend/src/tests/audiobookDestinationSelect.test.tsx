import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';

import {
  AudiobookDestinationSelect,
  resolveAudiobookDestinationDisplay,
} from '../components/AudiobookDestinationSelect';

describe('audiobook library selector', () => {
  const destinations = [
    { id: 'fiction', name: 'Fiction' },
    { id: 'language', name: 'Language learning' },
  ];
  const onChange = vi.fn();

  it('keeps the old interface when no destinations are configured', () => {
    expect(renderToStaticMarkup(<AudiobookDestinationSelect value="" onChange={onChange} />)).toBe(
      '',
    );
  });

  it('renders Default and the selected library name with DropdownList', () => {
    const defaultHtml = renderToStaticMarkup(
      <AudiobookDestinationSelect destinations={destinations} value="" onChange={onChange} />,
    );
    expect(defaultHtml).toContain('Audiobook library');
    expect(defaultHtml).toContain('Default');
    expect(defaultHtml).not.toContain('<select');

    const selectedHtml = renderToStaticMarkup(
      <AudiobookDestinationSelect
        destinations={destinations}
        value="language"
        onChange={onChange}
        layout="inline"
      />,
    );
    expect(selectedHtml).toContain('Audiobook library');
    expect(selectedHtml).toContain('Language learning');
    expect(selectedHtml).not.toContain('<select');
  });

  it('shows a removed library as unavailable with a warning even if the table is now empty', () => {
    const html = renderToStaticMarkup(
      <AudiobookDestinationSelect value="removed" onChange={onChange} />,
    );
    expect(html).toContain('Unavailable library');
    expect(html).toContain('no longer configured');
  });

  it('resolves display labels for admin request review', () => {
    expect(resolveAudiobookDestinationDisplay(undefined, [])).toBeNull();
    expect(resolveAudiobookDestinationDisplay('', destinations)).toEqual({
      label: 'Default',
      unavailable: false,
    });
    expect(resolveAudiobookDestinationDisplay('language', destinations)).toEqual({
      label: 'Language learning',
      unavailable: false,
    });
    expect(resolveAudiobookDestinationDisplay('removed', destinations)).toEqual({
      label: 'Unavailable (removed)',
      unavailable: true,
    });
  });
});
