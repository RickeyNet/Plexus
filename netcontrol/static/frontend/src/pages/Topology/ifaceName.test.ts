import { describe, expect, it } from 'vitest';

import { normalizeIfaceName } from './helpers';

describe('normalizeIfaceName', () => {
  it.each([
    ['FortyGigabitEthernet1/0/1', 'Fo1/0/1'],
    ['HundredGigE1/0/1', 'Hu1/0/1'],
    ['HundredGigabitEthernet1/0/1', 'Hu1/0/1'],
    ['TwentyFiveGigE1/0/1', 'Twe1/0/1'],
    ['TenGigabitEthernet1/0/1', 'Te1/0/1'],
    ['GigabitEthernet1/0/1', 'Gi1/0/1'],
  ])('matches %s with %s', (long, short) => {
    expect(normalizeIfaceName(long)).toBe(normalizeIfaceName(short));
  });

  it('keeps different speeds apart', () => {
    expect(normalizeIfaceName('FortyGigabitEthernet1/0/1')).not.toBe(
      normalizeIfaceName('GigabitEthernet1/0/1'),
    );
  });
});
