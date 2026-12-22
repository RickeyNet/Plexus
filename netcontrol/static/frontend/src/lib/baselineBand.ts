// The learned normal band of a metric (`GET /api/baselines/{host}/{metric}/chart`)
// laid over a time chart: one shaded area per run of hours with the same
// band, each hour held to the band the deviation alert reads for it (UTC
// day of week and hour, Monday 0, as the server learns them).
import type { BaselineBand } from '@/api/baselines';
import type { ChartBand } from './echart';

const HOUR_MS = 3600_000;

/** The `bands` index of the hour holding `ms`: `day_of_week * 24 + hour` (UTC, Monday 0). */
export function bandIndex(ms: number): number {
  const d = new Date(ms);
  const dow = (d.getUTCDay() + 6) % 7;
  return dow * 24 + d.getUTCHours();
}

/**
 * The shaded areas of the band from `startMs` to `endMs`: one per UTC hour
 * that has a band, adjacent hours with the same edges merged; an hour with
 * no band leaves a gap. Empty with no band, or a span of more than `maxHours`.
 */
export function baselineBandAreas(
  bands: readonly (BaselineBand | null)[] | undefined,
  startMs: number,
  endMs: number,
  maxHours = 24 * 31,
): ChartBand[] {
  if (!bands?.length || !Number.isFinite(startMs) || !Number.isFinite(endMs) || endMs <= startMs) return [];
  const first = Math.floor(startMs / HOUR_MS) * HOUR_MS;
  if ((endMs - first) / HOUR_MS > maxHours) return [];
  const out: ChartBand[] = [];
  for (let at = first; at < endMs; at += HOUR_MS) {
    const band = bands[bandIndex(at)];
    if (!band) continue;
    const from = Math.max(at, startMs);
    const to = Math.min(at + HOUR_MS, endMs);
    const last = out[out.length - 1];
    if (last && last.end === from && last.lower === band.lower && last.upper === band.upper) {
      last.end = to;
    } else {
      out.push({ start: from, end: to, lower: band.lower, upper: band.upper });
    }
  }
  return out;
}

/** The band areas over the span of a chart's points (oldest to newest time, in ms). */
export function baselineBandForPoints(
  bands: readonly (BaselineBand | null)[] | undefined,
  times: readonly number[],
): ChartBand[] {
  const valid = times.filter(Number.isFinite);
  if (valid.length === 0) return [];
  return baselineBandAreas(bands, Math.min(...valid), Math.max(...valid));
}

/** What the shaded band is, under a chart that draws it. */
export function baselineBandCaption(sensitivity: number, ruleName: string | null | undefined): string {
  const sigma = `${sensitivity} standard deviation${sensitivity === 1 ? '' : 's'}`;
  const from = ruleName ? `the baseline rule ${ruleName}` : 'no baseline rule (the default)';
  return `Shaded: the normal range learned for each hour, ${sigma} either side of the usual value, from ${from}.`;
}
