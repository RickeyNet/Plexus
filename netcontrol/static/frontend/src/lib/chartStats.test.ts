// Per-series statistics shown under a chart: known samples, an empty series, bad values.
import { describe, expect, it } from 'vitest';

import { chartStats, formatStat, seriesStats } from './chartStats';

const pts = (...v: number[]) => v.map((value, i) => ({ time: `2026-01-01T00:0${i}:00Z`, value }));

describe('seriesStats', () => {
  it('gives min, average, max and nearest-rank 95th percentile of known samples', () => {
    const values = Array.from({ length: 20 }, (_, i) => i + 1); // 1..20
    const s = seriesStats({ name: 'x', data: pts(...values.reverse()) });
    expect(s).toMatchObject({ count: 20, min: 1, max: 20, avg: 10.5, p95: 19 });
  });

  it('handles a single sample', () => {
    expect(seriesStats({ name: 'x', data: pts(7) })).toMatchObject({ min: 7, avg: 7, max: 7, p95: 7 });
  });

  it('returns null for an empty series and for one with only non-finite values', () => {
    expect(seriesStats({ name: 'x', data: [] })).toBeNull();
    expect(seriesStats({ name: 'x', data: pts(NaN, Infinity) })).toBeNull();
  });

  it('skips non-finite samples and counts a real zero', () => {
    expect(seriesStats({ name: 'x', data: pts(0, NaN, 4) })).toMatchObject({ count: 2, min: 0, avg: 2, max: 4 });
  });
});

describe('chartStats', () => {
  it('keeps one row per series, naming blanks and leaving an empty one null', () => {
    const rows = chartStats([{ name: 'a', data: pts(1, 3) }, { name: ' ', data: [] }]);
    expect(rows.map((r) => r.name)).toEqual(['a', 'Series 2']);
    expect(rows[0].stats?.avg).toBe(2);
    expect(rows[1].stats).toBeNull();
  });
});

describe('formatStat', () => {
  it('uses the chart formatter when given', () => {
    expect(formatStat(5, (v) => `${v} GB`)).toBe('5 GB');
  });
});
