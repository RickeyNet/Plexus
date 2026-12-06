import type { DashboardGroup, DeviceHealth, MetricSample } from '@/api/dashboard';
import { parseJsonObject } from '@/lib/json';

// Anchor ids the CriticalIssuesBanner rows and the count links
// (dashboardLinks.ts) scroll to. The Dashboard wraps each target panel in a
// div carrying the matching id (the health table carries its own). Kept out
// of the component file so it stays component-only for Vite fast refresh.
export const ISSUE_ANCHORS = {
  devices: 'dashboard-devices',
  backups: 'dashboard-backups',
  alerts: 'dashboard-alerts',
  health: 'network-health-section',
} as const;

/** Group key of the devices that belong to no group. */
export const UNGROUPED_GROUP_KEY = 'ungrouped';

/** The group a device is counted under: its group id, or UNGROUPED_GROUP_KEY. */
export function deviceGroupKey(d: DeviceHealth): string {
  return d.group_id != null ? String(d.group_id) : UNGROUPED_GROUP_KEY;
}

export interface DeviceGroupMembers {
  /** deviceGroupKey of its devices. */
  key: string;
  name: string;
  devices: DeviceHealth[];
}

/**
 * The devices of each group: every group listed (empty ones too, in list
 * order), then the groups only devices name, then Ungrouped. Shared by the
 * Group Health tiles and the health table's group filter, so a tile's link
 * always has a filter option to select.
 */
export function groupDevices(groups: readonly DashboardGroup[], devices: readonly DeviceHealth[]): DeviceGroupMembers[] {
  const byKey = new Map<string, DeviceGroupMembers>();
  for (const g of groups) byKey.set(String(g.id), { key: String(g.id), name: g.name, devices: [] });
  for (const d of devices) {
    const key = deviceGroupKey(d);
    let entry = byKey.get(key);
    if (!entry) {
      const name = key === UNGROUPED_GROUP_KEY ? 'Ungrouped' : d.group_name || `Group ${key}`;
      entry = { key, name, devices: [] };
      byKey.set(key, entry);
    }
    entry.devices.push(d);
  }
  // Ungrouped last, wherever its first device put it.
  const ungrouped = byKey.get(UNGROUPED_GROUP_KEY);
  byKey.delete(UNGROUPED_GROUP_KEY);
  return ungrouped ? [...byKey.values(), ungrouped] : [...byKey.values()];
}

export type HealthStatus = 'healthy' | 'reachable' | 'warning' | 'critical' | 'down' | 'unknown';

/**
 * Theme token for each health status (dashboard tiles, rollups, donut).
 * Reachable (up on the ping, nothing more known) takes the info blue: an
 * up state, set apart from the green of a device whose health was read.
 */
export const HEALTH_COLORS: Record<HealthStatus, string> = {
  healthy: 'var(--success)',
  reachable: 'var(--info)',
  warning: 'var(--warning)',
  critical: 'var(--danger)',
  down: 'var(--danger)',
  unknown: 'var(--text-muted)',
};

/** Display name of each health status, used by every dashboard panel. */
export const HEALTH_LABELS: Record<HealthStatus, string> = {
  healthy: 'Healthy',
  reachable: 'Reachable',
  warning: 'Warning',
  critical: 'Critical',
  down: 'Down',
  unknown: 'Unknown',
};

/** Label of the merged critical + down bucket (donut slice, filter chip, group rollup). */
export const CRITICAL_DOWN_LABEL = 'Critical / Down';

/**
 * Height in px of every dashboard panel body: the chart, the loading
 * skeleton, the empty state and the error state, so a panel keeps its size
 * as it loads.
 */
export const PANEL_BODY_HEIGHT = 240;
export const PANEL_BODY_STYLE = { height: PANEL_BODY_HEIGHT } as const;
/** Card padding, border and title row around a panel body. */
export const PANEL_CHROME_HEIGHT = 76;
/** The Avg / Peak row the response-time panel shows above its chart. */
export const RESPONSE_SUMMARY_HEIGHT = 46;

/** Fewest grid rows a custom dashboard panel may span; below this a chart has no room. */
export const MIN_PANEL_ROWS = 2;

/** Warning and critical levels of CPU and memory use, in percent. */
export const USAGE_THRESHOLDS = {
  cpu: { warning: 75, critical: 90 },
  memory: { warning: 80, critical: 95 },
} as const;

export function classifyDeviceHealth(poll: DeviceHealth | undefined | null): HealthStatus {
  if (!poll) return 'unknown';
  if (poll.poll_status === 'error') return 'down';
  const { cpu_percent: cpu, memory_percent: mem, packet_loss_pct: pktLoss } = poll;
  if (
    (cpu != null && cpu >= USAGE_THRESHOLDS.cpu.critical) ||
    (mem != null && mem >= USAGE_THRESHOLDS.memory.critical) ||
    (pktLoss != null && pktLoss >= 50)
  ) {
    return 'critical';
  }
  if (
    (cpu != null && cpu >= USAGE_THRESHOLDS.cpu.warning) ||
    (mem != null && mem >= USAGE_THRESHOLDS.memory.warning) ||
    (pktLoss != null && pktLoss >= 10) ||
    (poll.if_down_count ?? 0) > 0
  ) {
    return 'warning';
  }
  if (cpu != null || mem != null) return 'healthy';
  // Polled and up on the ping, but no SNMP health to judge.
  if (poll.poll_status === 'ok' && poll.icmp_alive) return 'reachable';
  return 'unknown';
}

