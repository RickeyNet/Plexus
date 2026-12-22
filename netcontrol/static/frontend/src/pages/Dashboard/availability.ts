import type { DeviceHealth } from '@/api/dashboard';
import type { AvailabilityHost } from '@/api/monitoring';
import { parseBackendDate } from '@/lib/datetime';

import { classifyDeviceHealth, countNoun, formatUptime } from './helpers';

// What the Availability panel lists. The rows come from the dashboard's own
// device list (every device whose last poll failed, the set the Overall
// Health donut counts as down), with what the server adds for a host it
// reports down: since when, and the down host it is behind. Pure, so it is
// unit tested (availability.test.ts).

/**
 * `down`: reported down and the cause of its outage. `unreachable`: reported
 * down behind another down host. `failing`: the last poll failed and the
 * host is not reported down yet (Settings > Monitoring sets how many failed
 * polls in a row report it).
 */
export type DownKind = 'down' | 'failing' | 'unreachable';

export interface DownDevice {
  device: DeviceHealth;
  kind: DownKind;
  /** Seconds since the outage began; null when the server gave no start. */
  downSeconds: number | null;
  /** For `unreachable`: the down hosts it is behind (may be empty for a scoped user). */
  behind: string[];
  /** For `down`: how many listed devices are unreachable behind it. */
  dependents: number;
}

/** Root causes first: they are what to fix. */
const KIND_ORDER: Record<DownKind, number> = { down: 0, failing: 1, unreachable: 2 };

/** Shortest first; a row with no start time after those with one. */
function bySeconds(a: number | null, b: number | null): number {
  if (a == null || b == null) return a == null ? (b == null ? 0 : 1) : -1;
  return a - b;
}

/** The name the server uses for a host in `unreachable_behind`. */
function behindKey(d: DeviceHealth): string {
  return d.hostname || d.ip_address || '';
}

/** Display name of a device: hostname, else address, else "Device <id>". */
export function deviceName(d: DeviceHealth): string {
  return d.hostname || d.ip_address || `Device ${d.host_id ?? '?'}`;
}

/**
 * The devices that are down now: root causes, then devices whose last poll
 * failed, then devices behind a root cause; the newest outage first within
 * each, then by name.
 */
export function downDevices(devices: readonly DeviceHealth[], nowMs: number = Date.now()): DownDevice[] {
  const rows: DownDevice[] = [];
  for (const device of devices) {
    if (classifyDeviceHealth(device) !== 'down') continue;
    const kind: DownKind = device.reachability === 'down' || device.reachability === 'unreachable' ? device.reachability : 'failing';
    const since = kind === 'failing' ? null : parseBackendDate(device.down_since);
    rows.push({
      device,
      kind,
      downSeconds: since ? Math.max(0, Math.floor((nowMs - since.getTime()) / 1000)) : null,
      behind: kind === 'unreachable' ? (device.unreachable_behind ?? []) : [],
      dependents: 0,
    });
  }
  const behindCount = new Map<string, number>();
  for (const row of rows) {
    for (const name of row.behind) behindCount.set(name, (behindCount.get(name) ?? 0) + 1);
  }
  for (const row of rows) {
    if (row.kind === 'down') row.dependents = behindCount.get(behindKey(row.device)) ?? 0;
  }
  return rows.sort(
    (a, b) =>
      KIND_ORDER[a.kind] - KIND_ORDER[b.kind] ||
      bySeconds(a.downSeconds, b.downSeconds) ||
      deviceName(a.device).localeCompare(deviceName(b.device)),
  );
}

/** The line beside a down device: what is wrong and for how long. */
export function describeDownDevice(row: DownDevice): string {
  const duration = row.downSeconds == null ? '' : ` for ${formatUptime(row.downSeconds)}`;
  if (row.kind === 'failing') return 'Last poll failed';
  if (row.kind === 'unreachable') {
    return `${row.behind.length ? `Unreachable behind ${row.behind.join(', ')}` : 'Unreachable'}${duration}`;
  }
  const behind = row.dependents ? `; ${countNoun(row.dependents, 'device', 'devices')} behind it` : '';
  return `Down${duration}${behind}`;
}

/**
 * The down devices as names for one summary line (the Needs attention
 * banner): a root cause carries the number of devices behind it, and those
 * devices are not named themselves.
 */
export function downDeviceSummaryItems(rows: readonly DownDevice[]): string[] {
  return downDeviceSummaryRows(rows).map((r) => r.text);
}

/** downDeviceSummaryItems with the row each name stands for, so a caller can link it and say why. */
export function downDeviceSummaryRows(rows: readonly DownDevice[]): { row: DownDevice; text: string }[] {
  const roots = new Set(rows.filter((r) => r.kind === 'down').map((r) => behindKey(r.device)));
  roots.delete('');
  const items: { row: DownDevice; text: string }[] = [];
  for (const row of rows) {
    if (row.kind === 'unreachable' && row.behind.some((name) => roots.has(name))) continue;
    const name = deviceName(row.device);
    items.push({
      row,
      text: row.dependents ? `${name} (${countNoun(row.dependents, 'device', 'devices')} behind it)` : name,
    });
  }
  return items;
}

/** Display name of a listed device. */
export function downDeviceName(row: DownDevice): string {
  return deviceName(row.device);
}

/**
 * The hosts with the least uptime in the summary's period, worst first:
 * only hosts that were down at some point, at most `limit` of them.
 */
export function leastAvailable(hosts: readonly AvailabilityHost[] | undefined, limit: number): AvailabilityHost[] {
  return (hosts ?? [])
    .filter((h) => h.uptime_pct != null && h.uptime_pct < 100)
    .sort(
      (a, b) =>
        (a.uptime_pct ?? 0) - (b.uptime_pct ?? 0) ||
        (a.hostname ?? '').localeCompare(b.hostname ?? '') ||
        a.host_id - b.host_id,
    )
    .slice(0, limit);
}
