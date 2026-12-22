/** Compare with previous: a chart's period before, drawn dashed on the same time axis. */
import { useQuery } from '@tanstack/react-query';

import { formatBackendDateTime, parseBackendDate } from './datetime';
import type { TimeSeries } from './echart';
import { SERIES_COLORS } from './themeColors';
import { previousWindow } from './timeRangeMap';

/** The samples of the period before and the window they were asked for. */
export interface PreviousPeriod<T> {
  result: T;
  start: Date;
  end: Date;
  shiftMs: number;
}

export interface PreviousQuery<T> {
  data?: PreviousPeriod<T>;
  error: unknown;
}

/** The query of the period before `range`; `queryKey` is the range's own. */
export function usePreviousPeriod<T>(
  queryKey: readonly unknown[],
  range: string,
  enabled: boolean,
  readWindow: (window: Record<string, string>, signal: AbortSignal) => Promise<T>,
) {
  return useQuery<PreviousPeriod<T>>({
    queryKey: [...queryKey, 'previous'],
    queryFn: async ({ signal }) => {
      const { query, ...window } = previousWindow(range);
      return { ...window, result: await readWindow(query, signal) };
    },
    enabled,
  });
}

const hasPoints = (series: TimeSeries[]) => series.some((s) => s.data.length > 0);

/**
 * The series of a chart with those of the period before behind them, moved
 * forward by its length, and the line to write under the chart. `query.previous`
 * is absent when not comparing; nothing is added until the range itself loaded.
 */
export function compareSeries<T>(
  current: TimeSeries[],
  query: { data?: unknown; previous?: PreviousQuery<T> },
  toSeries: (result: T) => TimeSeries[],
): { series: TimeSeries[]; note: string | null } {
  const { previous } = query;
  if (!previous || query.data === undefined) return { series: current, note: null };
  if (!previous.data) {
    const note = previous.error ? 'Could not load the period before.' : 'Loading the period before…';
    return { series: current, note };
  }
  const { result, start, end, shiftMs } = previous.data;
  const when = `${formatBackendDateTime(start)} to ${formatBackendDateTime(end)}`;
  const before = toSeries(result).flatMap((s) => {
    const data = s.data.flatMap((p) => {
      const at = parseBackendDate(p.time);
      return at ? [{ time: new Date(at.getTime() + shiftMs).toISOString(), value: p.value }] : [];
    });
    if (data.length === 0) return [];
    const i = current.findIndex((c) => c.name === s.name);
    const color = current[i]?.color ?? SERIES_COLORS[(i < 0 ? current.length : i) % SERIES_COLORS.length];
    return [{ ...s, name: `${s.name} (previous)`, data, color, dashed: true, area: false, shifted: true }];
  });
  if (before.length === 0) return { series: current, note: `No samples in the period before, ${when}.` };
  const alone = hasPoints(current) ? '' : ' This time range has no samples.';
  return { series: [...current, ...before], note: `Dashed: the period before, ${when}.${alone}` };
}
