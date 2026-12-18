import { describe, expect, it } from 'vitest';

import type { HostAlertMark } from '@/api/dashboard';

import { alertMarks, marksWithin } from './alertMarks';

const alert = (over: Partial<HostAlertMark>): HostAlertMark => ({
  id: 1,
  metric: 'cpu',
  severity: 'critical',
  message: 'cpu high',
  created_at: '2026-01-02 10:00:00',
  cleared_at: null,
  ...over,
});

describe('alertMarks', () => {
  it('marks the raise of an open alert and the raise and clear of a cleared one', () => {
    const marks = alertMarks([alert({}), alert({ id: 2, metric: 'memory', cleared_at: '2026-01-02 11:00:00' })]);
    expect(marks.map((m) => [m.timestamp, m.title])).toEqual([
      ['2026-01-02 10:00:00', 'Raised cpu (critical)'],
      ['2026-01-02 10:00:00', 'Raised memory (critical)'],
      ['2026-01-02 11:00:00', 'Cleared memory (critical)'],
    ]);
    expect(marks.every((m) => m.category === 'alert')).toBe(true);
  });

  it('drops times that cannot be read and gives nothing without a feed', () => {
    expect(alertMarks([alert({ created_at: 'soon' })])).toEqual([]);
    expect(alertMarks(undefined)).toEqual([]);
  });
});

describe('marksWithin', () => {
  const series = [
    {
      data: [
        { time: '2026-01-02 08:00:00', value: 1 },
        { time: '2026-01-02 12:00:00', value: 2 },
      ],
    },
  ];
  const at = (timestamp: string) => ({ timestamp, category: 'alert' });

  it('keeps marks on the edges and drops those outside the plotted span', () => {
    const kept = marksWithin(
      [at('2026-01-02 08:00:00'), at('2026-01-02 12:00:00'), at('2026-01-02 07:59:59'), at('2026-01-02 12:00:01')],
      series,
    );
    expect(kept.map((m) => m.timestamp)).toEqual(['2026-01-02 08:00:00', '2026-01-02 12:00:00']);
  });

  it('reads times without a zone as UTC, like the samples', () => {
    expect(marksWithin([at('2026-01-02T10:00:00Z')], series)).toHaveLength(1);
  });

  it('marks nothing on a chart with no samples', () => {
    expect(marksWithin([at('2026-01-02 10:00:00')], [{ data: [] }])).toEqual([]);
  });
});
