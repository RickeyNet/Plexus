// The learned normal band laid over a time chart: each UTC hour held to the
// band of its weekday and hour, runs of equal hours merged. Invented data.
import { describe, expect, it } from 'vitest';

import type { BaselineBand } from '@/api/baselines';

import { bandIndex, baselineBandAreas, baselineBandCaption, baselineBandForPoints } from './baselineBand';

const HOUR = 3600_000;
// Monday 2026-01-05 00:00 UTC.
const MONDAY = Date.UTC(2026, 0, 5);

function band(lower: number, upper: number): BaselineBand {
  return { avg: (lower + upper) / 2, stddev: 1, lower, upper, sample_count: 200, any_day: true };
}

function week(fill: (index: number) => BaselineBand | null): (BaselineBand | null)[] {
  return Array.from({ length: 168 }, (_, i) => fill(i));
}

describe('bandIndex', () => {
  it('counts the week from Monday 00:00 UTC', () => {
    expect(bandIndex(MONDAY)).toBe(0);
    expect(bandIndex(MONDAY + 9 * HOUR + 30 * 60_000)).toBe(9);
    // Sunday 23:00 is the last hour.
    expect(bandIndex(MONDAY + 6 * 24 * HOUR + 23 * HOUR)).toBe(167);
  });
});

describe('baselineBandAreas', () => {
  it('merges hours with the same band and splits where it changes', () => {
    const bands = week((i) => (i % 24 < 12 ? band(10, 20) : band(30, 40)));
    const areas = baselineBandAreas(bands, MONDAY + 10 * HOUR + 15 * 60_000, MONDAY + 13 * HOUR);
    expect(areas).toEqual([
      { start: MONDAY + 10 * HOUR + 15 * 60_000, end: MONDAY + 12 * HOUR, lower: 10, upper: 20 },
      { start: MONDAY + 12 * HOUR, end: MONDAY + 13 * HOUR, lower: 30, upper: 40 },
    ]);
  });

  it('leaves a gap where an hour has no band', () => {
    const bands = week((i) => (i === 1 ? null : band(1, 2)));
    const areas = baselineBandAreas(bands, MONDAY, MONDAY + 3 * HOUR);
    expect(areas.map((a) => [(a.start - MONDAY) / HOUR, (a.end - MONDAY) / HOUR])).toEqual([[0, 1], [2, 3]]);
  });

  it('draws nothing with no band, an empty span or one too long', () => {
    expect(baselineBandAreas(undefined, MONDAY, MONDAY + HOUR)).toEqual([]);
    expect(baselineBandAreas(week(() => null), MONDAY, MONDAY + HOUR)).toEqual([]);
    expect(baselineBandAreas(week(() => band(1, 2)), MONDAY, MONDAY)).toEqual([]);
    expect(baselineBandAreas(week(() => band(1, 2)), MONDAY, MONDAY + 10 * HOUR, 5)).toEqual([]);
  });

  it('spans the points it is given', () => {
    const bands = week(() => band(1, 2));
    expect(baselineBandForPoints(bands, [MONDAY + 2 * HOUR, MONDAY + HOUR, NaN])).toEqual([
      { start: MONDAY + HOUR, end: MONDAY + 2 * HOUR, lower: 1, upper: 2 },
    ]);
    expect(baselineBandForPoints(bands, [])).toEqual([]);
  });
});

describe('baselineBandCaption', () => {
  it('names the width and the rule it came from', () => {
    expect(baselineBandCaption(3, 'Core CPU')).toContain('3 standard deviations either side');
    expect(baselineBandCaption(3, 'Core CPU')).toContain('the baseline rule Core CPU');
    expect(baselineBandCaption(1, null)).toContain('1 standard deviation either side');
    expect(baselineBandCaption(2, null)).toContain('no baseline rule');
  });
});
