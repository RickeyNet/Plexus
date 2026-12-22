import { describe, expect, it } from 'vitest';

import { parseSkipTypes } from './skipTypes';

describe('parseSkipTypes', () => {
  it('keeps the type numbers, sorted and once', () => {
    expect(parseSkipTypes('135, 24 24,,x 0 1001')).toEqual([24, 135]);
    expect(parseSkipTypes('')).toEqual([]);
  });
});
