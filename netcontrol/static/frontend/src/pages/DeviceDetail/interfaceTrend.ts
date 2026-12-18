/** The traffic trend of each interface row, read from the samples the tab already holds: no request per row. */
import type { InterfaceTimeSeriesEntry } from '@/api/deviceDetail';

/** Points needed to draw a trend; fewer reads as missing history. */
export const MIN_TREND_POINTS = 2;
/** The most points one row keeps: a long range is thinned, so a row stays light. */
export const MAX_TREND_POINTS = 48;

/** One interface's traffic over the range: in plus out, in bit/s, oldest first. */
export type InterfaceTrend = number[];

function thin(values: number[]): number[] {
  if (values.length <= MAX_TREND_POINTS) return values;
  const step = (values.length - 1) / (MAX_TREND_POINTS - 1);
  return Array.from({ length: MAX_TREND_POINTS }, (_, n) => values[Math.round(n * step)]);
}

/**
 * Group the samples by interface in one pass. A sample with no rate at all (the
 * poll did not read one) is skipped, not drawn as zero; an interface with fewer
 * than two readings has no entry.
 */
export function interfaceTrends(rows: InterfaceTimeSeriesEntry[]): Map<number, InterfaceTrend> {
  const sorted = new Map<number, { t: number; v: number }[]>();
  for (const r of rows) {
    if (r.in_rate_bps == null && r.out_rate_bps == null) continue;
    const v = (r.in_rate_bps ?? 0) + (r.out_rate_bps ?? 0);
    if (!Number.isFinite(v)) continue;
    const t = Date.parse(r.sampled_at);
    const list = sorted.get(r.if_index);
    const point = { t: Number.isNaN(t) ? 0 : t, v };
    if (list) list.push(point);
    else sorted.set(r.if_index, [point]);
  }
  const out = new Map<number, InterfaceTrend>();
  for (const [ifIndex, points] of sorted) {
    if (points.length < MIN_TREND_POINTS) continue;
    points.sort((a, b) => a.t - b.t);
    out.set(ifIndex, thin(points.map((p) => p.v)));
  }
  return out;
}

/** The polyline points (`x,y` pairs) of a trend in a `width` by `height` box; flat traffic draws a mid line. */
export function trendPath(values: InterfaceTrend, width: number, height: number): string {
  const max = Math.max(...values);
  const min = Math.min(...values);
  const span = max - min;
  const pad = 2;
  return values
    .map((v, n) => {
      const x = (n / (values.length - 1)) * width;
      const y = span === 0 ? height / 2 : height - pad - ((v - min) / span) * (height - 2 * pad);
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    })
    .join(' ');
}
