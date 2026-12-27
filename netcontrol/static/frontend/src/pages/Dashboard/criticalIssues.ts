import type { PendingApSite, PendingAps } from '@/api/apPlanner';
import type { ConfigBackup } from '@/api/configuration';
import type { DashboardAlert, DashboardTopology, DeviceHealth, InterfaceDownScope } from '@/api/dashboard';
import type { TopologySource } from '@/api/meraki';
import { formatRelativeTime } from '@/lib/datetime';
import { devicePath } from '@/lib/devicePath';
import { alertDetailLink } from '@/lib/healthReason';
import { vendorDownWord } from '@/lib/severity';
import { devicesListLink } from '@/pages/Monitoring/devicesList';
import { downInterfacesLink } from '@/pages/Monitoring/downInterfaces';
import { topologyEntityPath } from '@/pages/Monitoring/topologyEntities';

import { describeDownDevice, deviceName, downDeviceSummaryRows, downDevices } from './availability';
import { rollUpBackups } from './backupRollup';
import { apPlannerLink, backupsPanelLink, countNoun, dashboardAnchorLink, devicesPanelLink } from './dashboardLinks';
import { deviceWhy } from './deviceReason';
import { ISSUE_ANCHORS, classifyDeviceHealth, problemDownInterfaces } from './helpers';
import { isCriticalAlert } from './openAlerts';
import {
  SOURCES_LINK,
  describeProblem,
  sourceLabel,
  summarizeSources,
  topologyAvailabilityLink,
} from './sourceHealth';

// What the Dashboard's Needs attention card lists, and the monitoring rows
// of it that Monitoring > Alerts shows as Right now (monitoringIssues). Pure,
// so it is tested without rendering (criticalIssues.test.ts).

export type IssueSeverity = 'critical' | 'warning';

/** One affected thing of an issue: its name, its detail and why it is listed. */
export interface IssueItem {
  /** Its name as the card shows it, e.g. "core-sw-1 (2)". */
  text: string;
  /** Its detail: the device page, the alert, the entity view...; absent when it has none. */
  to?: string;
  /** Why it is listed, one plain line (monitoring-ux rule 2); absent when the label says it all. */
  why?: string;
}

export interface Issue {
  key: string;
  count: number;
  label: string;
  /** The affected things, one per entry; the card shows the first few, each a link to its detail. */
  items: IssueItem[];
  severity: IssueSeverity;
  /**
   * A Dashboard panel anchor (ISSUE_ANCHORS) to scroll to, or `to` a link:
   * a Dashboard panel with its filter selected (dashboardLinks.ts) or another page.
   */
  target: string | { to: string };
  /** What following the target does, e.g. "Open Sources". */
  action: string;
}

export interface IssueInputs {
  devices: DeviceHealth[];
  /** The newest open alerts (a capped list). */
  alerts: DashboardAlert[];
  /** How many open alerts are critical in all; `alerts` may hold fewer. */
  criticalAlertCount?: number;
  /** The latest backup of each host; empty while loading or without the feature. */
  backups: ConfigBackup[];
  /** Topology sources; empty for users without the topology feature. */
  sources: TopologySource[];
  /** Absent for users without the monitoring feature. */
  topology?: DashboardTopology;
  /** Access points that need a location in the AP Planner; absent without the floor-plan feature. */
  pendingAps?: PendingAps;
  /** The interface down alert scope the devices were counted with (`monitoring` of the dashboard). */
  interfaceDownScope?: InterfaceDownScope;
}

