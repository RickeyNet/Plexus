import type { IpamSnapshotConfig } from '@/api/ipam';

/** The bounds the server holds the snapshot schedule and fill alert thresholds to. */
export const SNAPSHOT_BOUNDS = {
  interval_hours: { min: 1, max: 168 },
  warning_pct: { min: 1, max: 99 },
  critical_pct: { min: 2, max: 100 },
  forecast_days: { min: 0, max: 365 },
} as const;

const LABELS: Record<keyof typeof SNAPSHOT_BOUNDS, string> = {
  interval_hours: 'The interval',
  warning_pct: 'The warning threshold',
  critical_pct: 'The critical threshold',
  forecast_days: 'The forecast window',
};

/** Why the server would refuse these values, or null when it would take them. */
export function snapshotConfigProblem(values: IpamSnapshotConfig): string | null {
  for (const key of Object.keys(SNAPSHOT_BOUNDS) as (keyof typeof SNAPSHOT_BOUNDS)[]) {
    const { min, max } = SNAPSHOT_BOUNDS[key];
    const value = values[key];
    if (!Number.isInteger(value) || value < min || value > max) {
      return `${LABELS[key]} must be a whole number from ${min} to ${max}.`;
    }
  }
  if (values.warning_pct >= values.critical_pct) {
    return 'The warning threshold must be below the critical threshold.';
  }
  return null;
}
