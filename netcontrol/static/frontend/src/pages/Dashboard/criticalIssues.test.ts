import { describe, expect, it } from 'vitest';

import type { DashboardTopology, DeviceHealth, TopologyProblem } from '@/api/dashboard';
import type { TopologySource } from '@/api/meraki';

import type { PendingAp, PendingApSite } from '@/api/apPlanner';

import {
  buildIssues,
  issueReason,
  issueSummary,
  issueTooltip,
  MONITORING_ISSUE_KEYS,
  monitoringIssues,
  pendingApsLabel,
  watchedSummary,
  type Issue,
  type IssueInputs,
} from './criticalIssues';
import { ISSUE_ANCHORS } from './helpers';
import { apPlannerLink, backupsPanelLink, devicesPanelLink } from './dashboardLinks';
import { SOURCES_LINK, topologyAvailabilityLink } from './sourceHealth';

function source(over: Partial<TopologySource> = {}): TopologySource {
  return {
    key: 'org:1',
    type: 'meraki',
    id: 1,
    name: 'Example Org',
    status: 'success',
    last_collected_at: new Date().toISOString(),
    message: '',
    detail: '',
    warning_count: 0,
    collecting: false,
    can_collect: true,
    enabled: true,
    demo: false,
    ...over,
  } as TopologySource;
}

function problem(over: Partial<TopologyProblem> = {}): TopologyProblem {
  return {
    provider: 'cato',
    provider_label: 'Cato',
    org_ref: 1,
    org_name: 'Example account',
    entity_type: 'tunnel',
    type_label: 'Tunnel',
    entity_id: 't1',
    name: 'Tunnel C',
    site: 'Branch A',
    host_id: null,
    state: 'down',
    raw_status: 'down',
    since: null,
    ...over,
  } as TopologyProblem;
}

function topology(over: Partial<DashboardTopology> = {}): DashboardTopology {
  return {
    entity_counts: { up: 0, degraded: 0, down: 0, unknown: 0, total: 0 },
    by_provider: {},
    problem_count: 0,
    problems: [],
    ...over,
  } as DashboardTopology;
}

function inputs(over: Partial<IssueInputs> = {}): IssueInputs {
  return { devices: [], alerts: [], backups: [], sources: [], ...over };
}

/** The names an issue lists, as the card shows them. */
function texts(issue: Issue): string[] {
  return issue.items.map((i) => i.text);
}

const healthy: DeviceHealth = { host_id: 1, hostname: 'core-sw-1', poll_status: 'ok' };
const unreachable: DeviceHealth = { host_id: 2, hostname: 'edge-rtr-1', poll_status: 'error' };

