import { formatChartNumber } from './chartFormat';

/** Minimum, average, maximum and 95th percentile of one chart series. */
export interface SeriesStats {
  name: string;
  count: number;
  min: number;
  avg: number;
  max: number;
  p95: number;
}

interface StatsInput {
  name: string;
  data: readonly { value: number }[];
}

/**
 * Statistics of the finite values a series plots. The 95th percentile is the
 * nearest rank: the smallest value that at least 95% of the samples do not
 * exceed. A series with no finite sample gives `null` (nothing to state).
 */
export function seriesStats(series: StatsInput): SeriesStats | null {
  const values = series.data.map((p) => p.value).filter((v) => Number.isFinite(v));
  if (!values.length) return null;
  values.sort((a, b) => a - b);
  let sum = 0;
  for (const v of values) sum += v;
  const rank = Math.max(1, Math.ceil(0.95 * values.length));
  return {
    name: series.name,
    count: values.length,
    min: values[0],
    avg: sum / values.length,
    max: values[values.length - 1],
    p95: values[rank - 1],
  };
}

/** One row per series, in chart order; a series with no samples keeps its row with `null`. */
export function chartStats(series: readonly StatsInput[]): { name: string; stats: SeriesStats | null }[] {
  return series.map((s, i) => ({ name: s.name.trim() || `Series ${i + 1}`, stats: seriesStats(s) }));
}

/** Formats a statistic like the chart's tooltip does; `format` is the chart's own value formatter. */
export function formatStat(value: number, format?: (v: number) => string): string {
  return (format ?? formatChartNumber)(value);
}