/** Everything currently wrong, critical first, then by count. */
export function buildIssues({
  devices,
  alerts,
  criticalAlertCount,
  backups,
  sources,
  topology,
  pendingAps,
  interfaceDownScope,
}: IssueInputs): Issue[] {
  const out: Issue[] = [];

  // Unreachable and critically degraded devices. The down devices are
  // named root causes first; a device behind a named root cause is counted
  // with it instead of named.
  const down = downDevices(devices);
  const critical = devices.filter((d) => classifyDeviceHealth(d) === 'critical');
  if (down.length > 0) {
    out.push({
      key: 'devices-down',
      count: down.length,
      label: down.length === 1 ? 'device unreachable' : 'devices unreachable',
      items: downDeviceSummaryRows(down).map(({ row, text }) => ({
        text,
        to: deviceTo(row.device),
        why: (row.device.health?.top_reason ? deviceWhy(row.device) : '') || describeDownDevice(row),
      })),
      severity: 'critical',
      target: { to: devicesPanelLink('critical') },
      action: 'Show devices',
    });
  }
  if (critical.length > 0) {
    out.push({
      key: 'devices-critical',
      count: critical.length,
      label: critical.length === 1 ? 'device critical' : 'devices critical',
      items: critical.map((d) => ({ text: deviceName(d), to: deviceTo(d), why: deviceWhy(d) || undefined })),
      severity: 'critical',
      target: { to: devicesPanelLink('critical') },
      action: 'Show devices',
    });
  }

  // Interfaces down: the ones the alert scope setting counts. With the
  // scope "critical" only the critical interfaces, which raise critical
  // alerts, so the unused ports of the switches do not add up to thousands;
  // with "network_links" only the links between network devices.
  const criticalOnly = interfaceDownScope === 'critical';
  const withDownIfaces = devices.filter((d) => problemDownInterfaces(d) > 0);
  const downIfaceTotal = withDownIfaces.reduce((sum, d) => sum + problemDownInterfaces(d), 0);
  if (downIfaceTotal > 0) {
    const thing = interfaceDownScope === 'network_links' ? 'network link' : criticalOnly ? 'critical interface' : 'interface';
    out.push({
      key: 'interfaces-down',
      count: downIfaceTotal,
      label: `${thing}${downIfaceTotal === 1 ? '' : 's'} down on ${countNoun(withDownIfaces.length, 'device', 'devices')}`,
      items: withDownIfaces.map((d) => ({
        text: `${deviceName(d)} (${problemDownInterfaces(d)})`,
        to: d.host_id == null ? undefined : devicePath(d.host_id, 'interfaces'),
        why: countNoun(problemDownInterfaces(d), 'interface down', 'interfaces down'),
      })),
      severity: criticalOnly ? 'critical' : 'warning',
      // The list of what the row counts.
      target: { to: downInterfacesLink({ counted: true }) },
      action: 'Show interfaces',
    });
  }

  // Failed backups.
  const failed = rollUpBackups(backups, devices).filter((r) => r.state === 'failed');
  if (failed.length > 0) {
    out.push({
      key: 'backups-failed',
      count: failed.length,
      label: failed.length === 1 ? 'backup failed' : 'backups failed',
      items: failed.map((r) => ({
        text: r.hostname,
        to: devicePath(r.hostId),
        why: r.errorMessage ? `Backup failed: ${r.errorMessage}` : 'Last backup failed',
      })),
      severity: 'critical',
      target: { to: backupsPanelLink('failed') },
      action: 'Show backups',
    });
  }

  // Critical alerts.
  const critAlerts = alerts.filter(isCriticalAlert);
  // The count is the server's total: the alert list is only the newest ones.
  const critCount = Math.max(criticalAlertCount ?? 0, critAlerts.length);
  if (critCount > 0) {
    out.push({
      key: 'alerts-critical',
      count: critCount,
      label: critCount === 1 ? 'critical alert' : 'critical alerts',
      items: critAlerts.map((a) => ({
        text: `${a.hostname || a.subject_name || '-'}: ${a.message ?? a.metric ?? '-'}`,
        to: a.id == null ? undefined : alertDetailLink(a.id),
        why: a.created_at ? `Critical alert raised ${formatRelativeTime(a.created_at)}` : 'Critical alert',
      })),
      severity: 'critical',
      target: ISSUE_ANCHORS.alerts,
      action: 'Show alerts',
    });
  }

  // Down and degraded sites, uplinks, tunnels... the integrations report.
  // Most have no inventory host, so they are not among the alerts above.
  // `problems` holds at most 50 of them. "12 down on integrations".
  const counts = topology?.entity_counts;
  const problems = topology?.problems ?? [];
  for (const state of ['down', 'degraded'] as const) {
    const count = counts?.[state] ?? 0;
    if (count === 0) continue;
    out.push({
      key: `topology-${state}`,
      count,
      label: `${state} on integrations`,
      items: problems
        .filter((p) => p.state === state)
        .map((p) => ({ text: describeProblem(p), to: topologyEntityPath(p), why: problemWhy(p) })),
      severity: state === 'down' ? 'critical' : 'warning',
      target: { to: topologyAvailabilityLink(null, { state }) },
      action: 'Open availability',
    });
  }

  // Topology sources.
  const health = summarizeSources(sources);
  const sourceIssues = [
    { key: 'failed', list: health.failed, one: 'source collection failed', many: 'source collections failed', severity: 'critical' },
    { key: 'partial', list: health.partial, one: 'source collected partially', many: 'sources collected partially', severity: 'warning' },
    { key: 'stale', list: health.stale, one: 'source not collected recently', many: 'sources not collected recently', severity: 'warning' },
    { key: 'warnings', list: health.warnings, one: 'source with collection warnings', many: 'sources with collection warnings', severity: 'warning' },
  ] as const;
  for (const { key, list, one, many, severity } of sourceIssues) {
    if (list.length === 0) continue;
    out.push({
      key: `sources-${key}`,
      count: list.length,
      label: list.length === 1 ? one : many,
      items: list.map((s) => ({ text: sourceLabel(s), to: SOURCES_LINK, why: s.message || undefined })),
      severity,
      target: { to: SOURCES_LINK },
      action: 'Open Sources',
    });
  }

  // Access points that need a location, one row per site.
  for (const site of pendingAps?.sites ?? []) {
    if (site.count <= 0) continue;
    const one = site.count === 1 ? site.aps[0] : undefined;
    out.push({
      key: `aps-pending-${site.site_id}`,
      count: site.count,
      label: pendingApsLabel(site),
      items: site.aps.map((ap) => ({
        text: `${ap.name} (${ap.floor_name})`,
        to: apPlannerLink(site.site_id, ap.floor_id, ap.id),
        why: ap.reason === 'unplaced' ? 'Not placed on its floor' : 'New: needs a location',
      })),
      severity: 'warning',
      target: { to: apPlannerLink(site.site_id, one?.floor_id ?? site.floor_id, one?.id) },
      action: 'Open AP Planner',
    });
  }

  return out.sort((a, b) => {
    if (a.severity !== b.severity) return a.severity === 'critical' ? -1 : 1;
    return b.count - a.count;
  });
}