describe('buildIssues', () => {
  it('finds nothing wrong with healthy devices and sources', () => {
    expect(buildIssues(inputs({ devices: [healthy], sources: [source()] }))).toEqual([]);
  });

  it('does not treat a device that answers ping only as a problem', () => {
    const pingOnly: DeviceHealth = { host_id: 3, hostname: 'branch-rtr-1', poll_status: 'ok', icmp_alive: true };
    expect(buildIssues(inputs({ devices: [healthy, pingOnly] }))).toEqual([]);
  });

  it('names unreachable devices and points at the devices panel filtered to them', () => {
    const [issue] = buildIssues(inputs({ devices: [healthy, unreachable] }));
    expect(issue).toMatchObject({
      key: 'devices-down',
      count: 1,
      label: 'device unreachable',
      items: [{ text: 'edge-rtr-1', to: '/devices/2', why: 'Last poll failed' }],
      severity: 'critical',
      target: { to: devicesPanelLink('critical') },
    });
  });

  it('names the root cause first with the devices behind it, and counts every down device', () => {
    const devices: DeviceHealth[] = [
      { host_id: 1, hostname: 'acc-01', poll_status: 'error', reachability: 'unreachable', unreachable_behind: ['dist-01'] },
      { host_id: 2, hostname: 'acc-02', poll_status: 'error', reachability: 'unreachable', unreachable_behind: ['dist-01'] },
      { host_id: 3, hostname: 'dist-01', poll_status: 'error', reachability: 'down' },
    ];
    const [issue] = buildIssues(inputs({ devices }));
    expect(issue).toMatchObject({
      key: 'devices-down',
      count: 3,
      label: 'devices unreachable',
      items: [{ text: 'dist-01 (2 devices behind it)', to: '/devices/3' }],
    });
  });

  it('counts interfaces, not devices, for interfaces down', () => {
    const devices: DeviceHealth[] = [
      { host_id: 1, hostname: 'core-sw-1', poll_status: 'ok', if_down_count: 2 },
      { host_id: 2, hostname: 'core-sw-2', poll_status: 'ok', if_down_count: 1 },
    ];
    const [issue] = buildIssues(inputs({ devices }));
    expect(issue.count).toBe(3);
    expect(issue.label).toBe('interfaces down on 2 devices');
    expect(texts(issue)).toEqual(['core-sw-1 (2)', 'core-sw-2 (1)']);
    expect(issue.items[0]).toMatchObject({ to: '/devices/1/interfaces', why: '2 interfaces down' });
  });

  it('counts the down interfaces the alert scope covers', () => {
    const devices: DeviceHealth[] = [
      { host_id: 1, hostname: 'core-sw-1', poll_status: 'ok', if_down_count: 40, if_down_alert_count: 2 },
      { host_id: 2, hostname: 'access-sw-1', poll_status: 'ok', if_down_count: 30, if_down_alert_count: 0 },
    ];
    // Scope "critical": only the critical interfaces, as a critical row.
    const [issue] = buildIssues(inputs({ devices, interfaceDownScope: 'critical' }));
    expect(issue).toMatchObject({ key: 'interfaces-down', count: 2, severity: 'critical' });
    expect(issue.label).toBe('critical interfaces down on 1 device');
    expect(texts(issue)).toEqual(['core-sw-1 (2)']);
    // No critical interface down: no row, however many unused ports are down.
    expect(buildIssues(inputs({ devices: [devices[1]], interfaceDownScope: 'critical' }))).toEqual([]);
    expect(monitoringIssues([devices[1]], undefined, 'critical')).toEqual([]);
    // Scope "network_links": only the links between network devices, a warning.
    const [links] = buildIssues(inputs({ devices, interfaceDownScope: 'network_links' }));
    expect(links).toMatchObject({ count: 2, label: 'network links down on 1 device', severity: 'warning' });
    expect(buildIssues(inputs({ devices: [devices[1]], interfaceDownScope: 'network_links' }))).toEqual([]);
    // Scope "all": the server's count is every down interface.
    const all = devices.map((d) => ({ ...d, if_down_alert_count: d.if_down_count }));
    const [every] = buildIssues(inputs({ devices: all, interfaceDownScope: 'all' }));
    expect(every).toMatchObject({ count: 70, label: 'interfaces down on 2 devices', severity: 'warning' });
  });

  it('names a device without a hostname by its id', () => {
    const [issue] = buildIssues(inputs({ devices: [{ host_id: 9, poll_status: 'ok', if_down_count: 1 }] }));
    expect(issue.label).toBe('interface down on 1 device');
    expect(texts(issue)).toEqual(['Device 9 (1)']);
  });

  it('words what integrations report by state, without a collective noun', () => {
    const topo = topology({ entity_counts: { up: 0, degraded: 2, down: 1, unknown: 0, total: 3 } });
    expect(buildIssues(inputs({ topology: topo })).map((i) => i.label)).toEqual([
      'down on integrations',
      'degraded on integrations',
    ]);
  });

  it('reports a failed backup against its host', () => {
    const backups = [
      { id: 1, host_id: 1, hostname: 'core-sw-1', captured_at: new Date().toISOString(), status: 'failed' },
    ];
    const [issue] = buildIssues(inputs({ devices: [healthy], backups }));
    expect(issue).toMatchObject({ key: 'backups-failed', count: 1, target: { to: backupsPanelLink('failed') } });
    expect(issue.items).toEqual([{ text: 'core-sw-1', to: '/devices/1', why: 'Last backup failed' }]);
  });

  it('takes the entity count from the totals, not the capped problem list', () => {
    const topo = topology({
      entity_counts: { up: 5, degraded: 0, down: 60, unknown: 0, total: 65 },
      problems: [problem()],
    });
    const [issue] = buildIssues(inputs({ topology: topo }));
    expect(issue.count).toBe(60);
    expect(issue.items).toHaveLength(1);
    // The entity opens its own view on Availability & SLA > Integrations.
    expect(issue.items[0]).toMatchObject({
      to: '/monitoring/availability/integrations?entity=cato%3A1%3Atunnel%3At1',
      why: 'Down',
    });
    expect(issue.target).toEqual({ to: topologyAvailabilityLink(null, { state: 'down' }) });
  });

  it('sends a failed source to Sources with its message', () => {
    const failed = source({ status: 'failed', message: 'API key rejected' });
    const [issue] = buildIssues(inputs({ sources: [failed] }));
    expect(issue).toMatchObject({
      key: 'sources-failed',
      label: 'source collection failed',
      items: [{ text: 'Meraki: Example Org', to: SOURCES_LINK, why: 'API key rejected' }],
      target: { to: SOURCES_LINK },
      action: 'Open Sources',
    });
  });

  it('lists critical issues before warnings, then the larger count first', () => {
    const devices: DeviceHealth[] = [
      { host_id: 1, hostname: 'core-sw-1', poll_status: 'ok', if_down_count: 9 },
      unreachable,
    ];
    const alerts = [
      { severity: 'critical', hostname: 'a', message: 'm' },
      { severity: 'critical', hostname: 'b', message: 'm' },
    ];
    expect(buildIssues(inputs({ devices, alerts })).map((i) => i.key)).toEqual([
      'alerts-critical',
      'devices-down',
      'interfaces-down',
    ]);
  });

  it('links a critical alert to its detail page', () => {
    const alerts = [{ id: 12, severity: 'critical', hostname: 'edge-rtr-1', message: 'down' }];
    const [issue] = buildIssues(inputs({ alerts }));
    expect(issue.items).toEqual([{ text: 'edge-rtr-1: down', to: '/monitoring/alerts/12', why: 'Critical alert' }]);
  });

  it("says why a device is critical: the server's top reason, else the value against its threshold", () => {
    const hot: DeviceHealth = { host_id: 4, hostname: 'core-sw-4', poll_status: 'ok', cpu_percent: 97 };
    const [issue] = buildIssues(inputs({ devices: [hot] }));
    expect(issue.items).toEqual([{ text: 'core-sw-4', to: '/devices/4', why: 'CPU 97% (critical from 90%)' }]);
    expect(issueReason(issue)).toBe('CPU 97% (critical from 90%)');
  });

  it('counts every critical open alert, not only the newest ones listed', () => {
    const alerts = [{ severity: 'critical', hostname: 'edge-rtr-1', message: 'down' }];
    const [issue] = buildIssues(inputs({ alerts, criticalAlertCount: 120 }));
    expect(issue).toMatchObject({ key: 'alerts-critical', count: 120, label: 'critical alerts' });
    // None of them among the listed alerts: still reported.
    const [unlisted] = buildIssues(inputs({ criticalAlertCount: 3 }));
    expect(unlisted).toMatchObject({ key: 'alerts-critical', count: 3, items: [] });
  });
});

