import type { DashboardGroup, DashboardVariable, DeviceHealth, MetricSample } from '@/api/dashboard';
import { parseJsonObject } from '@/lib/json';
import { compareDate, compareNumber, compareText, type Comparator, type SortDir } from '@/lib/useTableSort';

// Anchor ids the CriticalIssuesBanner rows and the count links
// (dashboardLinks.ts) scroll to. The Dashboard wraps each target panel in a
// div carrying the matching id. Kept out of the component file so it stays
// component-only for Vite fast refresh.
export const ISSUE_ANCHORS = {
  devices: 'dashboard-devices',
  backups: 'dashboard-backups',
  alerts: 'dashboard-alerts',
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
 * Group Health tiles and the Devices panel's group filter, so a tile's link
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

/**
 * The down interfaces of a device that count as a problem: the ones the
 * interface down alert scope (Settings > Monitoring) covers, so with
 * "Critical only" the unused ports of a switch are not counted. Every down
 * interface from a server that does not say.
 */
export function problemDownInterfaces(d: DeviceHealth): number {
  return d.if_down_alert_count ?? d.if_down_count ?? 0;
}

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
    problemDownInterfaces(poll) > 0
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

/** A sortable column of the Devices panel table. */
export type DeviceColumn =
  | 'status'
  | 'hostname'
  | 'ip'
  | 'group'
  | 'model'
  | 'cpu'
  | 'memory'
  | 'interfaces'
  | 'response'
  | 'uptime'
  | 'polled';

/**
 * Ascending comparator of each Devices table column (useTableSort). Status
 * ascending is worst first; interfaces rank by how many are down.
 */
export const DEVICE_COLUMN_COMPARATORS: Record<DeviceColumn, Comparator<DeviceHealth>> = {
  status: (a, b) => SEVERITY_ORDER[classifyDeviceHealth(a)] - SEVERITY_ORDER[classifyDeviceHealth(b)],
  hostname: (a, b) => compareText(a.hostname, b.hostname),
  ip: (a, b) => compareText(a.ip_address, b.ip_address),
  group: (a, b) => compareText(a.group_name, b.group_name),
  model: (a, b) => compareText(a.model ?? a.device_type, b.model ?? b.device_type),
  cpu: (a, b) => compareNumber(a.cpu_percent, b.cpu_percent),
  memory: (a, b) => compareNumber(a.memory_percent, b.memory_percent),
  interfaces: (a, b) => compareNumber(a.if_down_count, b.if_down_count),
  response: (a, b) => compareNumber(a.response_time_ms, b.response_time_ms),
  uptime: (a, b) => compareNumber(a.uptime_seconds, b.uptime_seconds),
  polled: (a, b) => compareDate(a.polled_at, b.polled_at),
};

/** The columns whose first click sorts highest (or newest) first. */
export const DEVICE_COLUMN_FIRST_DIR: Partial<Record<DeviceColumn, SortDir>> = {
  cpu: 'desc',
  memory: 'desc',
  interfaces: 'desc',
  response: 'desc',
  polled: 'desc',
};

/** Rows a column ranks equal keep a readable order: by hostname. */
export const deviceTieBreak: Comparator<DeviceHealth> = DEVICE_COLUMN_COMPARATORS.hostname;

/**
 * React keys for the Devices table rows, taken from the device rather than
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

/**
 * The query a panel form saves: the stored query with the form's metric and
 * host over it, so a key the form does not edit (`group`) is kept.
 */
export function panelQueryJson(stored: string | null | undefined, metric: string, host: string): string {
  return JSON.stringify({ ...parsePanelQuery(stored), metric: metric.trim() || 'cpu_percent', host: host.trim() || '*' });
}

/**
 * The value of each dashboard variable: the one picked, else the variable's
 * default, else `*` (every host or group). Panels read these from the first
 * render, so a `$host` panel never asks for `host=$host`.
 */
export function dashboardVariableValues(
  variables: readonly DashboardVariable[],
  picked: Readonly<Record<string, string>>,
): Record<string, string> {
  const values: Record<string, string> = {};
  for (const v of variables) values[v.name] = picked[v.name] ?? (v.default || '*');
  return values;
}

/**
 * `$name` references in a panel value replaced by the variables' values; a
 * reference to a variable the dashboard does not have gives `fallback`, so
 * the server is never asked for a literal `$host`.
 */
export function resolvePanelValue(value: string | undefined, vars: Readonly<Record<string, string>>, fallback: string): string {
  if (!value) return fallback;
  let unresolved = false;
  const out = value.replace(/\$([a-zA-Z_][a-zA-Z0-9_]*)/g, (ref: string, name: string) => {
    if (Object.prototype.hasOwnProperty.call(vars, name)) return vars[name];
    unresolved = true;
    return ref;
  });
  return unresolved || !out ? fallback : out;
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

/** Slack on top of two missed refreshes before the data counts as out of date (a slow server). */
const STALE_SLACK_MS = 15_000;

/** How current the page's data is: `failed` when the last refresh failed, `stale` when too old. */
export type DashboardFreshness = 'fresh' | 'stale' | 'failed';

/**
 * `updatedAt` is when the data was last fetched (0 for never) and
 * `refreshMs` how often the page refreshes: data older than two refreshes
 * (plus slack) is stale, e.g. after the tab slept or the refresh stalled.
 */
export function dashboardFreshness(
  updatedAt: number,
  now: number,
  refreshFailed: boolean,
  refreshMs: number,
): DashboardFreshness {
  if (refreshFailed) return 'failed';
  return updatedAt > 0 && now - updatedAt > 2 * refreshMs + STALE_SLACK_MS ? 'stale' : 'fresh';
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


/**
 * The hosts a custom dashboard panel's samples are of, in the order the
 * chart groups them (by name), each once: their links under the chart.
 */
export function panelHosts(items: readonly MetricSample[]): { hostId: number | null; name: string }[] {
  const seen = new Map<string, number | null>();
  for (const d of items) {
    const name = d.hostname ?? `host-${d.host_id ?? '?'}`;
    if (!seen.has(name)) seen.set(name, d.host_id ?? null);
  }
  return [...seen].map(([name, hostId]) => ({ hostId, name }));
}
