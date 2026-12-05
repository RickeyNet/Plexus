import type { MetricSample } from '@/api/dashboard';
import { parseBackendDate } from '@/lib/datetime';

/** Metric query rows (newest first, raw samples or rollups) as chart points, oldest first. */
export function metricPoints(rows: MetricSample[]) {
  return rows.flatMap((row) => {
    const value = row.value ?? row.val_avg;
    const time = parseBackendDate(row.sampled_at ?? row.period_start)?.toISOString();
    return value != null && time ? [{ time, value }] : [];
  }).reverse();
}
