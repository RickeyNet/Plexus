import { describe, expect, it } from 'vitest';

import {
  blankWatch,
  changeBadge,
  changeText,
  distanceText,
  hopsText,
  prefixLabel,
  watchesToSave,
  windowStart,
} from './routeMonitor';

const bgp = { protocol: 'BGP', next_hops: ['192.0.2.10'], distance: 20, metric: 0 };
const ospf = { protocol: 'OSPF', next_hops: ['192.0.2.20', '192.0.2.21'], distance: 110, metric: 2 };

describe('route monitor helpers', () => {
  it('formats next hops, distance and prefixes', () => {
    expect(hopsText(ospf)).toBe('192.0.2.20, 192.0.2.21');
    expect(hopsText(null)).toBe('-');
    expect(distanceText(ospf)).toBe('[110/2]');
    expect(distanceText({ ...bgp, distance: null, metric: null })).toBe('');
    expect(prefixLabel('198.51.100.0/24', '')).toBe('198.51.100.0/24');
    expect(prefixLabel('198.51.100.0/24', 'BLUE')).toBe('198.51.100.0/24 (VRF BLUE)');
  });

  it('describes a change', () => {
    expect(changeText('added', null, bgp)).toBe('added via 192.0.2.10 (BGP)');
    expect(changeText('withdrawn', bgp, null)).toBe('withdrawn (was via 192.0.2.10, BGP)');
    expect(changeText('changed', bgp, ospf)).toBe(
      'next hop 192.0.2.10 → 192.0.2.20, 192.0.2.21; protocol BGP → OSPF; distance/metric [20/0] → [110/2]',
    );
    expect(changeText('changed', bgp, { ...bgp, metric: 5 })).toBe('distance/metric [20/0] → [20/5]');
    expect(changeText('changed', bgp, bgp)).toBe('changed');
    expect(changeBadge('withdrawn')).toEqual({ label: 'Withdrawn', tone: 'badge-danger' });
    expect(changeBadge('added').label).toBe('Added');
    expect(changeBadge('changed').tone).toBe('badge-warning');
  });

  it('computes the diff window start to the minute', () => {
    const now = Date.UTC(2026, 11, 1, 12, 30, 45);
    expect(windowStart('1h', now)).toBe('2026-12-01T11:30:00Z');
    expect(windowStart('7d', now)).toBe('2026-11-24T12:30:00Z');
  });

  it('cleans the watch rows to save', () => {
    const rows = [
      { ...blankWatch(), prefix: ' 198.51.100.0/24 ', vrf: ' BLUE ', note: ' uplink ' },
      blankWatch(),
      { ...blankWatch(), prefix: 'default', expected_next_hop: '192.0.2.1' },
    ];
    expect(watchesToSave(rows)).toEqual([
      { prefix: '198.51.100.0/24', vrf: 'BLUE', expected_next_hop: '', note: 'uplink' },
      { prefix: 'default', vrf: '', expected_next_hop: '192.0.2.1', note: '' },
    ]);
  });
});
