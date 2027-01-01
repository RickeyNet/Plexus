// The monitoring UX rules as tests (agent-index/frontend/monitoring-ux.md):
// every surface of the guide's surface map, rendered without a DOM with
// invented data, checked against
//   rule 1: each device name is a link to its device page,
//   rule 2: each problem row carries its reason line,
//   rule 5: each count links to the list it counts,
//   rule 8: each clickable row is wired through clickableProps and takes Enter.
// One table (SURFACES) drives the checks. The last test fails when a
// component under pages/Monitoring/ that names a device (DeviceLink,
// devicePath or a hostname) is in no surface of the table: add its surface
// (or the surface that renders it) to SURFACES. For scroll and dialog
// interactions, see the Inventory and Meraki browser journeys.
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { KeyboardEvent, ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter, Route, Routes } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { DeviceHealth } from '@/api/dashboard';
import type { DesignCheck } from '@/api/designChecks';
import type { InventoryGroupFull } from '@/api/inventory';
import type { MerakiNodeDetails } from '@/api/meraki';
import type { HostHealth, MonitoringPoll, TopologyAvailabilityEntity } from '@/api/monitoring';
import type { RunningCheck } from '@/api/runningChecks';
import type { TopologyNode } from '@/api/topology';
import type { DashboardLinkAccess } from '@/pages/Dashboard/dashboardLinks';
import { CriticalIssuesBanner } from '@/pages/Dashboard/CriticalIssuesBanner';
import { GroupHealthPanel } from '@/pages/Dashboard/GroupHealthPanel';
import { StatRings } from '@/pages/Dashboard/StatRings';
import { DeviceHealthHeader } from '@/pages/DeviceDetail/DeviceHealthHeader';
import { HostDependencies } from '@/pages/DeviceDetail/HostDependencies';
import { TimelineTab } from '@/pages/DeviceDetail/TimelineTab';
import { Inventory } from '@/pages/Inventory/Inventory';
import { NodeDetails } from '@/pages/Topology/NodeDetails';

import { AlertDetail } from './AlertDetail';
import { AlertFeedPanel } from './AlertFeedPanel';
import { AlertsTab } from './AlertsTab';
import { AvailabilityTab } from './AvailabilityTab';
import { CapacityTab } from './CapacityTab';
import { CertificatesTab } from './CertificatesTab';
import { DeviceDefinitionsTab } from './DeviceDefinitionsTab';
import { DevicesTab } from './DevicesTab';
import { DownInterfacesTab } from './DownInterfacesTab';
import { EventsTab } from './EventsTab';
import { GroupingTestResults } from './GroupingTestResults';
import { IncidentDetail } from './IncidentDetail';
import { PathTestsTab } from './PathTestsTab';
import { ProbesTab } from './ProbesTab';
import { RouteSnapshotsModal } from './RouteSnapshotsModal';
import { RuleAlertCount } from './RuleAlertCount';
import { RuleTestResults } from './RuleTestResults';
import { DesignCheckModal } from './DesignCheckModal';
import { DesignCheckResultsModal } from './DesignCheckResultsModal';
import { RunningCheckResultsModal } from './RunningCheckResultsModal';
import { ScopeLabel } from './ScopeLabel';
import { SecurityTab } from './SecurityTab';
import { ServiceListTab } from './ServiceListTab';
import { SlaTab } from './SlaTab';
import { TopologyEntitiesView } from './TopologyEntitiesView';
import { TopologyEntityDetail } from './TopologyEntityDetail';
import { WirelessClientsTab } from './WirelessClientsTab';
import { WirelessTab } from './WirelessTab';
import { EMPTY_FEED_FILTER, type AlertFeedRow } from './alertFeed';
import { tunnelEntity } from './topologyEntitiesTesting';

// ── rule 8: every clickableProps call, with a spy in place of its action ────

const clicks = vi.hoisted(() => ({ made: [] as { activate: () => void; onKeyDown: (e: KeyboardEvent<HTMLElement>) => void }[] }));

vi.mock('@/lib/clickable', async (importOriginal) => {
  const real = await importOriginal<typeof import('@/lib/clickable')>();
  return {
    ...real,
    clickableProps: (...[, options]: Parameters<typeof real.clickableProps>) => {
      const activate = vi.fn();
      const props = real.clickableProps(activate, options);
      clicks.made.push({ activate, onKeyDown: props.onKeyDown });
      return props;
    },
  };
});

// ── rule 5: a count tile is a button that navigates; record both ───────────

const tiles = vi.hoisted(() => ({ made: [] as { label: ReactNode; value: ReactNode; onClick?: () => void }[], navigated: [] as unknown[] }));

vi.mock('@/components/StatTile', async (importOriginal) => {
  const real = await importOriginal<typeof import('@/components/StatTile')>();
  return {
    ...real,
    StatTile: (props: Parameters<typeof real.StatTile>[0]) => {
      tiles.made.push({ label: props.label, value: props.value, onClick: props.onClick });
      return real.StatTile(props);
    },
  };
});
vi.mock('react-router', async (importOriginal) => ({
  ...(await importOriginal<typeof import('react-router')>()),
  useNavigate: () => (to: unknown) => {
    tiles.navigated.push(to);
  },
}));

// ── shared mocks: no DOM, no canvas, no server ───────────────────────────────

const { query, idle } = vi.hoisted(() => ({
  query: (data: unknown) => ({ data, isPending: false, isLoading: false, isFetching: false, isError: false, error: null, refetch: () => {} }),
  idle: () => ({ mutate: () => {}, mutateAsync: async () => ({}), isPending: false, reset: () => {} }),
}));

// Give the real virtualizer a viewport for the static render. The browser
// journey tests mounting rows after scrolling an actual viewport.
vi.mock('@tanstack/react-virtual', async (importOriginal) => {
  const real = await importOriginal<typeof import('@tanstack/react-virtual')>();
  return {
    ...real,
    useVirtualizer: (options: Parameters<typeof real.useVirtualizer>[0]) =>
      real.useVirtualizer({ ...options, initialRect: { width: 800, height: 480 } }),
  };
});

vi.mock('@/components/Modal', () => ({
  Modal: ({ isOpen, title, children, footer }: { isOpen?: boolean; title?: string; children: ReactNode; footer?: ReactNode }) =>
    isOpen === false ? null : (
      <div role="dialog">
        <h3>{title}</h3>
        {children}
        {footer}
      </div>
    ),
}));
vi.mock('@/components/DialogProvider-context', () => ({ useDialogs: () => ({ confirm: async () => true, alert: async () => {} }) }));
vi.mock('@/components/Pager', () => ({ Pager: () => null }));
vi.mock('@/components/ChangelogPanel', () => ({ ChangelogPanel: () => null }));
vi.mock('@/lib/echart', () => ({ TimeSeriesChart: () => null, BarChart: () => null, GaugeChart: () => null, HeatmapChart: () => null }));
vi.mock('@/lib/useDebouncedValue', () => ({ useDebouncedValue: (v: unknown) => v }));
vi.mock('@/pages/Deployments/DeploymentCorrelationModal', () => ({ DeploymentCorrelationModal: () => null }));
vi.mock('@/pages/DeviceDetail/AlertCorrelationModal', () => ({ AlertCorrelationModal: () => null }));
const auth = vi.hoisted(() => ({ inventoryOnly: false }));
vi.mock('@/api/auth', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/auth')>()),
  useAuthStatus: () => query(auth.inventoryOnly
    ? { authenticated: true, role: 'user', feature_access: ['inventory'] }
    : { authenticated: true, role: 'admin', feature_access: [] }),
}));
vi.mock('@/api/compliance', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/compliance')>()),
  useInventoryGroups: () => ({ data: [{ id: 4, name: 'site-a', hosts: [] }] }),
}));
vi.mock('@/api/inventory', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/inventory')>()),
  useHostOptions: () => query([]),
  useInventoryGroupsFull: () => query([INVENTORY_GROUP]),
  useSnmpProfiles: () => query([]),
  useGroupSnmpAssignments: () => query({}),
}));
vi.mock('@/api/meraki', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/meraki')>()),
  useMerakiNodeDetails: () => query(MERAKI_DETAILS),
}));

