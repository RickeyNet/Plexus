// The subnet drill-down's address history and utilization trend: labels,
// sentences and chart points (pure, so they are tested without rendering).
import type {
  IpamAllocation,
  IpamIpHistoryEntry,
  IpamSnapshotConfig,
  IpamSubnetFillAlert,
  IpamSubnetForecast,
  IpamUtilizationSnapshot,
} from '@/api/ipam';
import { formatBackendDate, formatBackendDateTime, toDate } from '@/lib/datetime';
import type { TimeSeriesPoint } from '@/lib/echart';
import { formatCount } from '@/lib/formatCount';

const SOURCE_LABELS: Record<string, string> = {
  host: 'Inventory host',
  ipam_allocation: 'Local allocation',
};

/** Who recorded a holder: "Inventory host", "Local allocation", else the raw type. */
export function historySourceLabel(sourceType: string): string {
  return SOURCE_LABELS[sourceType] ?? (sourceType || 'Unknown');
}

/** "Current" while the address is held, "Ended" once it was released. */
export function historyStatus(entry: Pick<IpamIpHistoryEntry, 'ended_at'>): 'Current' | 'Ended' {
  return entry.ended_at ? 'Ended' : 'Current';
}

/** The VRF an address row's history is read under: its own, else the drill-down's. */
export function historyVrf(item: Pick<IpamAllocation, 'vrf_name'>, subnetVrf: string): string {
  return item.vrf_name ?? subnetVrf;
}

/** A VRF for a heading: "VRF blue", or "No VRF" for ''. */
export function vrfLabel(vrf: string): string {
  return vrf ? `VRF ${vrf}` : 'No VRF';
}

/** The answer of "Who held it at" as a sentence. */
export function ownerAtText(owner: IpamIpHistoryEntry | null): string {
  if (!owner) return 'Nobody held it then.';
  const who = owner.hostname || 'A holder with no name';
  const until = owner.ended_at ? `until ${formatBackendDateTime(owner.ended_at)}` : 'and still holds it';
  return `${who} (${historySourceLabel(owner.source_type)}), from ${formatBackendDateTime(owner.started_at)} ${until}.`;
}

const oneDecimal = (value: number) => Math.round(value * 10) / 10;

/**
 * A snapshot's in-use percent: its used addresses (hosts, allocations and
 * addresses seen live) of the usable ones, the figure the subnet list, the
 * forecast and the fill alerts use. Computed for a row without it.
 */
export function snapshotInUsePct(snap: IpamUtilizationSnapshot): number {
  if (typeof snap.in_use_pct === 'number') return snap.in_use_pct;
  return snap.total > 0 ? Math.min(100, (snap.used * 100) / snap.total) : 0;
}

/**
 * Snapshots (the API lists them newest first) as chart points of the
 * in-use percent, oldest first, the time as UTC ISO-8601 (stored times
 * have no zone and are UTC) and the percent to one decimal. A snapshot
 * without a readable time is left out.
 */
export function utilizationPoints(snapshots: IpamUtilizationSnapshot[]): TimeSeriesPoint[] {
  const points: TimeSeriesPoint[] = [];
  for (const snap of snapshots) {
    const at = toDate(snap.captured_at);
    if (!at) continue;
    points.push({ time: at.toISOString(), value: oneDecimal(snapshotInUsePct(snap)) });
  }
  return points.sort((a, b) => a.time.localeCompare(b.time));
}

/** A snapshot's counts: "11.8% in use · 30 used, 2 reserved, 0 pending, 222 free of 254". */
export function snapshotSummary(snap: IpamUtilizationSnapshot): string {
  return (
    `${oneDecimal(snapshotInUsePct(snap))}% in use · ${formatCount(snap.used)} used, ` +
    `${formatCount(snap.reserved)} reserved, ${formatCount(snap.pending)} pending, ` +
    `${formatCount(snap.free)} free of ${formatCount(snap.total)}`
  );
}

/** "about 12 days", "within a day". */
function daysText(days: number): string {
  if (days < 1) return 'within a day';
  const whole = Math.round(days);
  return `in about ${formatCount(whole)} ${whole === 1 ? 'day' : 'days'}`;
}

/** The forecast as a sentence (`null`: too little snapshot history in the window). */
export function forecastText(forecast: IpamSubnetForecast | null | undefined, lookbackDays = 30): string {
  if (!forecast) return `No forecast yet: it needs two weeks of snapshots in the last ${lookbackDays} days.`;
  const target = `${oneDecimal(forecast.target_pct)}%`;
  if (forecast.reached) return `At or above ${target} now.`;
  if (forecast.days_to_target === null) {
    return forecast.slope_pct_per_day > 0
      ? 'Not filling: use is no higher than a week ago.'
      : `Not filling: use is flat or falling over the last ${forecast.lookback_days} days.`;
  }
  const when = forecast.projected_at ? ` (${formatBackendDate(forecast.projected_at)})` : '';
  return (
    `Reaches ${target} ${daysText(forecast.days_to_target)}${when}, ` +
    `from ${formatCount(forecast.points)} snapshots over ${forecast.lookback_days} days.`
  );
}

/** An open fill alert: "Critical since …: 93.1% in use." or the forecast it warns of. */
export function fillAlertText(alert: IpamSubnetFillAlert): string {
  const level = alert.level === 'critical' ? 'Critical' : 'Warning';
  const since = alert.since ? ` since ${formatBackendDateTime(alert.since)}` : '';
  const why =
    alert.reason === 'forecast' && alert.days_to_target !== null
      ? `, forecast to fill ${daysText(alert.days_to_target)}`
      : '';
  return `${level} fill alert${since}: ${oneDecimal(alert.in_use_pct)}% in use${why}.`;
}

/** How snapshots are taken: "Plexus takes one every 24 hours." */
export function snapshotScheduleText(config: Pick<IpamSnapshotConfig, 'enabled' | 'interval_hours'> | undefined): string {
  if (!config) return '';
  if (!config.enabled) return 'Scheduled snapshots are off.';
  const hours = config.interval_hours;
  return `Plexus takes one every ${hours === 1 ? 'hour' : `${formatCount(hours)} hours`}.`;
}
