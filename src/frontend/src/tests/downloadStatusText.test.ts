import { describe, expect, it } from 'vitest';

import { activeStatusText } from '../utils/downloadStatusText';

describe('activeStatusText', () => {
  it('uses the backend status detail when present', () => {
    expect(activeStatusText('  Finding download source  ', 'Preparing')).toBe(
      'Finding download source',
    );
  });

  it('falls back when the status detail is empty or missing', () => {
    expect(activeStatusText('', 'Preparing')).toBe('Preparing');
    expect(activeStatusText('   ', 'Preparing')).toBe('Preparing');
    expect(activeStatusText(undefined, 'Preparing')).toBe('Preparing');
  });
});