// ── invented data ────────────────────────────────────────────────────────────
// Every device is in 192.0.2.0/24 or 198.51.100.0/24 and under example.com.

const ALERT_REASON = {
  kind: 'alert' as const,
  severity: 'warning',
  since: null,
  message: 'CPU 95%',
  subject: null,
  alert_id: 41,
  alert_type: 'threshold',
  metric: 'cpu',
  value: 95,
  threshold: 90,
  rule_id: 3,
  rule_name: 'High CPU',
  acknowledged: false,
};

const POLL: MonitoringPoll = {
  host_id: 8,
  hostname: 'core-rt-02.example.com',
  ip_address: '192.0.2.10',
  device_type: 'cisco_ios',
  if_up_count: 4,
  if_down_count: 0,
  if_admin_down: 0,
  vpn_tunnels_up: 0,
  vpn_tunnels_down: 0,
  route_count: 3,
  poll_status: 'ok',
  health: { state: 'warning', top_reason: ALERT_REASON, reason_count: 1, alerts_open: 2, alerts_acked: 0, suppressed: false, maintenance: false },
};

const ALERT = {
  id: 11,
  host_id: 7,
  hostname: 'edge-rtr-02.example.com',
  ip_address: '198.51.100.2',
  metric: 'cpu',
  severity: 'warning',
  message: 'CPU 95%',
  acknowledged: false,
  reason: ALERT_REASON,
};

const ALERT_DETAIL = {
  alert: {
    id: 42,
    host_id: 7,
    hostname: 'edge-rtr-02.example.com',
    alert_type: 'threshold',
    metric: 'cpu',
    severity: 'critical',
    message: "Rule 'Branch CPU high': cpu = 92.0 >= 85.0",
    value: 92,
    threshold: 85,
    dedup_key: '7:cpu:rule:4',
    acknowledged: false,
    created_at: '2026-01-02 03:04:05',
    last_seen_at: '2026-01-02 03:09:05',
    occurrence_count: 2,
    rule_id: 4,
    cleared_at: null,
    still_active: 1,
  },
  host: { host_id: 7, hostname: 'edge-rtr-02.example.com', ip_address: '198.51.100.2', device_type: 'cisco_ios', group_id: 3, group_name: 'Branch routers' },
  rule: { id: 4, name: 'Branch CPU high', metric: 'cpu', operator: '>=', value: 85, severity: 'warning' },
};

const AP = {
  id: 2,
  source: 'snmp',
  vendor: 'cisco',
  host_id: 3,
  org_ref: null,
  controller: 'wlc-01.example.com',
  name: 'ap-hall',
  mac: '00:11:22:33:44:02',
  model: 'AP-EXAMPLE',
  serial: 'SN2',
  location: 'Floor 2',
  network: '',
  state: 'down',
  raw_status: 'not joined',
  missing: false,
  clients: 0,
  radios: [],
  max_utilization: 20,
  joined_seconds: 0,
  alerting: ['down'],
  first_seen: null,
  last_seen: null,
  state_since: null,
};

const CONTROLLER = {
  key: 'host:3',
  source: 'snmp',
  host_id: 3,
  org_ref: null,
  name: 'wlc-01.example.com',
  vendor: 'cisco',
  result: 'ok',
  message: '',
  read_at: null,
  aps_total: 1,
  aps_joined: 0,
  aps_down: 1,
  clients: 0,
  max_utilization: 20,
};

const CERT = {
  key: 'scan:12',
  id: 12,
  source: 'scan',
  host_id: 9,
  hostname: 'fw-edge-01.example.com',
  ip_address: '192.0.2.20',
  port: 443,
  name: '',
  location: '',
  notes: '',
  status: 'ok',
  detail: '',
  subject: 'CN=fw-edge-01.example.com',
  common_name: 'fw-edge-01.example.com',
  issuer: 'CN=Example CA',
  issuer_common_name: 'Example CA',
  sans: [],
  serial: '01',
  signature_algorithm: 'sha256WithRSAEncryption',
  signature_hash: 'sha256',
  key_type: 'RSA',
  key_bits: 2048,
  not_before: '2026-01-01 00:00:00',
  not_after: '2026-03-20 00:00:00',
  days_left: 9,
  tier: 'critical',
  fingerprint_sha256: 'ab'.repeat(32),
  trusted: true,
  self_signed: false,
  name_matches: true,
  weak: [],
  covered_by: '',
  first_seen_at: null,
  last_seen_at: null,
  last_checked_at: null,
  changed_at: null,
  created_by: '',
  read_only: false,
};

const SYSLOG_EVENT = {
  id: 41,
  received_at: '2026-12-01 10:00:00',
  host_id: 17,
  hostname: 'core-sw1.example.com',
  source_ip: '192.0.2.17',
  severity: 'error',
  event_type: 'syslog',
  message: '%BGP-5-ADJCHANGE: neighbor 203.0.113.2 Down',
  in_inventory: true,
  alert: { id: 512, rule_key: 'bgp_neighbor', rule_name: 'BGP neighbor down', rule_source: 'syslog', severity: 'critical', acknowledged: false },
};

const SECURITY_EVENT = {
  id: 1,
  provider: 'opnsense',
  org_ref: 3,
  source_name: 'Edge',
  host_id: 18,
  hostname: 'fw-edge-1.example.com',
  kind: 'ids_alert',
  occurred_at: '2026-12-01 10:00:00',
  received_at: '2026-12-01 10:00:30',
  severity: 'critical',
  priority: 1,
  signature_id: 9100001,
  signature: 'EXAMPLE Trojan beacon',
  category: 'trojan-activity',
  action: 'blocked',
  protocol: 'TCP',
  src_ip: '192.0.2.10',
  src_port: 40000,
  dest_ip: '203.0.113.10',
  dest_port: 443,
  interface: 'igb0',
  flow_id: '1234',
  app_proto: 'tls',
  in_inventory: true,
  alert: { id: 77, rule_key: 'ids_alert', rule_name: 'IDS alert per signature', rule_source: 'security_event', severity: 'critical', acknowledged: false },
};

const SLA_MISSED = {
  target_id: 9,
  target_name: 'Core uptime',
  host_id: 1,
  hostname: 'core-sw-1.example.com',
  metric: 'uptime',
  value: 99.12,
  target_value: 99.9,
  warning_value: 99,
  status: 'warn',
  sample_count: 700,
  window_days: 30,
  window_start: '2026-11-11 00:00:00',
  window_end: '2026-12-11 00:00:00',
  evaluated_at: '2026-12-11 00:00:00',
  status_since: '2026-12-10 00:00:00',
};

const ENTITY: TopologyAvailabilityEntity = tunnelEntity(1, { host_id: 5 });

const PROBE = {
  id: 2,
  name: 'B database port',
  probe_type: 'tcp',
  target: '192.0.2.20',
  port: 5432,
  host_id: 5,
  hostname: 'db-1.example.com',
  enabled: true,
  interval_seconds: 60,
  timeout_seconds: 5,
  failures_to_alert: 2,
  severity: 'critical',
  latency_warn_ms: null,
  options: {},
  status: 'down',
  status_since: '2026-11-30T10:00:00Z',
  last_checked_at: '2026-11-30T10:05:00Z',
  last_latency_ms: null,
  last_packet_loss_pct: null,
  last_detail: 'connection refused',
  consecutive_failures: 3,
  cert_expires_at: null,
  created_by: 'admin',
  created_at: '2026-11-30T09:00:00Z',
  updated_at: '2026-11-30T09:00:00Z',
};