describe('access points that need a location', () => {
  const pendingAp = (id: number, reason: PendingAp['reason'], floor_id = 4): PendingAp => ({
    id,
    floor_id,
    floor_name: floor_id === 4 ? 'Level 1' : 'Level 2',
    name: `AP-Hall-0${id}`,
    reason,
  });
  const site = (aps: PendingAp[], count = aps.length): PendingApSite => ({
    site_id: 3,
    site_name: 'Example Campus',
    count,
    floor_id: 4,
    aps,
  });

  it('lists a site with new APs as a warning that opens the AP Planner on its floor', () => {
    const issues = buildIssues(inputs({ pendingAps: { total: 2, sites: [site([pendingAp(1, 'new'), pendingAp(2, 'new', 5)])] } }));
    expect(issues).toEqual([
      {
        key: 'aps-pending-3',
        count: 2,
        label: 'new access points at Example Campus need a location',
        items: [
          { text: 'AP-Hall-01 (Level 1)', to: apPlannerLink(3, 4, 1), why: 'New: needs a location' },
          { text: 'AP-Hall-02 (Level 2)', to: apPlannerLink(3, 5, 2), why: 'New: needs a location' },
        ],
        severity: 'warning',
        target: { to: '/network-tools/ap-planner?site=3&floor=4' },
        action: 'Open AP Planner',
      },
    ]);
  });

  it('names a single AP and opens it on its own floor', () => {
    const [issue] = buildIssues(inputs({ pendingAps: { total: 1, sites: [{ ...site([pendingAp(7, 'unplaced', 5)]), floor_id: 4 }] } }));
    expect(issue.label).toBe('access point at Example Campus is not placed');
    expect(issueSummary(issue)).toBe('AP-Hall-07 (Level 2)');
    expect(issue.target).toEqual({ to: apPlannerLink(3, 5, 7) });
  });

  it('words a mix, and a list cut short behind new APs, without claiming they are all new', () => {
    expect(pendingApsLabel(site([pendingAp(1, 'new'), pendingAp(2, 'unplaced')]))).toBe(
      'access points at Example Campus need a location',
    );
    expect(pendingApsLabel(site([pendingAp(1, 'new')], 6))).toBe('access points at Example Campus need a location');
    expect(pendingApsLabel(site([pendingAp(1, 'new')]))).toBe('new access point at Example Campus needs a location');
    expect(pendingApsLabel(site([pendingAp(1, 'unplaced'), pendingAp(2, 'unplaced')], 9))).toBe(
      'access points at Example Campus are not placed',
    );
  });

  it('shows nothing without pending APs or without the list', () => {
    expect(buildIssues(inputs({ pendingAps: { total: 0, sites: [] } }))).toEqual([]);
    expect(buildIssues(inputs({ pendingAps: { total: 0, sites: [site([], 0)] } }))).toEqual([]);
    expect(buildIssues(inputs())).toEqual([]);
  });
});

