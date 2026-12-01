import { describe, expect, it } from 'vitest';

import type { CriticalInterfaces } from '@/api/monitoring';

import { criticalSources, missingCritical, nextManualNames } from './criticalInterfaces';

// Invented response of GET /api/monitoring/hosts/7/critical-interfaces.
const DATA: CriticalInterfaces = {
  host_id: 7,
  auto_links: true,
  interfaces: [
    { if_name: 'Te1/1/1', source: 'manual' },
    { if_name: 'Gi1/0/48', source: 'link' },
    { if_name: 'Po1', source: 'manual' },
  ],
};

describe('nextManualNames', () => {
  it('adds a name to the manual set only, once', () => {
    expect(nextManualNames(DATA, 'Gi1/0/1', true)).toEqual(['Te1/1/1', 'Po1', 'Gi1/0/1']);
    expect(nextManualNames(DATA, 'Po1', true)).toEqual(['Te1/1/1', 'Po1']);
    expect(nextManualNames(undefined, 'Gi1/0/1', true)).toEqual(['Gi1/0/1']);
  });

  it('removes a name and never sends the linked ones', () => {
    expect(nextManualNames(DATA, 'Te1/1/1', false)).toEqual(['Po1']);
    expect(nextManualNames(DATA, 'Gi1/0/48', false)).toEqual(['Te1/1/1', 'Po1']);
  });
});

describe('criticalSources / missingCritical', () => {
  it('maps names to their source', () => {
    expect(criticalSources(DATA).get('Gi1/0/48')).toBe('link');
    expect(criticalSources(undefined).size).toBe(0);
  });

  it('lists the critical names without a table row', () => {
    expect(missingCritical(DATA, ['Te1/1/1', 'Gi1/0/48'])).toEqual([{ if_name: 'Po1', source: 'manual' }]);
    expect(missingCritical(undefined, [])).toEqual([]);
  });
});