const PATH_TEST = {
  id: 4,
  name: 'D branch',
  target: '198.51.100.10',
  host_id: 7,
  hostname: 'branch-rtr-1.example.com',
  protocol: 'icmp',
  port: null,
  max_hops: 30,
  interval_seconds: 900,
  enabled: true,
  alert_on_change: true,
  latency_warn_ms: null,
  failures_to_alert: 2,
  status: 'error',
  status_since: '2026-11-30T08:00:00Z',
  last_run_at: '2026-11-30T10:00:00Z',
  last_rtt_ms: null,
  last_hop_count: 2,
  last_error: 'traceroute timed out',
  last_changed_at: null,
  hops: [
    { ttl: 1, address: '192.0.2.1', host_id: 12, hostname: 'core-sw-9.example.com', rtt_ms: 1.2, loss_pct: 0 },
    { ttl: 2, address: null, host_id: null, hostname: null, rtt_ms: null, loss_pct: 100 },
  ],
  created_by: 'admin',
  created_at: '2026-11-30T07:00:00Z',
  updated_at: '2026-11-30T07:00:00Z',
};

const SERVICE = {
  id: 3,
  name: 'Charlie down',
  description: '',
  enabled: true,
  status: 'down',
  status_since: '2026-11-30T08:00:00Z',
  members: [{ id: 4, member_type: 'host', host_id: 12, hostname: 'edge-rtr-1.example.com', if_name: '', probe_id: null, probe_name: null, group_name: '', state: 'down', detail: '' }],
  sla: { uptime_target_pct: null, uptime_warning_pct: null, latency_target_ms: null, latency_warning_ms: null, window_days: 30 },
  sla_status: { uptime: { status: 'no_data', value: null }, latency: { status: 'no_data', value: null } },
  availability: { days: 30, uptime_pct: 99.5, latency_avg_ms: 12.4, packet_loss_avg_pct: null, down_seconds: 0, degraded_seconds: 0, unknown_seconds: 0 },
  created_by: 'admin',
  created_at: '2026-11-30T07:00:00Z',
  updated_at: '2026-11-30T07:00:00Z',
};

const HOST_HEALTH: HostHealth = {
  host_id: 5,
  state: 'warning',
  reachability: 'up',
  reasons: [{ ...ALERT_REASON, alert_id: 12, rule_name: 'Branch CPU high', value: 93, threshold: 85, metric: 'cpu_percent', message: 'CPU high' }],
  alerts_open: 1,
  alerts_open_worst: 'warning',
  alerts_acked: 0,
  alerts_acked_worst: null,
  suppressed: false,
  suppressed_metrics: [],
  maintenance: [],
};

const INVENTORY_GROUP: InventoryGroupFull = {
  id: 4, name: 'site-a', path: 'site-a', depth: 0, parent_id: null,
  hosts: [{ id: 44, hostname: 'access-sw-44.example.com', ip_address: '192.0.2.44', device_type: 'cisco_ios' }],
};

const MERAKI_NODE = {
  id: 'meraki:1:example-mx', label: 'branch-mx.example.com', in_inventory: false,
  meraki: { provider: 'meraki', org_ref: 1, node_id: 'example-mx', site_id: 'branch', site_name: 'Branch', kind: 'appliance', status: 'online' },
} satisfies TopologyNode;

const MERAKI_DETAILS: MerakiNodeDetails = {
  provider: 'meraki', node_id: MERAKI_NODE.meraki.node_id, label: MERAKI_NODE.label,
  kind: 'appliance', model: 'MX', status: 'online', generated_at: '2026-12-01T00:00:00Z', site_name: 'Branch',
  sections: [{ title: 'Device', kind: 'kv', rows: [['LAN IP', '192.0.2.45']] }],
  site_sections: [], site_addressing: [],
};

const DASHBOARD_DEVICES: DeviceHealth[] = [
  { host_id: 21, hostname: 'core-sw-21.example.com', poll_status: 'ok', cpu_percent: 97, group_id: 4, group_name: 'site-a' } as DeviceHealth,
  { host_id: 22, hostname: 'edge-rtr-22.example.com', poll_status: 'error', group_id: 4, group_name: 'site-a' } as DeviceHealth,
];

// ── the API modules, mocked with the data above ──────────────────────────────