describe('issueSummary', () => {
  const issue = (items: string[]): Issue => ({
    key: 'k',
    count: items.length,
    label: 'devices unreachable',
    items: items.map((text) => ({ text })),
    severity: 'critical',
    target: ISSUE_ANCHORS.devices,
    action: 'Show devices',
  });

  it('names every item when they fit', () => {
    expect(issueSummary(issue(['a', 'b']))).toBe('a, b');
  });

  it('names the first few and counts the rest', () => {
    expect(issueSummary(issue(['a', 'b', 'c', 'd', 'e']))).toBe('a, b, c and 2 more');
  });

  it('is empty for an issue with no items', () => {
    expect(issueSummary(issue([]))).toBe('');
  });

  it('says why the first item with a reason is listed, named when there are more', () => {
    const one = { ...issue(['a']), items: [{ text: 'a', why: 'Down for 5m' }] };
    expect(issueReason(one)).toBe('Down for 5m');
    const two = { ...issue([]), items: [{ text: 'a' }, { text: 'b', why: 'Down for 5m' }] };
    expect(issueReason(two)).toBe('b: Down for 5m');
    expect(issueTooltip(two)).toBe('a\nb: Down for 5m');
    expect(issueReason(issue(['a']))).toBe('');
  });
});

describe('watchedSummary', () => {
  it('is empty when nothing is watched', () => {
    expect(watchedSummary({ devices: [], sources: [] })).toBe('');
  });

  it('does not count a source that has never collected, is disabled or is a demo', () => {
    const sources = [
      source({ status: 'never', last_collected_at: null }),
      source({ enabled: false }),
      source({ demo: true }),
    ];
    expect(watchedSummary({ devices: [], sources })).toBe('');
  });

  it('lists devices, sources and integration items', () => {
    const topo = topology({ entity_counts: { up: 12, degraded: 0, down: 0, unknown: 0, total: 12 } });
    expect(watchedSummary({ devices: [healthy], sources: [source(), source({ id: 2 })], topology: topo })).toBe(
      '1 device, 2 sources, 12 integration items',
    );
  });
});

