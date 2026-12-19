/** The traffic trend of each interface row, read from the samples the tab already holds: no request per row. */
import type { InterfaceTimeSeriesEntry } from '@/api/deviceDetail';

/** Points needed to draw a trend; fewer reads as missing history. */
export const MIN_TREND_POINTS = 2;
/** The most points one row keeps: a long range is thinned, so a row stays light. */
export const MAX_TREND_POINTS = 48;

/** One interface's traffic over the range: in plus out, in bit/s, oldest first. */
export type InterfaceTrend = number[];

/** A gap is a wait this many times longer than the usual spacing of the samples. */
export const GAP_FACTOR = 3;

/** Thin to MAX_TREND_POINTS, keeping each gap marker (NaN) so a thinned line still breaks where polling did. */
function thin(values: number[]): number[] {
  if (values.length <= MAX_TREND_POINTS) return values;
  const step = (values.length - 1) / (MAX_TREND_POINTS - 1);
  const out = Array.from({ length: MAX_TREND_POINTS }, (_, n) => values[Math.round(n * step)]);
  values.forEach((v, i) => {
    if (Number.isNaN(v)) out[Math.min(MAX_TREND_POINTS - 2, Math.max(1, Math.round(i / step)))] = NaN;
  });
  return out;
}

/** Values oldest first, with a NaN marker wherever the wait between two samples is far above the usual one. */
function withGaps(points: { t: number; v: number }[]): number[] {
  const deltas = points.slice(1).map((p, n) => p.t - points[n].t).sort((a, b) => a - b);
  const usual = deltas[Math.floor(deltas.length / 2)];
  const out: number[] = [];
  points.forEach((p, n) => {
    if (n > 0 && usual > 0 && p.t - points[n - 1].t > usual * GAP_FACTOR) out.push(NaN);
    out.push(p.v);
  });
  return out;
}

/**
 * Group the samples by interface in one pass. A sample with no rate at all (the
 * poll did not read one) is skipped, not drawn as zero; an interface with fewer
 * than two readings has no entry. A long wait between samples is a NaN marker
 * in the trend, so the line breaks there instead of bridging the missing time.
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
    out.set(ifIndex, thin(withGaps(points)));
  }
  return out;
}

/** The largest reading across all trends: one scale for every row, so a quiet interface looks quiet. */
export function trendScale(trends: Iterable<InterfaceTrend>): number {
  let max = 0;
  for (const t of trends) for (const v of t) if (v > max) max = v;
  return max;
}

/** The readings of a trend, gap markers left out. */
export function trendReadings(values: InterfaceTrend): number[] {
  return values.filter((v) => !Number.isNaN(v));
}

/**
 * The polylines (`x,y` pairs) of a trend in a `width` by `height` box, one per run
 * between gaps. The scale starts at zero and tops out at `max` (default: this
 * trend's own peak); zero traffic sits on the bottom edge.
 */
export function trendSegments(values: InterfaceTrend, width: number, height: number, max?: number): string[] {
  const top = max ?? Math.max(0, ...trendReadings(values));
  const pad = 2;
  const last = Math.max(1, values.length - 1);
  const segments: string[] = [];
  let run: string[] = [];
  const flush = () => {
    if (run.length === 1) run.push(run[0]); // a lone reading draws as a dot
    if (run.length) segments.push(run.join(' '));
    run = [];
  };
  values.forEach((v, n) => {
    if (Number.isNaN(v)) return flush();
    const x = (n / last) * width;
    const y = top <= 0 ? height - pad : height - pad - (Math.min(v, top) / top) * (height - 2 * pad);
    run.push(`${x.toFixed(1)},${y.toFixed(1)}`);
  });
  flush();
  return segments;
}