vi.mock('@/api/monitoring', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/monitoring')>()),
  useMonitoringPolls: () => query({ polls: [POLL], total: 1 }),
  useMonitoringSummary: () =>
    query({ monitored_hosts: 12, interfaces_up: 40, interfaces_down: 3, vpn_tunnels_up: 2, vpn_tunnels_down: 1, open_alerts: 5 }),
  useMonitoringAlerts: () => query({ alerts: [ALERT], total: 1 }),
  useMonitoringAlert: () => query(ALERT_DETAIL),
  useMonitoringRouteSnapshots: () => query([]),
  useProblemTopology: () => query({ nodes: [], links: [], total: 0, limit: 150, truncated: false, omitted: 0 }),
  useMonitoringIncident: () =>
    query({
      incident: {
        id: 5,
        group_key: 'site:2',
        cause: 'site',
        site_id: 2,
        site_name: 'Branch East',
        root_host_id: 7,
        root_hostname: 'edge-rtr-02.example.com',
        title: 'edge-rtr-02.example.com down at Branch East',
        severity: 'critical',
        alert_count: 1,
        state: 'open',
        opened_at: '2026-12-01 10:00:00',
        last_alert_at: '2026-12-01 10:00:00',
        resolved_at: null,
        alerts: 1,
        unresolved_alerts: 1,
        hosts: 1,
      },
      alerts: [ALERT],
    }),
  useAcknowledgeAlert: idle,
  useBulkAcknowledgeAlerts: idle,
  useAcknowledgeMatchingAlerts: idle,
  useSyslogEvents: () => query({ events: [SYSLOG_EVENT] }),
  useSyslogEvent: () => query({ ...SYSLOG_EVENT, facility: '23', facility_name: 'local7', transport: 'tcp', raw: '', decoded: null }),
  useAvailabilitySummary: () =>
    query({
      host_count: 1,
      currently_down: 1,
      avg_uptime_pct: 98,
      total_outages: 1,
      hosts: [{ host_id: 1, hostname: 'core-sw-1.example.com', ip_address: '192.0.2.10', uptime_pct: 98, current_state: 'offline', outage_count: 1 }],
    }),
  useAvailabilityOutages: () =>
    query({ outages: [{ id: 7, host_id: 1, hostname: 'core-sw-1.example.com', entity_type: 'host', entity_id: '', down_at: '2026-12-01 10:00:00', up_at: null }] }),
  useAvailabilityTransitions: () => query({ transitions: [] }),
  useSlaSummary: () =>
    query({
      avg_uptime_pct: 99.12,
      avg_latency_ms: 20,
      avg_jitter_ms: 2,
      avg_packet_loss_pct: 0,
      mttr_minutes: 12.5,
      mttd_minutes: 3,
      total_alerts: 1,
      resolved_alerts: 1,
      hosts: [{ host_id: 1, hostname: 'core-sw-1.example.com', ip_address: '192.0.2.10', uptime_pct: 99.12, sla_status: 'warn' }],
    }),
  useSlaCompliance: () => query([SLA_MISSED]),
  useSlaComplianceHistory: () => query([]),
  useSlaHostDetail: () => query(undefined),
  useTopologyEntityDetail: () =>
    query({
      period_days: 7,
      window_start: '2026-12-01 00:00:00',
      window_end: '2026-12-08 00:00:00',
      entity: ENTITY,
      sla: [],
      host: { id: 5, hostname: 'branch-fw-1.example.com', ip_address: '192.0.2.5' },
      alerts: [],
    }),
  useTopologyAvailabilityOutages: () => query({ outages: [] }),
  useTopologyAvailabilityTransitions: () => query({ transitions: [] }),
  useTopologyEntityMetrics: () => query({ samples: [], summary: {} }),
  useMuteTopologyEntity: idle,
  useUnmuteTopologyEntity: idle,
  useBulkMuteTopologyEntities: idle,
  useBulkUnmuteTopologyEntities: idle,
  useCapacityPlanning: () =>
    query({
      metric: 'cpu_percent',
      range: '90d',
      count: 1,
      data: [{ host_id: 3, hostname: 'core-sw-3.example.com', period_start: '2026-12-01 00:00:00', val_avg: 60 }],
      per_host: [
        {
          host_id: 3,
          hostname: 'core-sw-3.example.com',
          trend: { slope: 0.3, intercept: 60 },
          projection: [],
          threshold_eta: { date: '2027-01-15', days_until: 34, current_value: 72 },
        },
      ],
    }),
  useInterfaceCapacity: () =>
    query({
      range: '90d',
      stat: 'p95',
      threshold: 80,
      fitted: 4,
      count: 1,
      limit: 50,
      truncated: false,
      interfaces: [
        {
          host_id: 35, hostname: 'wan-rt-35.example.com', if_index: 2, if_name: 'Gi0/2', if_speed_mbps: 100, days: 60,
          latest_value: 59, latest_day: '2026-12-13', peak_value: 62, current_value: 60, slope_per_day: 0.5,
          reached: false, days_until: 40, date: '2027-01-23',
        },
      ],
    }),
}));
vi.mock('@/api/deviceDetail', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/deviceDetail')>()),
  useHostHealth: () => query(HOST_HEALTH),
  useMetricQuery: () => query({ data: [] }),
  useInterfaceTimeSeries: () => query({ latest: [] }),
  useMonitoringAlerts: () =>
    query({ alerts: [{ id: 41, created_at: '2026-12-10 10:00:00', severity: 'critical', metric: 'cpu_percent', message: 'CPU 97% > 90%' }] }),
  useSyslogEvents: () => query({ events: [] }),
  useHostTransitions: () => query({ transitions: [] }),
}));
vi.mock('@/api/objectChanges', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/objectChanges')>()),
  useObjectChanges: () => query({ changes: [], total: 0 }),
}));
vi.mock('@/api/deployments', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/deployments')>()),
  useAlertCorrelation: () => query({ alert: {}, related_deployments: [], related_drift_events: [] }),
}));
vi.mock('@/api/hostDependencies', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/hostDependencies')>()),
  useHostDependencies: () =>
    query({
      host_id: 5,
      parents: [{ id: 31, hostname: 'dist-sw-31.example.com', ip_address: '192.0.2.31' }],
      hidden_parents: 0,
      group_parents: [],
      hidden_group_parents: 0,
      effective: 'host',
      dependants: [],
      hidden_dependants: 0,
      dependant_groups: [],
      hidden_dependant_groups: 0,
    }),
}));
vi.mock('@/api/downInterfaces', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/downInterfaces')>()),
  useDownInterfaces: () =>
    query({
      total: 1,
      interfaces: [
        {
          host_id: 6, hostname: 'dist-sw-6.example.com', group_name: 'site-a', if_name: 'Gi1/0/1', alias: 'uplink',
          kind: 'network', neighbor: '', never_monitored: false, flagged: false, since: '2026-11-20 08:00:00', writable: true,
        },
      ],
    }),
}));
vi.mock('@/api/wireless', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/wireless')>()),
  useWireless: () =>
    query({
      controllers: [CONTROLLER],
      access_points: [AP],
      settings: { enabled: true, interval_seconds: 300, util_threshold: 80, util_consecutive: 3, clients_threshold: 0, down_summary_min: 5 },
    }),
  useAccessPointHistory: () => ({ isPending: true, error: null, data: undefined }),
  useForgetAccessPoint: idle,
  useWirelessClients: () =>
    query({
      query: '',
      total: 1,
      clients: [
        {
          mac_address: '00:11:22:33:44:aa', ip_address: '192.0.2.10', ip6_address: '', name: 'laptop-01', manufacturer: '',
          vlan: 20, ssid: 'Corp', status: 'Online', source: 'meraki', org_ref: 1, org_name: '', network_name: 'HQ',
          first_seen: '', last_seen: '', ap_serial: '', ap_name: 'ap-lobby', ap_id: 2, ap_state: 'up', signal_dbm: -61,
          failures: null,
          wired: { host_id: 4, hostname: 'access-sw-4.example.com', port_name: 'Gi1/0/7', vlan: 20, last_seen: null },
        },
      ],
    }),
}));
vi.mock('@/api/certificates', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/certificates')>()),
  useCertificates: () => query({ certificates: [CERT], warning_days: 30, critical_days: 14, enabled: true }),
  useCertificateDetail: () => ({ isError: false, isPending: true, data: undefined }),
  useDeleteCertificate: idle,
}));
vi.mock('@/api/securityEvents', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/securityEvents')>()),
  useSecurityEvents: () =>
    query({
      events: [SECURITY_EVENT],
      total: 1,
      counts: { critical: 1, warning: 0, info: 0, unknown: 0, blocked: 1 },
      since: '',
      hours: 24,
      limit: 100,
      offset: 0,
    }),
}));
vi.mock('@/api/serviceMonitoring', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/serviceMonitoring')>()),
  useProbes: () => query({ probes: [PROBE] }),
  useProbeResults: () => query({ results: [] }),
  useCreateProbe: idle,
  useUpdateProbe: idle,
  useDeleteProbe: idle,
  useRunProbe: idle,
  useTestProbe: idle,
  usePathTests: () => query({ path_tests: [PATH_TEST], supported: true, unsupported_reason: '' }),
  usePathTestRuns: () => query({ runs: [] }),
  useCreatePathTest: idle,
  useUpdatePathTest: idle,
  useDeletePathTest: idle,
  useRunPathTest: idle,
  useServices: () => query({ services: [SERVICE] }),
  useService: () => query({ ...SERVICE, history: [], daily: [] }),
  useCreateService: idle,
  useUpdateService: idle,
  useDeleteService: idle,
  useEvaluateServices: idle,
}));
vi.mock('@/api/dhcpPools', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/dhcpPools')>()),
  useDhcpPools: () =>
    query({
      pools: [
        {
          id: 1,
          source: 'cisco_ios',
          source_label: 'Cisco IOS',
          host_id: 33,
          hostname: 'branch-rtr-33.example.com',
          dhcp_server_id: null,
          device_name: 'branch-rtr-33.example.com',
          site: '',
          pool_name: 'DATA',
          subnet: '192.0.2.0/24',
          address_range: '',
          vlan: '',
          size: 200,
          used: 190,
          free: 10,
          utilization_pct: 95,
          level: 'critical',
          level_since: null,
          first_seen_at: null,
          last_seen_at: null,
        },
      ],
      thresholds: { enabled: true, warning_pct: 80, critical_pct: 90, min_free: 5, min_size: 4, hysteresis_pct: 5 },
    }),
  useDhcpPoolHistory: () => query({ samples: [] }),
}));
vi.mock('@/api/runningChecks', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/runningChecks')>()),
  useRunningCheckResults: () => ({
    isPending: false,
    error: null,
    data: {
      check: { running: false },
      results: [
        {
          host_id: 41, hostname: 'core-sw-41.example.com', ip_address: '192.0.2.41', device_type: 'cisco_xe', status: 'fail', value: 1,
          detail: '1 BGP neighbor up, expected at least 2', run_on: 'schedule',
          checked_at: '2026-12-11T10:00:00Z', status_since: '2026-12-11T09:00:00Z',
        },
      ],
    },
  }),
}));
vi.mock('@/api/designChecks', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/designChecks')>()),
  useDesignCheckResults: () =>
    query({
      id: 6,
      evaluated: true,
      last_run_at: '2026-12-30T10:00:00Z',
      counts: { fail: 1, not_read: 0, excepted: 0, pass: 0 },
      results: [
        {
          subject_key: 'link:47:te1/0/1|48:te1/0/2', subject_kind: 'link', host_ids: [47, 48], result: 'fail',
          summary: 'Speed differs: 10000 and 1000 Mb/s', difference_key: 'speed:10000|1000',
          ends: [
            { host_id: 47, device: 'dist-sw-47.example.com', port: 'Te1/0/1', value: { speed_mbps: 10000, duplex: 'full' }, read_at: '2026-12-30T09:50:00Z', reason: '' },
            { host_id: 48, device: 'dist-sw-48.example.com', port: 'Te1/0/2', value: { speed_mbps: 1000, duplex: 'full' }, read_at: '2026-12-30T09:55:00Z', reason: '' },
          ],
          path: [], reply_path: [], to_confirm: false, absent_since: null,
          checked_at: '2026-12-30T10:00:00Z', status_since: '2026-12-29T10:00:00Z', differing_since: '2026-12-29T10:00:00Z',
        },
      ],
    }),
  useDesignCheckExceptions: () => query([]),
  useDesignCheckPreview: () =>
    query({
      devices: { count: 1, truncated: false, hosts: [{ id: 49, hostname: 'access-sw-49.example.com', ip_address: '192.0.2.49', group_name: 'site-a' }] },
      second_devices: null,
      warnings: [],
    }),
}));
vi.mock('@/api/deviceDefinitions', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/deviceDefinitions')>()),
  useDeviceDefinitions: () =>
    query({
      definitions: [
        {
          key: 'example_switch', title: 'Example switch', source: 'builtin', revision: 1, enabled: true, updated_at: null,
          based_on_revision: null, builtin_revision: 1, problem: null, types: ['example_switch'], active_types: ['example_switch'],
          replaced_by: {}, same_match: [],
        },
      ],
      hosts: [{ id: 46, hostname: 'access-sw-46.example.com', ip_address: '192.0.2.46', device_type: 'example_switch' }],
    }),
}));
vi.mock('@/api/qos', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/qos')>()),
  useQosTopDrops: () =>
    query({
      classes: [
        {
          host_id: 34,
          hostname: 'edge-rt-34.example.com',
          read_at: '2026-12-01 10:00:00',
          if_index: 2,
          if_name: 'GigabitEthernet0/0/1',
          if_type: 'main interface',
          interface: 'GigabitEthernet0/0/1',
          direction: 'output',
          policy: 'WAN-SHAPE',
          class: 'VOICE',
          parent: '',
          parent_policy: '',
          parent_class: '',
          path: 'WAN-SHAPE/VOICE',
          priority: true,
          priority_queue: true,
          policed: false,
          offered_bps: 50_000_000,
          post_bps: 48_000_000,
          drop_bps: 2_000_000,
          drop_pps: 10,
          drop_pct: 4,
          nobuf_drop_pps: 0,
          queue_depth_bytes: null,
          queue_discard_pps: null,
          police_conformed_bps: null,
          police_exceeded_bps: null,
          police_violated_bps: null,
          streak: 3,
          alerting: true,
          watched: true,
          labels: '{}',
        },
      ],
    }),
}));

