import type { HostAlertMark } from '@/api/dashboard';

import { chartTime } from './chartLayout';
import type { ChartAnnotation } from './echart';

interface TimedSeries {
  data: readonly { time: string }[];
}

/**
 * The raise and clear times of a device's alerts as chart marks, labelled
 * with the alert's metric and severity ("Raised cpu (critical)"). An alert
 * still open has only its raise; a time that is not readable is dropped.
 */
export function alertMarks(alerts: readonly HostAlertMark[] | undefined): ChartAnnotation[] {
  const marks: ChartAnnotation[] = [];
  for (const a of alerts ?? []) {
    const what = `${a.metric || 'alert'} (${a.severity})`;
    if (a.created_at && typeof chartTime(a.created_at) === 'number') {
      marks.push({ timestamp: a.created_at, category: 'alert', title: `Raised ${what}` });
    }
    if (a.cleared_at && typeof chartTime(a.cleared_at) === 'number') {
      marks.push({ timestamp: a.cleared_at, category: 'alert', title: `Cleared ${what}` });
    }
  }
  return marks;
}

/**
 * The marks whose time lies inside what the series plot (edges kept). A mark
 * outside would stretch the time axis past the data, and a chart with no
 * samples has no span to mark.
 */
export function marksWithin(marks: readonly ChartAnnotation[], series: readonly TimedSeries[]): ChartAnnotation[] {
  let first = Infinity;
  let last = -Infinity;
  for (const s of series) {
    for (const p of s.data) {
      const t = chartTime(p.time);
      if (typeof t !== 'number') continue;
      if (t < first) first = t;
      if (t > last) last = t;
    }
  }
  if (first > last) return [];
  return marks.filter((m) => {
    const t = chartTime(m.timestamp);
    return typeof t === 'number' && t >= first && t <= last;
  });
}
