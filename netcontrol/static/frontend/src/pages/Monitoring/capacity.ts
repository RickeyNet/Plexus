import type { CapacityHostResult, CapacityRollupRow, InterfaceCapacityEstimate } from '@/api/monitoring';
import { formatChartNumber } from '@/lib/chartFormat';
import { devicePath } from '@/lib/devicePath';
import type { TimeSeriesPoint } from '@/lib/echart';

export interface CapacityMetric {
  label: string;
  /** Suffix of a value of this metric ("%"), empty for a plain count. */
  unit: string;
  /** Threshold preset; null for counts, which have no natural limit. */
  defaultThreshold: number | null;
}

export const CAPACITY_METRICS: Record<string, CapacityMetric> = {
  cpu_percent: { label: 'CPU %', unit: '%', defaultThreshold: 80 },
  memory_percent: { label: 'Memory %', unit: '%', defaultThreshold: 80 },
  route_count: { label: 'Route Count', unit: '', defaultThreshold: null },
  if_up_count: { label: 'Interfaces Up', unit: '', defaultThreshold: null },
  vpn_tunnels_up: { label: 'VPN Tunnels Up', unit: '', defaultThreshold: null },
};

/** The metric name of a `?metric=` link, or null when it names no capacity metric. */
export function parseCapacityMetric(value: string | null): string | null {
  return value && Object.hasOwn(CAPACITY_METRICS, value) ? value : null;
}

/** The history windows a trend is fitted over (`?range=`), with their labels. */
export const CAPACITY_RANGES: Record<string, string> = {
  '30d': '30 days',
  '90d': '90 days',
  '180d': '180 days',
  '365d': '365 days',
};

/** A value of `metric` with its unit: 80 -> "80%" for CPU, 1200 -> "1200" for a count. */
export function formatCapacityValue(metric: string, value: number): string {
  return `${formatChartNumber(value)}${CAPACITY_METRICS[metric]?.unit ?? ''}`;
}

/** The threshold typed into the toolbar as a number; null when blank or not a number. */
export function parseThreshold(text: string): number | null {
  const trimmed = text.trim();
  if (!trimmed) return null;
  const n = Number(trimmed);
  return Number.isFinite(n) ? n : null;
}

// Mean of the values of each day, oldest day first.
function averageByDay(samples: { day: string; value: number }[]): TimeSeriesPoint[] {
  const sums = new Map<string, { total: number; count: number }>();
  for (const { day, value } of samples) {
    const entry = sums.get(day) ?? { total: 0, count: 0 };
    entry.total += value;
    entry.count += 1;
    sums.set(day, entry);
  }
  return [...sums.entries()]
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([day, { total, count }]) => ({ time: day, value: Math.round((total / count) * 100) / 100 }));
}

/** The daily rollups of every host as one series: the per-host average of each day. */
export function fleetDailyAverage(rows: CapacityRollupRow[]): TimeSeriesPoint[] {
  return averageByDay(
    rows.flatMap((r) =>
      typeof r.val_avg === 'number' && r.period_start ? [{ day: r.period_start.slice(0, 10), value: r.val_avg }] : [],
    ),
  );
}

/** The per-host projections as one series: the average projected value of each day. */
export function fleetProjection(perHost: CapacityHostResult[]): TimeSeriesPoint[] {
  return averageByDay(perHost.flatMap((h) => h.projection.map((p) => ({ day: p.date, value: p.value }))));
}

export interface CapacityEstimate {
  /** Unique per row: the host id, or the name for a row with no host id. */
  key: string;
  /** The inventory host, null for a row that names none. */
  hostId: number | null;
  hostname: string;
  currentValue: number;
  /** null when the host reaches the threshold too far out to date. */
  daysUntil: number | null;
  date: string | null;
}

/** Hosts trending toward the threshold, soonest first (undated ones last). */
export function thresholdEstimates(perHost: CapacityHostResult[]): CapacityEstimate[] {
  return perHost
    .flatMap((h) =>
      h.threshold_eta
        ? [{
            key: h.host_id != null ? `host-${h.host_id}` : `name-${h.hostname}`,
            hostId: h.host_id ?? null,
            hostname: h.hostname,
            currentValue: h.threshold_eta.current_value,
            daysUntil: h.threshold_eta.days_until,
            date: h.threshold_eta.date,
          }]
        : [],
    )
    .sort((a, b) => (a.daysUntil ?? Infinity) - (b.daysUntil ?? Infinity) || a.hostname.localeCompare(b.hostname));
}