// ── the surface table ────────────────────────────────────────────────────────

interface Surface {
  /** The surface map row: its URL (or tab) and what is rendered. */
  name: string;
  /** The component files the render covers, relative to src/pages/. */
  files: string[];
  /** The list (or the one view) the surface shows. */
  render: () => string;
  /** The row detail opened by its URL parameter, when it has one. */
  detail?: () => string;
  /** Rule 1: devices whose name must be a link to their device page. */
  devices?: { id: number; name: string }[];
  /** Rule 2: reason lines the list's problem rows carry (the list's text, tags stripped; not the detail's). */
  reasons?: (string | RegExp)[];
  /** Rule 5: counts that must be links to the list they count. */
  counts?: { href: string; text: string }[];
  /** Rule 5: count tiles (StatTile buttons) that must open the list they count. */
  tiles?: { label: string; value: number; href: string }[];
  /** Rule 8: the least number of rows wired through clickableProps. */
  clickable?: number;
}

const at = (url: string, node: ReactNode) =>
  renderToStaticMarkup(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter initialEntries={[url]}>{node}</MemoryRouter>
    </QueryClientProvider>,
  );

const FEED_ROW: AlertFeedRow = {
  key: 'APs went down',
  severity: 'warning',
  status: 'open',
  title: 'APs went down',
  message: '',
  subject: 'ap-lobby-01.example.com',
  where: 'Lobby',
  source: 'Example Org A',
  orgRef: 1,
  startedAt: '2026-11-20 08:00:00',
  lastAt: '2026-11-20 08:00:00',
  via: 'poll',
  alertVia: 'notification',
  muted: false,
  hostId: 35,
  searchText: 'aps went down',
};

const ALL_ACCESS: DashboardLinkAccess = { inventory: true, playbooks: true, jobs: true, topology: true, monitoring: true, floorPlan: true };

const RUNNING_CHECK = {
  id: 4, name: 'Peers up', read: 'neighbors', params: { protocol: 'bgp' }, operator: '>=', expected: 2,
} as RunningCheck;

const DESIGN_CHECK = {
  id: 6, revision: 1, name: 'Core trunks', description: '', enabled: true, kind: 'link_speed_duplex', params: { one_end: false },
  selection: { all: true }, second_selection: null, max_age_hours: 48, severity: 'warning', interval_minutes: 60, alert_not_read: false,
} as DesignCheck;