/** The last poll got SNMP data: CPU, memory or interface counts. */
export function hasSnmpData(d: DeviceHealth): boolean {
  return (
    d.cpu_percent != null ||
    d.memory_percent != null ||
    (d.if_up_count ?? 0) > 0 ||
    (d.if_down_count ?? 0) > 0
  );
}

/**
 * Devices that answered the ping and gave no SNMP data. The Overall Health
 * panel's ping-only hint counts them. A device with no ping reply is left
 * out: it is not known to answer anything.
 */
export function countPingOnly(devices: readonly DeviceHealth[]): number {
  let n = 0;
  for (const d of devices) {
    if (!hasSnmpData(d) && classifyDeviceHealth(d) === 'reachable') n++;
  }
  return n;
}

/** "3 devices", "1 device". */
export function countNoun(n: number, one: string, many: string): string {
  return `${n} ${n === 1 ? one : many}`;
}

/** First sentence of the ping-only hint: "3 devices answer ping only." */
export function pingOnlyHint(n: number): string {
  return `${countNoun(n, 'device answers', 'devices answer')} ping only.`;
}

export type SortBy = 'severity' | 'name' | 'cpu' | 'memory';

/** Worst first: lower sorts earlier. */
export const SEVERITY_ORDER: Record<HealthStatus, number> = {
  down: 0,
  critical: 1,
  warning: 2,
  unknown: 3,
  reachable: 4,
  healthy: 5,
};

/** How many devices fall in each health status. */
export function countDeviceHealth(devices: readonly DeviceHealth[]): Record<HealthStatus, number> {
  const counts: Record<HealthStatus, number> = { healthy: 0, reachable: 0, warning: 0, critical: 0, down: 0, unknown: 0 };
  for (const d of devices) counts[classifyDeviceHealth(d)]++;
  return counts;
}

export function sortDevices(devices: DeviceHealth[], sortBy: SortBy): DeviceHealth[] {
  const copy = [...devices];
  switch (sortBy) {
    case 'severity':
      return copy.sort((a, b) => SEVERITY_ORDER[classifyDeviceHealth(a)] - SEVERITY_ORDER[classifyDeviceHealth(b)]);
    case 'name':
      return copy.sort((a, b) => (a.hostname ?? '').localeCompare(b.hostname ?? ''));
    case 'cpu':
      return copy.sort((a, b) => (b.cpu_percent ?? -1) - (a.cpu_percent ?? -1));
    case 'memory':
      return copy.sort((a, b) => (b.memory_percent ?? -1) - (a.memory_percent ?? -1));
    default:
      return copy;
  }
}

/**
 * React keys for the health table rows, taken from the device rather than
 * its position so a re-sort moves rows instead of re-keying them. A device
 * without a host id falls back to hostname and address; repeats of the same
 * key get a counter so two such rows stay distinct.
 */
export function deviceRowKeys(devices: readonly DeviceHealth[]): string[] {
  const seen = new Map<string, number>();
  return devices.map((d) => {
    const base = d.host_id != null ? `host-${d.host_id}` : `${d.hostname ?? '-'}-${d.ip_address ?? '-'}`;
    const n = seen.get(base) ?? 0;
    seen.set(base, n + 1);
    return n ? `${base}#${n}` : base;
  });
}

/** What a panel charts, as stored in its `metric_query_json`. */
export interface PanelMetricQuery {
  metric?: string;
  host?: string;
  group?: string;
}

/** A panel's stored query; empty when the text is missing or holds no JSON object. */
export function parsePanelQuery(json: string | null | undefined): PanelMetricQuery {
  return parseJsonObject<PanelMetricQuery>(json);
}

/** A metric sample's value (the bucket average when there is one), or null when it carries none. */
export function sampleValue(d: MetricSample): number | null {
  const v = d.val_avg ?? d.value;
  return v != null && Number.isFinite(v) ? v : null;
}

/**
 * Mean of the samples that carry a value. A sample with no value is left
 * out rather than counted as 0, and null comes back when none has one, so a
 * gap is not shown as a measured zero.
 */
export function meanSampleValue(items: readonly MetricSample[]): number | null {
  let sum = 0;
  let n = 0;
  for (const d of items) {
    const v = sampleValue(d);
    if (v == null) continue;
    sum += v;
    n += 1;
  }
  return n ? sum / n : null;
}

export function formatUptime(seconds: number | null | undefined): string {
  if (seconds == null) return '-';
  const days = Math.floor(seconds / 86400);
  const hours = Math.floor((seconds % 86400) / 3600);
  if (days > 0) return `${days}d ${hours}h`;
  const mins = Math.floor((seconds % 3600) / 60);
  if (hours > 0) return `${hours}h ${mins}m`;
  return `${mins}m`;
}