/**
 * Why a device is in the threshold estimates (monitoring-ux rule 2): its value
 * now against the threshold, the date its trend reaches it, and what raised
 * it: "CPU % at 72% now, under the 80% threshold; the linear trend of the last
 * 90 days reaches it on 2027-01-15, in 34 days."
 */
export function capacityReasonLine(
  metric: string,
  estimate: Pick<CapacityEstimate, 'currentValue' | 'daysUntil' | 'date'>,
  threshold: number,
  range: string,
): string {
  const label = CAPACITY_METRICS[metric]?.label ?? metric;
  const history = CAPACITY_RANGES[range] ?? range;
  const when =
    estimate.daysUntil != null && estimate.date
      ? `reaches it on ${estimate.date}, in ${estimate.daysUntil} day${estimate.daysUntil === 1 ? '' : 's'}`
      : 'reaches it in over 100 years';
  return (
    `${label} at ${formatCapacityValue(metric, estimate.currentValue)} now, under the ` +
    `${formatCapacityValue(metric, threshold)} threshold; the linear trend of the last ${history} ${when}.`
  );
}

/** The device page's Overview with the chart of `metric` for `hostId` (`?metric=`). */
export function capacityChartPath(hostId: number, metric: string): string {
  return devicePath(hostId, 'overview', { metric });
}

/** The daily utilization statistic an interface's trend is fitted over (`?if_stat=`). */
export const INTERFACE_CAPACITY_STATS: Record<string, string> = {
  p95: '95th percentile',
  avg: 'Average',
  max: 'Peak',
};

/** The interface utilization threshold preset, in percent. */
export const INTERFACE_DEFAULT_THRESHOLD = 80;

/** The statistic of a `?if_stat=` link, or null when it names none. */
export function parseInterfaceStat(value: string | null): string | null {
  return value && Object.hasOwn(INTERFACE_CAPACITY_STATS, value) ? value : null;
}

/** An interface's trend per 30 days, signed: 0.5 %/day -> "+15% / 30 days". */
export function formatInterfaceTrend(slopePerDay: number): string {
  const month = Math.round(slopePerDay * 30 * 10) / 10;
  return `${month > 0 ? '+' : ''}${formatChartNumber(month)}% / 30 days`;
}

/**
 * Why an interface is in the estimates (monitoring-ux rule 2): its trend
 * today against the threshold, how fast it climbs, when it gets there and
 * what the line was fitted over: "Utilization (95th percentile) at 60% now
 * on the trend, rising 15% / 30 days; the linear trend of the last 90 days
 * reaches the 80% threshold on 2027-01-10, in 40 days."
 */
export function interfaceCapacityReason(
  e: Pick<InterfaceCapacityEstimate, 'current_value' | 'slope_per_day' | 'reached' | 'days_until' | 'date'>,
  threshold: number,
  stat: string,
  range: string,
): string {
  const statLabel = (INTERFACE_CAPACITY_STATS[stat] ?? stat).toLowerCase();
  const history = CAPACITY_RANGES[range] ?? range;
  const now = `Utilization (${statLabel}) at ${formatChartNumber(e.current_value)}% now on the trend`;
  const pace = formatInterfaceTrend(Math.abs(e.slope_per_day)).replace('+', '');
  const motion = e.slope_per_day > 0 ? `, rising ${pace}` : e.slope_per_day < 0 ? `, falling ${pace}` : '';
  if (e.reached) {
    return `${now}${motion}: at or over the ${formatChartNumber(threshold)}% threshold already (linear trend of the last ${history}).`;
  }
  const when =
    e.days_until != null && e.date
      ? `on ${e.date}, in ${e.days_until} day${e.days_until === 1 ? '' : 's'}`
      : 'in over 100 years';
  return `${now}${motion}; the linear trend of the last ${history} reaches the ${formatChartNumber(threshold)}% threshold ${when}.`;
}