const SURFACES: Surface[] = [
  {
    name: '/monitoring (Devices)',
    files: ['Monitoring/DevicesTab.tsx'],
    render: () => at('/monitoring', <DevicesTab />),
    devices: [{ id: 8, name: 'core-rt-02.example.com' }],
    reasons: ['CPU 95%'],
    counts: [{ href: '/monitoring/alerts?host=8', text: '2 open alerts' }],
    tiles: [
      { label: 'Devices', value: 12, href: '/monitoring' },
      { label: 'IF Down', value: 3, href: '/monitoring/devices/interfaces' },
      { label: 'VPN Down', value: 1, href: '/monitoring?down=vpn_down' },
      { label: 'Open Alerts', value: 5, href: '/monitoring/alerts' },
    ],
    clickable: 1,
  },
  {
    name: '/monitoring/devices/interfaces',
    files: ['Monitoring/DownInterfacesTab.tsx'],
    render: () => at('/monitoring/devices/interfaces', <DownInterfacesTab />),
    devices: [{ id: 6, name: 'dist-sw-6.example.com' }],
    reasons: [/uplink.*Network link/],
  },
  {
    name: '/monitoring/devices/wireless (list and ?ap=)',
    files: ['Monitoring/WirelessTab.tsx', 'Monitoring/AccessPointTable.tsx', 'Monitoring/AccessPointHistoryModal.tsx'],
    render: () => at('/monitoring/devices/wireless', <WirelessTab />),
    detail: () => at('/monitoring/devices/wireless?ap=2', <WirelessTab />),
    devices: [{ id: 3, name: 'wlc-01.example.com' }],
    reasons: ['Down · controller reports "not joined" · alert open'],
    clickable: 2,
  },
  {
    name: '/monitoring/devices/clients',
    files: ['Monitoring/WirelessClientsTab.tsx'],
    render: () => at('/monitoring/devices/clients', <WirelessClientsTab />),
    devices: [{ id: 4, name: 'access-sw-4.example.com' }],
  },
  {
    name: '/monitoring/devices/certificates (list and ?cert=)',
    files: ['Monitoring/CertificatesTab.tsx', 'Monitoring/CertificateTable.tsx', 'Monitoring/CertificateDetailModal.tsx'],
    render: () => at('/monitoring/devices/certificates', <CertificatesTab />),
    detail: () => at('/monitoring/devices/certificates?cert=scan%3A12', <CertificatesTab />),
    devices: [{ id: 9, name: 'fw-edge-01.example.com' }],
    reasons: [/Expires on .+, in 9 days \(critical window\)/],
    clickable: 1,
  },
  {
    name: '/monitoring/alerts',
    files: ['Monitoring/AlertsTab.tsx'],
    render: () => at('/monitoring/alerts', <AlertsTab />),
    devices: [{ id: 7, name: 'edge-rtr-02.example.com' }],
    reasons: ['cpu 95 against 90'],
  },
  {
    name: '/monitoring/alerts/<id> (alert page)',
    files: ['Monitoring/AlertDetail.tsx', 'Monitoring/AlertPathMode.tsx'],
    render: () =>
      at(
        '/monitoring/alerts/42',
        <Routes>
          <Route path="/monitoring/alerts/:alertId" element={<AlertDetail />} />
        </Routes>,
      ),
    devices: [{ id: 7, name: 'edge-rtr-02.example.com' }],
  },
  {
    name: '/monitoring/alerts/<id> (Route Snapshots)',
    files: ['Monitoring/RouteSnapshotsModal.tsx'],
    render: () => at('/monitoring/alerts/42', <RouteSnapshotsModal hostId={7} hostname="edge-rtr-02.example.com" onClose={() => {}} />),
    devices: [{ id: 7, name: 'edge-rtr-02.example.com' }],
  },
  {
    name: '/monitoring/incidents/<id> (incident page)',
    files: ['Monitoring/IncidentDetail.tsx'],
    render: () =>
      at(
        '/monitoring/incidents/5',
        <Routes>
          <Route path="/monitoring/incidents/:incidentId" element={<IncidentDetail />} />
        </Routes>,
      ),
    devices: [{ id: 7, name: 'edge-rtr-02.example.com' }],
    reasons: ['cpu 95 against 90'],
  },
  {
    name: '/monitoring/alerts?source= (feed entries)',
    files: ['Monitoring/AlertFeedPanel.tsx', 'Monitoring/AlertSourceEntriesPanel.tsx'],
    render: () =>
      at(
        '/monitoring/alerts?source=meraki',
        <AlertFeedPanel
          title="Meraki alerts"
          description="Alerts from the dashboard."
          what="Meraki alerts"
          emptyText="No Meraki alerts."
          rows={[FEED_ROW]}
          filter={EMPTY_FEED_FILTER}
          onFilterChange={vi.fn()}
          query={{ isPending: false, error: null, refetch: vi.fn() } as never}
          includeResolved={false}
          onIncludeResolved={vi.fn()}
        />,
      ),
    devices: [{ id: 35, name: 'ap-lobby-01.example.com' }],
  },
  {
    name: '/monitoring/events (list and ?event=)',
    files: ['Monitoring/EventsTab.tsx', 'Monitoring/EventParts.tsx', 'Monitoring/EventDetailModal.tsx'],
    render: () => at('/monitoring/events', <EventsTab />),
    detail: () => at('/monitoring/events?event=41', <EventsTab />),
    devices: [{ id: 17, name: 'core-sw1.example.com' }],
    reasons: ['Alert #512: BGP neighbor down'],
    clickable: 1,
  },
  {
    name: '/monitoring/events/security (list and ?event=)',
    files: ['Monitoring/SecurityTab.tsx', 'Monitoring/SecurityEventDetailModal.tsx'],
    render: () => at('/monitoring/events/security', <SecurityTab />),
    detail: () => at('/monitoring/events/security?event=1', <SecurityTab />),
    devices: [{ id: 18, name: 'fw-edge-1.example.com' }],
    reasons: ['Alert #77: IDS alert per signature'],
    clickable: 1,
  },
  {
    name: '/monitoring/availability (list and ?host=)',
    files: ['Monitoring/AvailabilityTab.tsx', 'Monitoring/AvailabilityHostDetail.tsx'],
    render: () => at('/monitoring/availability', <AvailabilityTab />),
    detail: () => at('/monitoring/availability?host=1', <AvailabilityTab />),
    devices: [{ id: 1, name: 'core-sw-1.example.com' }],
    clickable: 2,
  },
  {
    name: '/monitoring/availability/integrations (entities and ?entity=)',
    files: ['Monitoring/TopologyEntitiesView.tsx', 'Monitoring/TopologyEntitiesTable.tsx', 'Monitoring/TopologyEntityDetail.tsx'],
    render: () =>
      at('/monitoring/availability/integrations', <TopologyEntitiesView entities={[ENTITY]} />),
    detail: () =>
      at(
        '/monitoring/availability/integrations',
        <TopologyEntityDetail entity={ENTITY} initial={ENTITY} days={7} onClose={() => {}} />,
      ),
    devices: [{ id: 5, name: 'branch-fw-1.example.com' }],
    reasons: ['Meraki reports the tunnel "down": down'],
    clickable: 1,
  },
  {
    name: '/monitoring/availability/sla',
    files: ['Monitoring/SlaTab.tsx'],
    render: () => at('/monitoring/availability/sla', <SlaTab />),
    devices: [{ id: 1, name: 'core-sw-1.example.com' }],
    reasons: ['Uptime 99.120% is 0.780% below the target 99.900% of Core uptime over 30 days'],
    clickable: 1,
  },
  {
    name: '/monitoring/services (list and ?service=)',
    files: ['Monitoring/ServiceListTab.tsx', 'Monitoring/ServiceDetailModal.tsx'],
    render: () => at('/monitoring/services', <ServiceListTab />),
    detail: () => at('/monitoring/services?service=3', <ServiceListTab />),
    devices: [{ id: 12, name: 'edge-rtr-1.example.com' }],
    reasons: ['Down: Required member edge-rtr-1.example.com down'],
    clickable: 1,
  },
  {
    name: '/monitoring/services/probes (list and ?probe=)',
    files: ['Monitoring/ProbesTab.tsx', 'Monitoring/ProbeResultsModal.tsx'],
    render: () => at('/monitoring/services/probes', <ProbesTab />),
    detail: () => at('/monitoring/services/probes?probe=2', <ProbesTab />),
    devices: [{ id: 5, name: 'db-1.example.com' }],
    reasons: ['connection refused'],
    clickable: 1,
  },
  {
    name: '/monitoring/services/path-tests (list and ?path_test=)',
    files: ['Monitoring/PathTestsTab.tsx', 'Monitoring/PathTestDetailModal.tsx', 'Monitoring/PathHopsTable.tsx'],
    render: () => at('/monitoring/services/path-tests', <PathTestsTab />),
    detail: () => at('/monitoring/services/path-tests?path_test=4', <PathTestsTab />),
    devices: [
      { id: 7, name: 'branch-rtr-1.example.com' },
      { id: 12, name: 'core-sw-9.example.com' },
    ],
    reasons: ['traceroute timed out'],
    clickable: 1,
  },
  {
    name: '/monitoring/capacity (estimates, interface estimates, DHCP pools, QoS drops)',
    files: [
      'Monitoring/CapacityTab.tsx',
      'Monitoring/InterfaceCapacityPanel.tsx',
      'Monitoring/DhcpPoolsPanel.tsx',
      'Monitoring/QosTopDropsPanel.tsx',
    ],
    render: () => at('/monitoring/capacity', <CapacityTab />),
    devices: [
      { id: 3, name: 'core-sw-3.example.com' },
      { id: 33, name: 'branch-rtr-33.example.com' },
      { id: 34, name: 'edge-rt-34.example.com' },
      { id: 35, name: 'wan-rt-35.example.com' },
    ],
    reasons: [
      'CPU % at 72% now, under the 80% threshold; the linear trend of the last 90 days reaches it on 2027-01-15, in 34 days.',
      'Utilization (95th percentile) at 60% now on the trend, rising 15% / 30 days; the linear trend of the last 90 days reaches the 80% threshold on 2027-01-23, in 40 days.',
      '95.0% used, at or over the critical 90%',
      /Dropped .+, 4\.0% of .+ offered/,
    ],
    clickable: 4,
  },
  {
    name: '/monitoring/configure (rule scope and open alert counts)',
    files: ['Monitoring/ScopeLabel.tsx', 'Monitoring/RuleAlertCount.tsx'],
    render: () =>
      at(
        '/monitoring/configure',
        <>
          <ScopeLabel hostId={36} hostName="edge-a.example.com" everything="All devices" />
          <RuleAlertCount counts={{ data: { by_rule: { '7': 3 }, by_metric: {} }, isPending: false }} rule={{ ruleId: 7 }} name="CPU high" />
        </>,
      ),
    devices: [{ id: 36, name: 'edge-a.example.com' }],
    counts: [{ href: '/monitoring/alerts?rule=7', text: '3 open' }],
  },
  {
    name: '/monitoring/configure (an alert rule\'s Test)',
    files: ['Monitoring/RuleTestResults.tsx'],
    render: () =>
      at(
        '/monitoring/configure',
        <RuleTestResults
          result={{
            metric: 'cpu',
            hours: 24,
            start: '2026-11-20 08:00:00+00:00',
            end: '2026-11-21 08:00:00+00:00',
            hosts: [
              {
                host_id: 37,
                hostname: 'core-b.example.com',
                samples: 288,
                firings: [{ started_at: '2026-11-20 09:00:00+00:00', ended_at: null, severity: 'critical', peak: 97, polls: 3 }],
              },
            ],
            hosts_truncated: false,
            samples_truncated: false,
            firing_hosts: 1,
            firings: 1,
          }}
        />,
      ),
    devices: [{ id: 37, name: 'core-b.example.com' }],
    reasons: ['Would have fired 1 time on 1 device'],
  },
  {
    name: '/monitoring/configure?kind=grouping (a grouping rule\'s Test)',
    files: ['Monitoring/GroupingTestResults.tsx'],
    render: () =>
      at(
        '/monitoring/configure?kind=grouping',
        <GroupingTestResults
          rule={{ title: 'Uplink lost', alert_a: 'interface_down', alert_b: 'bgp_down', relation: 'same_device', window_minutes: 5 }}
          result={{
            days: 7,
            alerts_a: 1,
            alerts_b: 1,
            alert_count: 2,
            group_count: 1,
            truncated: false,
            groups: [
              {
                title: 'Uplink lost',
                opened_at: '2026-11-20 09:00:00',
                severity: 'critical',
                hosts: 1,
                alert_count: 2,
                alerts: [
                  { id: 1, host_id: 38, hostname: 'edge-c.example.com', metric: 'interface_down', alert_type: 'threshold', rule_name: '', message: 'Port 1 is down', created_at: '2026-11-20 09:00:00' },
                ],
              },
            ],
          }}
        />,
      ),
    devices: [{ id: 38, name: 'edge-c.example.com' }],
  },
  {
    name: '/ (Dashboard: rings, group health, needs attention)',
    files: ['Dashboard/StatRings.tsx', 'Dashboard/GroupHealthPanel.tsx', 'Dashboard/CriticalIssuesBanner.tsx'],
    render: () =>
      at(
        '/',
        <>
          <StatRings hosts={2} playbooks={1} jobs={1} entities={{ up: 3, degraded: 0, down: 1, unknown: 0 }} access={ALL_ACCESS} />
          <GroupHealthPanel groups={[{ id: 4, name: 'site-a' }]} devices={DASHBOARD_DEVICES} />
          <CriticalIssuesBanner devices={DASHBOARD_DEVICES} alerts={[]} />
        </>,
      ),
    devices: [
      { id: 21, name: 'core-sw-21.example.com' },
      { id: 22, name: 'edge-rtr-22.example.com' },
    ],
    counts: [
      { href: '/inventory', text: 'Total Devices' },
      { href: '/monitoring/availability/integrations?state=down', text: '1 down' },
      { href: '/?devices=critical&group=4#dashboard-devices', text: '2 Critical / Down' },
    ],
  },
  {
    name: '/monitoring/configure?kind=state (Results of a check)',
    files: ['Monitoring/RunningCheckResultsModal.tsx'],
    render: () => at('/monitoring/configure?kind=state', <RunningCheckResultsModal check={RUNNING_CHECK} onClose={() => {}} />),
    devices: [{ id: 41, name: 'core-sw-41.example.com' }],
    reasons: ['1 BGP neighbor up, expected at least 2'],
  },
  {
    name: '/monitoring/configure?kind=design (Results of a check)',
    files: ['Monitoring/DesignCheckResultsModal.tsx'],
    render: () => at('/monitoring/configure?kind=design', <DesignCheckResultsModal check={DESIGN_CHECK} canWrite onClose={() => {}} />),
    devices: [
      { id: 47, name: 'dist-sw-47.example.com' },
      { id: 48, name: 'dist-sw-48.example.com' },
    ],
    reasons: ['Speed differs: 10000 and 1000 Mb/s'],
  },
  {
    name: '/monitoring/configure?kind=design (Edit a check: the devices covered now)',
    files: ['Monitoring/DesignCheckModal.tsx'],
    render: () => at('/monitoring/configure?kind=design', <DesignCheckModal check={DESIGN_CHECK} onClose={() => {}} />),
    devices: [{ id: 49, name: 'access-sw-49.example.com' }],
  },
  {
    name: '/monitoring/configure/device-definitions',
    files: ['Monitoring/DeviceDefinitionsTab.tsx'],
    render: () => at('/monitoring/configure/device-definitions', <DeviceDefinitionsTab />),
    devices: [{ id: 46, name: 'access-sw-46.example.com' }],
  },
  {
    name: '/inventory (virtualized host rows)',
    files: ['Inventory/Inventory.tsx'],
    render: () => at('/inventory', <Inventory />),
    devices: [{ id: 44, name: 'access-sw-44.example.com' }],
    // The group expander and the host row, independently of the name link.
    clickable: 2,
  },
  {
    name: '/devices/<id> (health header, dependencies, Timeline)',
    files: ['DeviceDetail/DeviceHealthHeader.tsx', 'DeviceDetail/HostDependencies.tsx', 'DeviceDetail/TimelineTab.tsx'],
    render: () =>
      at(
        '/devices/5/timeline',
        <>
          <DeviceHealthHeader hostId={5} />
          <HostDependencies hostId={5} />
          <TimelineTab hostId={5} latestPoll={{ if_details: [] }} />
        </>,
      ),
    devices: [{ id: 31, name: 'dist-sw-31.example.com' }],
    reasons: ['cpu_percent 93 against 85 · raised by alert rule "Branch CPU high"'],
    counts: [{ href: '/monitoring/alerts?host=5', text: '1 open alert' }],
  },
];

