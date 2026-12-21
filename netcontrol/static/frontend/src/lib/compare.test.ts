import { describe, expect, it } from 'vitest';

import { compareSeries } from './compare';
import type { TimeSeries } from './echart';
import { customBounds, previousWindow } from './timeRangeMap';

const HOUR = 3_600_000;

describe('previousWindow', () => {
  const now = new Date('2026-10-20T12:00:00Z');

  it.each([
    ['1h', 1],
    ['24h', 24],
    ['365d', 8760],
  ])('is as long as %s and ends where it starts', (range, hours) => {
    const { start, end, shiftMs, query } = previousWindow(range, now);
    expect(end.getTime()).toBe(now.getTime() - hours * HOUR);
    expect(end.getTime() - start.getTime()).toBe(hours * HOUR);
    expect(shiftMs).toBe(hours * HOUR);
    expect(query).toEqual({ start: start.toISOString(), end: end.toISOString() });
  });

  it.each(['2026-10-01..2026-10-07', '2026-10-14..2026-10-20'])(
    'is as long as the custom dates %s, today cut to now',
    (range) => {
      const shown = customBounds(range, now)!;
      const before = previousWindow(range, now);
      expect(before.end).toEqual(shown.start);
      expect(before.end.getTime() - before.start.getTime()).toBe(shown.end.getTime() - shown.start.getTime());
    },
  );
});

describe('compareSeries', () => {
  const current: TimeSeries[] = [
    { name: 'In', data: [{ time: '2026-10-20 11:00:00', value: 3 }], color: 'var(--info)' },
    { name: 'Out', data: [{ time: '2026-10-20 11:00:00', value: 4 }] },
  ];
  const window = {
    start: new Date('2026-10-20T10:00:00Z'),
    end: new Date('2026-10-20T11:00:00Z'),
    shiftMs: HOUR,
  };
  const run = (before: TimeSeries[], lines = current) =>
    compareSeries(lines, { data: {}, previous: { data: { ...window, result: before }, error: null } }, (r) => r);

  it('draws the period before on the same time axis, dashed in the line colour', () => {
    const { series, note } = run([
      { name: 'In', data: [{ time: '2026-10-20 10:00:00', value: 1 }] },
      { name: 'Out', data: [{ time: '2026-10-20 10:30:00', value: 2 }] },
    ]);
    expect(series.slice(0, 2)).toEqual(current);
    expect(series[2]).toEqual({
      name: 'In (previous)',
      data: [{ time: '2026-10-20T11:00:00.000Z', value: 1 }],
      color: 'var(--info)',
      dashed: true,
      area: false,
      shifted: true,
    });
    expect(series[3]).toMatchObject({ name: 'Out (previous)', color: 'var(--success)' });
    expect(series[3].data).toEqual([{ time: '2026-10-20T11:30:00.000Z', value: 2 }]);
    expect(note).toMatch(/^Dashed: the period before, /);
  });

  it.each([[[]], [[{ name: 'In', data: [] }]]])('adds no line and says so without previous samples', (before) => {
    const { series, note } = run(before);
    expect(series).toBe(current);
    expect(note).toMatch(/^No samples in the period before, /);
  });

  it('leaves out only the line that has no previous samples', () => {
    const { series } = run([
      { name: 'In', data: [] },
      { name: 'Out', data: [{ time: '2026-10-20 10:00:00', value: 2 }] },
    ]);
    expect(series.map((s) => s.name)).toEqual(['In', 'Out', 'Out (previous)']);
  });

  it('says when only the period before has samples', () => {
    const { note } = run([{ name: 'In', data: [{ time: '2026-10-20 10:00:00', value: 1 }] }], [{ name: 'In', data: [] }]);
    expect(note).toMatch(/This time range has no samples\.$/);
  });

  it('keeps the lines while the period before loads, fails or is off', () => {
    const none = () => [];
    expect(compareSeries(current, { data: {}, previous: { error: null } }, none)).toEqual({
      series: current,
      note: 'Loading the period before…',
    });
    expect(compareSeries(current, { data: {}, previous: { error: new Error('x') } }, none).note).toBe(
      'Could not load the period before.',
    );
    expect(compareSeries(current, { data: {} }, none)).toEqual({ series: current, note: null });
    expect(compareSeries(current, { previous: { error: null } }, none).note).toBeNull();
  });
});