/** The device page of a device, when it has an inventory id. */
function deviceTo(d: DeviceHealth): string | undefined {
  return d.host_id == null ? undefined : devicePath(d.host_id);
}

/** "Offline since 2 hours ago": what the integration reports, and since when. */
function problemWhy(p: DashboardTopology['problems'][number]): string {
  const status = p.raw_status && p.raw_status !== p.state ? `${p.state} (${p.raw_status})` : p.state;
  const text = vendorDownWord(p.provider, p.raw_status, p.state) ?? status.charAt(0).toUpperCase() + status.slice(1);
  return p.since ? `${text} since ${formatRelativeTime(p.since)}` : text;
}

/**
 * The text after the count of a site's pending APs: "new access points at
 * Example Campus need a location" when every one is new, "access point at
 * ... is not placed" when none is, "access points at ... need a location"
 * for a mix. `aps` lists the first few, new first, so a list that ends
 * before `count` may hide unplaced ones behind new ones.
 */
export function pendingApsLabel(site: Pick<PendingApSite, 'site_name' | 'count' | 'aps'>): string {
  const one = site.count === 1;
  const noun = one ? 'access point' : 'access points';
  const allListed = site.aps.length >= site.count;
  if (site.aps.length > 0 && site.aps.every((ap) => ap.reason === 'unplaced')) {
    return `${noun} at ${site.site_name} ${one ? 'is' : 'are'} not placed`;
  }
  const allNew = allListed && site.aps.length > 0 && site.aps.every((ap) => ap.reason === 'new');
  return `${allNew ? 'new ' : ''}${noun} at ${site.site_name} ${one ? 'needs' : 'need'} a location`;
}