/**
 * Map rows rendered by no surface above, and why. A device-naming component
 * of pages/Monitoring/ may be listed here only when it names its device
 * through a part a surface renders.
 */
const NOT_RENDERED: Record<string, string> = {
  'Monitoring/AlertCommands.tsx': 'names its device only in the dialog title (a string), on the alert page whose device link is beside it',
  'Monitoring/RulesTab.tsx': 'names a rule scope device through ScopeLabel (rendered by /monitoring/configure); its host list is a picker',
  'Monitoring/RuleSettingsFields.tsx': 'names a syslog or trap rule scope device through ScopeLabel; its host list is a picker',
  'Monitoring/SuppressionsTab.tsx': 'names a suppression scope device through ScopeLabel; its host list is a picker',
  'Monitoring/SlaTargetsTab.tsx': 'names a target scope device through ScopeLabel; its host list is a picker',
  'Monitoring/OidProfileModal.tsx': 'its host list is the assignment picker of an OID profile; names no device otherwise',
  'Monitoring/OidWalkPanel.tsx': 'its host list is the picker of the device to walk; names no device otherwise',
  'Monitoring/RestPollerModal.tsx': 'its host list is the assignment picker of a REST poller; names no device otherwise',
  'Monitoring/RestPollersPanel.tsx': 'its host list is the picker of the device to test a REST poller on; names no device otherwise',
};

