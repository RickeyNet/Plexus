import { describe, expect, it } from 'vitest';

import type { InterfaceTimeSeriesEntry } from '@/api/deviceDetail';

import { interfaceTrends, MAX_TREND_POINTS, trendPath } from './interfaceTrend';

const row = (over: Partial<InterfaceTimeSeriesEntry>): InterfaceTimeSeriesEntry => ({
  if_index: 1,
  sampled_at: '2026-01-01T00:00:00Z',
  in_rate_bps: 0,
  out_rate_bps: 0,
  ...over,
});

describe('interfaceTrends', () => {
  it('sums in and out per interface, oldest first, from one pass', () => {
    const t = interfaceTrends([
      row({ if_index: 1, sampled_at: '2026-01-01T02:00:00Z', in_rate_bps: 30, out_rate_bps: 3 }),
      row({ if_index: 1, sampled_at: '2026-01-01T01:00:00Z', in_rate_bps: 10, out_rate_bps: 1 }),
      row({ if_index: 2, sampled_at: '2026-01-01T01:00:00Z', in_rate_bps: 5 }),
      row({ if_index: 2, sampled_at: '2026-01-01T02:00:00Z', in_rate_bps: 6 }),
    ]);
    expect(t.get(1)).toEqual([11, 33]);
    expect(t.get(2)).toEqual([5, 6]);
  });

  it('has no trend for an interface with fewer than two readings or no history', () => {
    const t = interfaceTrends([
      row({ if_index: 1 }),
      row({ if_index: 3, in_rate_bps: null, out_rate_bps: null }),
      row({ if_index: 3, in_rate_bps: null, out_rate_bps: null, sampled_at: '2026-01-01T01:00:00Z' }),
    ]);
    expect(t.has(1)).toBe(false);
    expect(t.has(3)).toBe(false);
    expect(t.has(9)).toBe(false);
    expect(interfaceTrends([]).size).toBe(0);
  });

  it('skips unread samples rather than drawing them as zero', () => {
    const t = interfaceTrends([
      row({ in_rate_bps: 4, sampled_at: '2026-01-01T01:00:00Z' }),
      row({ in_rate_bps: null, out_rate_bps: null, sampled_at: '2026-01-01T02:00:00Z' }),
      row({ in_rate_bps: 8, sampled_at: '2026-01-01T03:00:00Z' }),
    ]);
    expect(t.get(1)).toEqual([4, 8]);
  });

  it('thins a long range to a bounded number of points, keeping both ends', () => {
    const rows = Array.from({ length: 500 }, (_, n) => row({ in_rate_bps: n, sampled_at: new Date(Date.UTC(2026, 0, 1, 0, n)).toISOString() }));
    const v = interfaceTrends(rows).get(1)!;
    expect(v).toHaveLength(MAX_TREND_POINTS);
    expect(v[0]).toBe(0);
    expect(v[v.length - 1]).toBe(499);
  });
});

describe('trendPath', () => {
  it('draws flat traffic as a middle line and a rise from bottom to top', () => {
    expect(trendPath([5, 5], 80, 20)).toBe('0.0,10.0 80.0,10.0');
    expect(trendPath([0, 10], 80, 20)).toBe('0.0,18.0 80.0,2.0');
  });
});