/** How many of an issue's items the card names before "and N more". */
export const ISSUE_ITEMS_SHOWN = 3;

/** The first few affected things, and how many more items there are. */
export function issueShown(issue: Issue, shown: number = ISSUE_ITEMS_SHOWN): { items: IssueItem[]; more: number } {
  const items = issue.items.slice(0, shown);
  // `count` is the true total; `items` may be capped or count something else
  // (interfaces by device), so "more" is only said of the items themselves.
  return { items, more: issue.items.length - items.length };
}

/** The first few affected things on one line, with how many more there are. */
export function issueSummary(issue: Issue, shown: number = ISSUE_ITEMS_SHOWN): string {
  const { items, more } = issueShown(issue, shown);
  const names = items.map((i) => i.text).join(', ');
  return more > 0 ? `${names} and ${more} more` : names;
}

/**
 * The row's reason line (monitoring-ux rule 2): why its first item is
 * listed, named when the row lists more than one; "" when no item says why.
 */
export function issueReason(issue: Issue): string {
  const first = issue.items.find((i) => i.why);
  if (!first?.why) return '';
  return issue.items.length > 1 ? `${first.text}: ${first.why}` : first.why;
}

/** Every item with its reason, one per line: the row's tooltip. */
export function issueTooltip(issue: Issue): string {
  return issue.items.map((i) => (i.why ? `${i.text}: ${i.why}` : i.text)).join('\n');
}

/**
 * What is being watched, for the all-clear line ("3 devices, 2 sources").
 * Empty when nothing is: an install with nothing set up is not "all clear",
 * and the Get started card speaks for it.
 */
export function watchedSummary({ devices, sources, topology }: Omit<IssueInputs, 'alerts' | 'backups'>): string {
  const parts: string[] = [];
  if (devices.length > 0) parts.push(countNoun(devices.length, 'device', 'devices'));
  // Sources that have collected at least once; one never collected is not watched yet.
  const tracked = summarizeSources(sources).total;
  if (tracked > 0) parts.push(countNoun(tracked, 'source', 'sources'));
  const entities = topology?.entity_counts.total ?? 0;
  if (entities > 0) parts.push(countNoun(entities, 'integration item', 'integration items'));
  return parts.join(', ');
}

/**
 * Where the device rows of Right now go on Monitoring: the Devices list
 * filtered to what the row counts (devices not OK); the interfaces and
 * integration rows keep their own link.
 */
const MONITORING_ISSUE_TARGETS: Record<string, string> = {
  'devices-down': devicesListLink({ problems: true }),
  'devices-critical': devicesListLink({ problems: true }),
};

/** The rows of the Needs attention card that come from monitoring alone. */
export const MONITORING_ISSUE_KEYS: readonly string[] = [
  'devices-down',
  'devices-critical',
  'interfaces-down',
  'topology-down',
  'topology-degraded',
];

/**
 * The monitoring rows of the Needs attention card (devices unreachable or
 * critical, interfaces down, down or degraded on integrations) for another
 * page, Monitoring > Alerts: built by buildIssues from the same Dashboard
 * data (and its interface down alert scope), so the two pages cannot disagree. Without the critical alerts row
 * (that page is the alert list), backups, sources and access points; a row
 * that scrolls to a Dashboard panel links to that panel instead.
 */
export function monitoringIssues(
  devices: DeviceHealth[],
  topology?: DashboardTopology,
  interfaceDownScope?: InterfaceDownScope,
): Issue[] {
  return buildIssues({ devices, alerts: [], backups: [], sources: [], topology, interfaceDownScope })
    .filter((issue) => MONITORING_ISSUE_KEYS.includes(issue.key))
    .map((issue) => {
      // Each row opens the Monitoring list of what it counts.
      const to = MONITORING_ISSUE_TARGETS[issue.key];
      if (to) return { ...issue, target: { to } };
      return typeof issue.target === 'string' ? { ...issue, target: { to: dashboardAnchorLink(issue.target) } } : issue;
    });
}
