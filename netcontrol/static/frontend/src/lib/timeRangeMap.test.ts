import { describe, expect, it } from 'vitest';

import {
  DEFAULT_TIME_RANGE,
  clampPreset,
  customBounds,
  describePreset,
  describeRange,
  parseTimeRange,
  rangeQuery,
  isTimeRangePreset,
  parseStoredTimeRange,
  toDays,
  toHours,
  widerPreset,
} from './timeRangeMap';

describe('toHours', () => {
  it('maps every preset to hours', () => {
    expect(toHours('1h')).toBe(1);
    expect(toHours('6h')).toBe(6);
    expect(toHours('24h')).toBe(24);
    expect(toHours('7d')).toBe(168);
    expect(toHours('30d')).toBe(720);
    expect(toHours('90d')).toBe(2160);
    expect(toHours('365d')).toBe(8760);
  });
});

describe('toDays', () => {
  it('rounds sub-day presets up to one day', () => {
    expect(toDays('1h')).toBe(1);
    expect(toDays('6h')).toBe(1);
    expect(toDays('24h')).toBe(1);
  });
  it('maps multi-day presets', () => {
    expect(toDays('7d')).toBe(7);
    expect(toDays('30d')).toBe(30);
  });
});

describe('clampPreset', () => {
  const upTo7d = ['1h', '6h', '24h', '7d'] as const;

  it('passes allowed presets through', () => {
    expect(clampPreset('6h', upTo7d)).toBe('6h');
    expect(clampPreset('7d', upTo7d)).toBe('7d');
  });
  it('clamps down to the largest allowed preset', () => {
    expect(clampPreset('30d', upTo7d)).toBe('7d');
    expect(clampPreset('7d', ['1h', '24h'] as const)).toBe('24h');
  });
  it('picks the nearest shorter preset when the exact one is missing', () => {
    expect(clampPreset('6h', ['1h', '24h'] as const)).toBe('1h');
  });
  it('falls back to the smallest allowed preset when all are longer', () => {
    expect(clampPreset('1h', ['24h', '7d'] as const)).toBe('24h');
  });
  it('does not depend on the order of allowed', () => {
    expect(clampPreset('30d', ['7d', '1h', '24h'] as const)).toBe('7d');
  });
  it('rejects an empty allowed list', () => {
    expect(() => clampPreset('1h', [])).toThrow();
  });
});

describe('stored range parsing', () => {
  it('recognizes presets', () => {
    expect(isTimeRangePreset('24h')).toBe(true);
    expect(isTimeRangePreset('custom')).toBe(false);
    expect(isTimeRangePreset(24)).toBe(false);
  });
  it('returns a stored preset', () => {
    expect(parseStoredTimeRange('7d')).toBe('7d');
  });
  it('falls back to the default for missing or junk values', () => {
    expect(parseStoredTimeRange(null)).toBe(DEFAULT_TIME_RANGE);
    expect(parseStoredTimeRange('custom')).toBe(DEFAULT_TIME_RANGE);
    expect(parseStoredTimeRange('')).toBe(DEFAULT_TIME_RANGE);
  });
});

describe('custom dates', () => {
  const now = new Date(2026, 5, 15, 12);

  it('covers both days whole, in local time', () => {
    expect(customBounds('2026-06-01..2026-06-02', now)).toEqual({
      start: new Date(2026, 5, 1),
      end: new Date(2026, 5, 3),
    });
  });
  it('ends no later than now', () => {
    expect(customBounds('2026-06-15..2026-06-30', now)?.end).toEqual(now);
  });
  it.each([
    'banana',
    '2026-06-01',
    '2026-06-01..',
    '2026-02-30..2026-03-02',
    '2026-13-01..2026-13-02',
    '2026-06-02..2026-06-01',
    '2026-06-16..2026-06-17',
    '1999-12-31..2026-01-01',
  ])('rejects %s', (bad) => {
    expect(customBounds(bad, now)).toBeNull();
  });
  it('parses presets and valid dates from a URL, else nothing', () => {
    expect(parseTimeRange('90d')).toBe('90d');
    expect(parseTimeRange('2026-01-01..2026-01-31')).toBe('2026-01-01..2026-01-31');
    expect(parseTimeRange('2026-01-31..2026-01-01')).toBeNull();
    expect(parseTimeRange(null)).toBeNull();
  });
  it('asks a chart endpoint for the instants, a preset for its range', () => {
    expect(rangeQuery('7d')).toEqual({ range: '7d' });
    expect(rangeQuery('2026-01-01..2026-01-01')).toEqual({
      start: new Date(2026, 0, 1).toISOString(),
      end: new Date(2026, 0, 2).toISOString(),
    });
  });
  it('clamps a view that ends now to what reaches back far enough', () => {
    const d = new Date(Date.now() - 3 * 86_400_000);
    const day = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
    expect(clampPreset(`${day}..${day}`, ['1h', '24h', '7d', '30d'] as const)).toBe('7d');
    expect(clampPreset('2020-01-01..2020-01-02', ['24h', '30d'] as const)).toBe('30d');
  });
  it('is described by its dates', () => {
    expect(describeRange('2026-01-01..2026-01-31')).toBe('2026-01-01 to 2026-01-31');
  });
});

describe('describePreset', () => {
  it('reads as part of a sentence', () => {
    expect(describePreset('1h')).toBe('the last hour');
    expect(describePreset('7d')).toBe('the last 7 days');
  });
});

describe('widerPreset', () => {
  it('returns the next longer preset', () => {
    expect(widerPreset('1h')).toBe('6h');
    expect(widerPreset('7d')).toBe('30d');
  });
  it('returns null at the longest preset and for custom dates', () => {
    expect(widerPreset('365d')).toBeNull();
    expect(widerPreset('2026-01-01..2026-01-02')).toBeNull();
  });
  it('stays within the allowed presets, in any order', () => {
    expect(widerPreset('1h', ['7d', '24h'])).toBe('24h');
    expect(widerPreset('7d', ['1h', '6h', '24h', '7d'])).toBeNull();
  });
});