describe('monitoringIssues (the Right now rows of Monitoring > Alerts)', () => {
  const devices: DeviceHealth[] = [
    healthy,
    unreachable,
    { host_id: 3, hostname: 'core-sw-3', poll_status: 'ok', if_down_count: 2 },
  ];
  const topo = topology({
    entity_counts: { up: 4, degraded: 1, down: 2, unknown: 0, total: 7 },
    problems: [problem(), problem({ entity_id: 't2', name: 'Tunnel D', state: 'degraded' })],
  });

  it('is the Dashboard rows of the monitoring keys, from the same code', () => {
    const dashboard = buildIssues(
      inputs({
        devices,
        topology: topo,
        alerts: [{ severity: 'critical', hostname: 'edge-rtr-1', message: 'down' }],
        criticalAlertCount: 4,
        backups: [{ id: 1, host_id: 1, hostname: 'core-sw-1', captured_at: new Date().toISOString(), status: 'failed' }],
        sources: [source({ status: 'failed', message: 'API key rejected' })],
      }),
    );
    const expected = dashboard.filter((i) => MONITORING_ISSUE_KEYS.includes(i.key));
    const rows = monitoringIssues(devices, topo);
    // Same rows, in the same order, with the same counts, labels and items;
    // the critical alerts, backups and sources rows are left out.
    expect(rows.map((i) => i.key)).toEqual(expected.map((i) => i.key));
    expect(rows.map((i) => i.key)).toEqual(
      expect.arrayContaining(['devices-down', 'interfaces-down', 'topology-down', 'topology-degraded']),
    );
    expect(rows.map((i) => i.key)).not.toEqual(
      expect.arrayContaining([expect.stringMatching(/^(alerts|backups|sources)-/)]),
    );
    rows.forEach((row, n) => {
      expect(row).toMatchObject({
        count: expected[n].count,
        label: expected[n].label,
        items: expected[n].items,
        severity: expected[n].severity,
        action: expected[n].action,
      });
    });
  });

  it('opens the Monitoring list of what each device row counts, the integration rows as they are', () => {
    const rows = monitoringIssues(devices, topo);
    const byKey = Object.fromEntries(rows.map((i) => [i.key, i.target]));
    expect(byKey['interfaces-down']).toEqual({ to: '/monitoring/devices/interfaces?kind=counted' });
    expect(byKey['devices-down']).toEqual({ to: '/monitoring?problems=1' });
    expect(byKey['topology-down']).toEqual({ to: topologyAvailabilityLink(null, { state: 'down' }) });
    expect(byKey['topology-degraded']).toEqual({ to: '/monitoring/availability/integrations?state=degraded' });
  });

  it('is empty when nothing is down or degraded', () => {
    expect(monitoringIssues([healthy], topology())).toEqual([]);
    expect(monitoringIssues([], undefined)).toEqual([]);
  });
});