// ── the checks ───────────────────────────────────────────────────────────────

function decode(s: string): string {
  return s
    .replace(/&quot;/g, '"')
    .replace(/&#x27;/g, "'")
    .replace(/&lt;/g, '<')
    .replace(/&gt;/g, '>')
    .replace(/&amp;/g, '&');
}

/** Every link of the page: its target and its text. */
function links(html: string): { href: string; text: string }[] {
  return [...html.matchAll(/<a [^>]*href="([^"]*)"[^>]*>(.*?)<\/a>/gs)].map((m) => ({
    href: decode(m[1]),
    text: decode(m[2].replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim()),
  }));
}

/** The page's text, tags dropped. */
function text(html: string): string {
  return decode(html.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' '));
}

function isDevicePage(href: string, id: number): boolean {
  return new RegExp(`^/devices/${id}(?:[/?#]|$)`).test(href);
}

/** The surface's list and its detail, as one page. */
function renderSurface(s: Surface): string {
  clicks.made = [];
  tiles.made = [];
  tiles.navigated = [];
  return s.render() + (s.detail?.() ?? '');
}

beforeEach(() => {
  clicks.made = [];
  auth.inventoryOnly = false;
});

describe.each(SURFACES)('$name', (surface) => {
  it('rule 1: links each device name to its device page', () => {
    const found = links(renderSurface(surface));
    for (const d of surface.devices ?? []) {
      expect(found.some((l) => l.text === d.name && isDevicePage(l.href, d.id)), `${d.name} is a link to /devices/${d.id}`).toBe(true);
    }
  });

  it('rule 2: says why each problem row is listed', () => {
    const page = text(surface.render());
    for (const reason of surface.reasons ?? []) {
      if (typeof reason === 'string') expect(page).toContain(reason);
      else expect(page).toMatch(reason);
    }
  });

  it('rule 5: links each count to the list it counts', () => {
    const found = links(renderSurface(surface));
    for (const c of surface.counts ?? []) {
      expect(found.some((l) => l.href === c.href && l.text.includes(c.text)), `"${c.text}" links ${c.href}`).toBe(true);
    }
    for (const t of surface.tiles ?? []) {
      const tile = tiles.made.find((m) => m.label === t.label);
      expect(tile, `a ${t.label} tile`).toBeDefined();
      expect(tile?.value).toBe(t.value);
      expect(tile?.onClick, `the ${t.label} tile opens its list`).toBeTypeOf('function');
      tile?.onClick?.();
      expect(tiles.navigated.at(-1)).toBe(t.href);
    }
  });

  it('rule 8: every clickable row is focusable and takes Enter', () => {
    const html = renderSurface(surface);
    // A row styled as clickable is focusable from the keyboard.
    const styled = [...html.matchAll(/<(?:tr|div|li)\b[^>]*class="[^"]*\b(?:row|card)-clickable\b[^"]*"[^>]*>/g)].map((m) => m[0]);
    for (const tag of styled) expect(tag, 'a clickable row is focusable').toContain('tabindex="0"');
    expect(clicks.made.length).toBeGreaterThanOrEqual(surface.clickable ?? 0);
    expect(clicks.made.length).toBeGreaterThanOrEqual(styled.length);
    // Enter on the row itself runs its action; Enter on a control inside it does not.
    for (const c of clicks.made) {
      const row = {};
      c.onKeyDown({ key: 'Enter', target: {}, currentTarget: row, preventDefault: () => {} } as unknown as KeyboardEvent<HTMLElement>);
      expect(c.activate).not.toHaveBeenCalled();
      c.onKeyDown({ key: 'Enter', target: row, currentTarget: row, preventDefault: () => {} } as unknown as KeyboardEvent<HTMLElement>);
      expect(c.activate).toHaveBeenCalledTimes(1);
    }
  });
});

it('keeps the Inventory host row usable without showing a device link to an inventory-only user', () => {
  auth.inventoryOnly = true;
  const html = at('/inventory', <Inventory />);
  expect(html).toMatch(/<tr[^>]*class="row-clickable"[^>]*>[\s\S]*access-sw-44\.example\.com/);
  expect(links(html).some((l) => isDevicePage(l.href, 44))).toBe(false);
});

it('rule 4: links the Meraki-only topology pane to its entity, not to an inventory device', () => {
  const html = at('/topology', <NodeDetails
    node={MERAKI_NODE} edges={[]} allNodes={[MERAKI_NODE]} stpStateByPort={new Map()}
    onClose={vi.fn()} onAddToInventory={vi.fn()} onCategoryUpdated={vi.fn()}
  />);
  // Make sure the actual collected-details pane rendered alongside the link.
  expect(text(html)).toContain('LAN IP 192.0.2.45');
  expect(html).toMatch(/<button[^>]*>Expand<\/button>/);
  expect(links(html)).toContainEqual({
    href: '/monitoring/availability/integrations?entity=meraki%3A1%3Adevice%3Aexample-mx',
    text: 'Open branch-mx.example.com: state, why and history',
  });
  expect(links(html).some((l) => l.href.startsWith('/devices/'))).toBe(false);
});

// Every component file of pages/Monitoring/ (tests left out), as text.
const MONITORING_SOURCES = import.meta.glob(['./*.tsx', '!./*.test.tsx'], { query: '?raw', import: 'default', eager: true }) as Record<
  string,
  string
>;

/** A component that names a device: links one, builds its path or prints a hostname. */
const NAMES_A_DEVICE = /\bDeviceLink\b|\bdevicePath\(|\bhostname\b/;

describe('the surface table', () => {
  it('has every component under pages/Monitoring/ that names a device', () => {
    const covered = new Set([...SURFACES.flatMap((s) => s.files), ...Object.keys(NOT_RENDERED)]);
    const naming = Object.entries(MONITORING_SOURCES)
      .filter(([, source]) => NAMES_A_DEVICE.test(source))
      .map(([path]) => `Monitoring/${path.replace(/^\.\//, '')}`);
    expect(naming.length).toBeGreaterThan(20);
    expect(naming.filter((f) => !covered.has(f)), 'add these to a surface of SURFACES').toEqual([]);
  });

  it('names only files that exist, and lists a file under NOT_RENDERED only when it links no device itself', () => {
    for (const file of SURFACES.flatMap((s) => s.files).filter((f) => f.startsWith('Monitoring/'))) {
      expect(MONITORING_SOURCES[`./${file.slice('Monitoring/'.length)}`], file).toBeDefined();
    }
    for (const file of Object.keys(NOT_RENDERED)) {
      const source = MONITORING_SOURCES[`./${file.slice('Monitoring/'.length)}`];
      expect(source, file).toBeDefined();
      expect(source, `${file} links a device itself: give it a surface`).not.toMatch(/\bDeviceLink\b|\bdevicePath\(/);
    }
  });
});
