import { queryOptions, useMutation, useQueries, useQuery, useQueryClient } from '@tanstack/react-query';

import { pendingApsQueryOptions } from './apPlanner';
import { apiRequest } from './client';
import type { JobPermissionRule } from './jobs';
import type { HealthReason, HostHealth, HostHealthSummary } from './monitoring';
import { customBounds, rangeQuery } from '@/lib/timeRangeMap';

export interface DashboardStats {
  total_hosts?: number;
  total_playbooks?: number;
  total_jobs?: number;
}

export interface DashboardGroup {
  id: number;
  name: string;
}

/** Which down interfaces alert (Settings > Monitoring): every one, only the critical ones, or only the links between network devices. */
export type InterfaceDownScope = 'all' | 'critical' | 'network_links';

export interface DashboardMonitoring {
  /** How many unacknowledged alerts there are, all of them (`open_alerts` of the response lists the newest 50). */
  open_alerts?: number;
  /** Inventory devices in monitoring mode Off; absent from older servers. */
  off_hosts?: number;
  /** The interface down alert scope the device rows were counted with; absent from older servers. */
  interface_down_alert_scope?: InterfaceDownScope;
}

export interface DeviceHealth {
  host_id?: number;
  hostname?: string;
  ip_address?: string;
  group_id?: number;
  group_name?: string;
  model?: string;
  device_type?: string;
  poll_status?: string;
  cpu_percent?: number | null;
  memory_percent?: number | null;
  packet_loss_pct?: number | null;
  if_up_count?: number | null;
  if_down_count?: number | null;
  /**
   * The down interfaces the alert scope counts: `if_down_count`, or only the
   * critical ones with the scope `critical`, or the links between network
   * devices with `network_links`. Absent from older servers.
   */
  if_down_alert_count?: number | null;
  response_time_ms?: number | null;
  uptime_seconds?: number | null;
  polled_at?: string | null;
  /** The ping of the last poll; null when no ping ran. */
  icmp_alive?: boolean | number | null;
  icmp_rtt_ms?: number | null;
  /** Reported down: `down` (a root cause), `unreachable` (behind a down host), or "" when neither. */
  reachability?: 'down' | 'unreachable' | '';
  /** When the outage began (backend time), for a host reported down. */
  down_since?: string | null;
  /** For `unreachable`: the names of the down hosts it is behind. */
  unreachable_behind?: string[];
  /** Its state and top reason (`host_health.summary`); absent from older servers. */
  health?: HostHealthSummary;
}

export interface DashboardAlert {
  id?: number;
  severity?: string;
  /** Null for an alert of a probe, path test or vendor feed entry with no inventory host. */
  host_id?: number | null;
  hostname?: string | null;
  subject_kind?: string;
  subject_name?: string;
  message?: string;
  metric?: string;
  created_at?: string;
}

export interface TopologyStateCounts {
  up: number;
  degraded: number;
  down: number;
  unknown: number;
  /**
   * Muted entities that are down or degraded; the server leaves them out of
   * `down` / `degraded` (a muted up or unknown entity stays under its state).
   * Absent from older servers.
   */
  muted?: number;
}

/** A down or degraded entity an integration collects (site, uplink, tunnel...). */
export interface TopologyProblem {
  provider: string;
  provider_label: string;
  org_ref: number;
  org_name: string;
  entity_type: string;
  type_label: string;
  entity_id: string;
  name: string;
  site: string;
  host_id: number | null;
  state: 'down' | 'degraded';
  raw_status: string;
  /** When it entered its current state (UTC, no zone). */
  since: string | null;
}

/**
 * Current state of what the integrations collect. Present only for users with
 * the monitoring feature (it is the data of /api/availability/topology/*).
 */
/**
 * State counts of one entity type of one source. A Meraki, Cato, FMC, Panorama,
 * Appgate or OPNsense source's org_ref is its organization id; the AWS, Azure and GCP
 * accounts of one cloud share one org_ref (one discovery snapshot per cloud).
 */
export interface TopologySourceTypeCounts extends TopologyStateCounts {
  provider: string;
  org_ref: number;
  entity_type: string;
}

export interface DashboardTopology {
  entity_counts: TopologyStateCounts & { total: number };
  by_provider: Record<string, TopologyStateCounts>;
  /** One row per entity type each source has; absent from older servers. */
  by_source?: TopologySourceTypeCounts[];
  /** Every down / degraded entity; `problems` holds at most 50 of them. */
  problem_count: number;
  /** Down first, then degraded; the most recent change first within each. */
  problems: TopologyProblem[];
}

export interface DashboardResponse {
  stats?: DashboardStats;
  recent_jobs?: unknown[];
  groups?: DashboardGroup[];
  monitoring?: DashboardMonitoring;
  device_health?: DeviceHealth[];
  /** Hosts never polled (identity only); the Status panel lists them as Unknown. */
  unpolled_devices?: DeviceHealth[];
  /** The newest 50 unacknowledged alerts. */
  open_alerts?: DashboardAlert[];
  /** How many unacknowledged alerts are critical, all of them (open_alerts may list fewer). */
  critical_open_alerts?: number;
  topology?: DashboardTopology;
}

/**
 * How often the Dashboard refetches its summary and its panels while its
 * browser tab is visible. TanStack Query pauses an interval in a hidden tab
 * (refetchIntervalInBackground is off).
 */
export const DASHBOARD_REFRESH_MS = 60_000;

/** A query's `refetchInterval`: milliseconds, or false for none. */
export type RefetchInterval = number | false;

/**
 * GET /api/dashboard (the `dashboard` feature). `enabled` false for a caller
 * without it: another page reading the summary (Monitoring > Alerts) then
 * sends no request it would refuse. One cache entry for every caller.
 */
export function useDashboard(enabled = true) {
  return useQuery<DashboardResponse>({
    queryKey: ['dashboard'],
    queryFn: ({ signal }) => apiRequest('/dashboard', { signal }),
    refetchInterval: DASHBOARD_REFRESH_MS,
    enabled,
  });
}

// ── Checks row (GET /api/dashboard/checks) ─────────────────────────────────

/** Checks of one kind: `total` (enabled or not) and `disabled`; the state keys count the enabled ones. */
export interface CheckCounts {
  total: number;
  disabled: number;
}

export interface ServiceCheckCounts extends CheckCounts {
  up: number;
  degraded: number;
  down: number;
  unknown: number;
}

export interface ProbeCheckCounts extends CheckCounts {
  up: number;
  down: number;
  unknown: number;
}

export interface PathTestCheckCounts extends CheckCounts {
  reached: number;
  unreached: number;
  error: number;
  unknown: number;
}

/** Hosts per worst SLA status of their targets (the SLA tab's compliance strip). */
export interface SlaCheckCounts {
  met: number;
  warn: number;
  breach: number;
  no_data: number;
  /** Hosts with an evaluated target. */
  hosts: number;
  evaluated_at: string | null;
}

/** Tracked devices, and those with an open advisory alert (critical: critical or high). */
export interface SoftwareCheckCounts {
  tracked: number;
  with_open: number;
  with_critical: number;
}

/** Each section is absent when the caller lacks the feature of its page. */
export interface DashboardChecks {
  services?: ServiceCheckCounts;
  probes?: ProbeCheckCounts;
  path_tests?: PathTestCheckCounts;
  sla?: SlaCheckCounts;
  software?: SoftwareCheckCounts;
}

export function useDashboardChecks(enabled = true) {
  return useQuery<DashboardChecks>({
    queryKey: ['dashboard-checks'],
    queryFn: ({ signal }) => apiRequest('/dashboard/checks', { signal }),
    enabled,
    refetchInterval: DASHBOARD_REFRESH_MS,
  });
}

/**
 * Access points that need a location in the AP Planner, per site
 * (`GET /api/geo/aps/pending`). The planner shares the query, so a change
 * there refreshes the Needs attention row. Pass `enabled` from the
 * `floor-plan` feature.
 */
export function useDashboardPendingAps(enabled: boolean) {
  return useQuery({ ...pendingApsQueryOptions(), enabled, refetchInterval: DASHBOARD_REFRESH_MS });
}

// ── Network health (GET /api/monitoring/health-trend) ──────────────────────

export interface NetworkHealth {
  hours: number;
  start: string;
  end: string;
  /** Devices polled now that the caller reads. */
  hosts: number;
  /** Those with a stored health state. */
  known: number;
  /** Those `ok` now. */
  healthy: number;
  /** Percentage of `known` that is `ok` now; null when `known` is 0. */
  score: number | null;
  /** Devices per state now; `unknown` has no stored state yet. */
  current: Record<string, number>;
  /** Oldest first. `score` is null for a stretch with no stored state. */
  points: { at: string; score: number | null; hosts: number }[];
}

/** The network health figure and trend (the `monitoring` feature: pass `enabled` from it). */
export function useNetworkHealth(hours: number, enabled: boolean) {
  return useQuery<NetworkHealth>({
    queryKey: ['network-health', hours],
    queryFn: ({ signal }) => apiRequest(`/monitoring/health-trend?hours=${hours}`, { signal }),
    enabled,
    refetchInterval: DASHBOARD_REFRESH_MS,
  });
}

// ── Health by site or device type (GET /api/monitoring/health-rollup) ────────

/** A device of a bucket that is not `ok` now. */
export interface RollupFlaggedHost {
  host_id: number;
  hostname: string | null;
  ip_address: string | null;
  state: HostHealth['state'];
  /** When it changed to that state. */
  since: string;
  /** The top reason then; null when none was stored. */
  reason: HealthReason | null;
}

export interface HealthBucket {
  /** The site, or the device type's key; null for devices with no site. */
  id: number | string | null;
  name: string;
  hosts: number;
  /** Devices per state now; `unknown` has no stored state yet. */
  current: Record<string, number>;
  /** As `NetworkHealth.points`, for this bucket's devices. */
  points: NetworkHealth['points'];
  /** The devices `current` counts as not `ok`, worst first. */
  flagged: RollupFlaggedHost[];
}

export type HealthRollupBy = 'site' | 'device_type';

/** Health rolled up by site or device type, worst first (the `monitoring` feature). */
export function useHealthRollup(by: HealthRollupBy, hours: number) {
  return useQuery<{ buckets: HealthBucket[] }>({
    queryKey: ['health-rollup', by, hours],
    queryFn: ({ signal }) => apiRequest(`/monitoring/health-rollup?by=${by}&hours=${hours}`, { signal }),
    refetchInterval: DASHBOARD_REFRESH_MS,
  });
}

// ── Custom dashboards ──────────────────────────────────────────────────────

export interface DashboardVariable {
  name: string;
  type: 'group' | 'host';
  default?: string;
}

export interface DashboardPanel {
  id: number;
  dashboard_id: number;
  title: string;
  chart_type: string;
  metric_query_json: string;
  options_json?: string;
  grid_x: number;
  grid_y: number;
  grid_w: number;
  grid_h: number;
}

export interface CustomDashboard {
  id: number;
  name: string;
  description?: string;
  owner?: string;
  variables_json?: string;
  layout_json?: string;
  created_at?: string;
  updated_at?: string;
  panels?: DashboardPanel[];
  /** Whether the caller may change it (its owner or an admin); false when it is only shared with them. */
  can_edit?: boolean;
  /** Who else may view it; nothing named is nobody. Sent only to those who may change it. */
  shared_with?: JobPermissionRule;
}

interface DashboardsListResponse {
  dashboards: CustomDashboard[];
}

export function useCustomDashboards() {
  return useQuery<CustomDashboard[]>({
    queryKey: ['custom-dashboards'],
    queryFn: async ({ signal }) => {
      const data = await apiRequest<DashboardsListResponse | CustomDashboard[]>('/dashboards', { signal });
      return Array.isArray(data) ? data : (data?.dashboards ?? []);
    },
  });
}

export function useCustomDashboard(id: number | null) {
  return useQuery<CustomDashboard>({
    queryKey: ['custom-dashboard', id],
    queryFn: ({ signal }) => apiRequest(`/dashboards/${id}`, { signal }),
    // Ids start at 1: `/dashboards/0` or `/dashboards/NaN` (a route
    // parameter that is no number) has nothing to fetch.
    enabled: id != null && Number.isInteger(id) && id > 0,
  });
}

export interface DashboardCreatePayload {
  name: string;
  description?: string;
  variables_json?: string;
  layout_json?: string;
}

export function useCreateCustomDashboard() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (data: DashboardCreatePayload) =>
      apiRequest<CustomDashboard>('/dashboards', { method: 'POST', body: data }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['custom-dashboards'] }),
  });
}

/** The dashboard as an importable file (anyone who may open it). */
export function exportDashboard(id: number): Promise<Record<string, unknown>> {
  return apiRequest<Record<string, unknown>>(`/dashboards/${id}/export`);
}

/** Creates a private dashboard of the caller's from an exported file; nothing is stored when any part is refused. */
export function useImportDashboard() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (document: Record<string, unknown>) =>
      apiRequest<CustomDashboard>('/dashboards/import', { method: 'POST', body: document }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['custom-dashboards'] }),
  });
}

/** The access groups the caller may share a dashboard with (its owner or an admin only). */
export function useDashboardShareOptions(id: number) {
  return useQuery<{ groups: { id: number; name: string }[] }>({
    queryKey: ['custom-dashboard', id, 'share-options'],
    queryFn: ({ signal }) => apiRequest(`/dashboards/${id}/share-options`, { signal }),
  });
}

export function useShareDashboard(id: number) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (shared_with: JobPermissionRule) =>
      apiRequest<CustomDashboard>(`/dashboards/${id}`, { method: 'PUT', body: { shared_with } }),
    onSuccess: () =>
      Promise.all([
        qc.invalidateQueries({ queryKey: ['custom-dashboards'] }),
        qc.invalidateQueries({ queryKey: ['custom-dashboard', id] }),
      ]),
  });
}

export function useDeleteCustomDashboard() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: number) => apiRequest(`/dashboards/${id}`, { method: 'DELETE' }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['custom-dashboards'] }),
  });
}

export interface PanelPayload {
  title: string;
  chart_type: string;
  metric_query_json: string;
  grid_x?: number;
  grid_y?: number;
  grid_w: number;
  grid_h: number;
  options_json?: string;
}

export function useCreatePanel(dashboardId: number) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (data: PanelPayload) =>
      apiRequest<DashboardPanel>(`/dashboards/${dashboardId}/panels`, {
        method: 'POST',
        body: data,
      }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['custom-dashboard', dashboardId] }),
  });
}

export function useUpdatePanel(dashboardId: number) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ panelId, data }: { panelId: number; data: Partial<PanelPayload> }) =>
      apiRequest<DashboardPanel>(`/dashboards/${dashboardId}/panels/${panelId}`, {
        method: 'PUT',
        body: data,
      }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['custom-dashboard', dashboardId] }),
  });
}

export function useDeletePanel(dashboardId: number) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (panelId: number) =>
      apiRequest(`/dashboards/${dashboardId}/panels/${panelId}`, { method: 'DELETE' }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['custom-dashboard', dashboardId] }),
  });
}

// ── Metrics ────────────────────────────────────────────────────────────────

export interface MetricSample {
  hostname?: string;
  host_id?: number;
  sampled_at?: string;
  period_start?: string;
  val_avg?: number | null;
  value?: number | null;
}

/** Response of GET `/api/metrics/query`, newest rows first. */
export interface MetricsQueryResponse {
  metric: string;
  step: string;
  range: string;
  /** Bucket width of `data` in seconds when the server averaged raw samples; 0 otherwise. */
  bucket_seconds: number;
  count: number;
  /** The row cap of the query. */
  limit: number;
  /** True when the cap cut the oldest rows. */
  truncated: boolean;
  data: MetricSample[];
}

export interface MetricsQueryArgs {
  metric: string;
  host?: string;
  range?: string;
  step?: string;
  group?: number | null;
  enabled?: boolean;
  refetchInterval?: RefetchInterval;
}

export function useMetricsQuery({
  metric,
  host = '*',
  range = '6h',
  step = 'auto',
  group = null,
  enabled = true,
  refetchInterval = false,
}: MetricsQueryArgs) {
  return useQuery<MetricsQueryResponse>(metricsQueryOptions({ metric, host, range, step, group, enabled, refetchInterval }));
}

function metricsQueryOptions({
  metric,
  host = '*',
  range = '6h',
  step = 'auto',
  group = null,
  enabled = true,
  refetchInterval = false,
}: MetricsQueryArgs) {
  return {
    queryKey: ['metrics-query', metric, host, range, step, group],
    queryFn: ({ signal }: { signal: AbortSignal }): Promise<MetricsQueryResponse> => {
      const params = new URLSearchParams({ metric, host, ...rangeQuery(range), step });
      if (group != null) params.set('group', String(group));
      return apiRequest(`/metrics/query?${params.toString()}`, { signal });
    },
    enabled,
    refetchInterval,
  };
}

/** The samples of each extra metric of a multi-metric panel, in the order given (same query as the first metric). */
export function useExtraMetricsQueries(metrics: readonly string[], args: Omit<MetricsQueryArgs, 'metric'>) {
  return useQueries({ queries: metrics.map((metric) => metricsQueryOptions({ ...args, metric })) });
}

// ── Chart annotations ──────────────────────────────────────────────────────
// Mirrors legacy api.js getAnnotations() - deployment/config/alert event
// markers overlaid on custom-dashboard time-series charts.

export interface Annotation {
  timestamp: string;
  category?: string;
  title?: string;
  description?: string;
  user?: string;
  /** The inventory host the event names; null when it names none. */
  host_id?: number | null;
  /** Its name; null when the host is gone (the event is then not linked). */
  hostname?: string | null;
}

interface AnnotationsResponse {
  annotations?: Annotation[];
}

// Custom dates, else the preset back from now.
function annotationWindow(range: string): { start: Date; end: Date } {
  const custom = customBounds(range);
  if (custom) return custom;
  const end = new Date();
  return { start: new Date(end.getTime() - rangeToMs(range)), end };
}

// Legacy uses h/d only (app.js rangeToMs); default 24h, same as legacy.
function rangeToMs(range: string): number {
  const m = /^(\d+)([hd])$/.exec(range);
  if (!m) return 86_400_000;
  const units: Record<string, number> = { h: 3_600_000, d: 86_400_000 };
  return parseInt(m[1], 10) * units[m[2]];
}

export interface AnnotationsArgs {
  host?: string;
  range?: string;
  enabled?: boolean;
  refetchInterval?: RefetchInterval;
}

export function useAnnotations({ host = '*', range = '24h', enabled = true, refetchInterval = false }: AnnotationsArgs) {
  return useQuery<Annotation[]>({
    queryKey: ['annotations', host, range],
    queryFn: async ({ signal }) => {
      const { start, end } = annotationWindow(range);
      const params = new URLSearchParams({
        start: start.toISOString(),
        end: end.toISOString(),
        categories: 'deployment,config,alert',
      });
      // Legacy only sends host_id when a specific host is selected.
      if (host && host !== '*') params.set('host_id', host);
      const res = await apiRequest<AnnotationsResponse>(`/annotations?${params.toString()}`, { signal });
      return res?.annotations ?? [];
    },
    enabled,
    refetchInterval,
  });
}

/** One alert of a device: raised at `created_at`, cleared at `cleared_at` (null: not yet). */
export interface HostAlertMark {
  id: number;
  metric: string;
  severity: string;
  message: string;
  created_at: string;
  cleared_at: string | null;
}

/**
 * The alerts of one device raised or cleared inside `range` (custom dates
 * included), for the marks on its charts. Refetched each minute so a page
 * left open marks new alerts.
 */
export function hostAlertMarksQuery(hostId: number | null | undefined, range: string) {
  return queryOptions<HostAlertMark[]>({
    queryKey: ['annotations', 'host-alerts', hostId, range],
    queryFn: async ({ signal }) => {
      const { start, end } = annotationWindow(range);
      const params = new URLSearchParams({ start: start.toISOString(), end: end.toISOString() });
      const res = await apiRequest<{ alerts?: HostAlertMark[] }>(
        `/monitoring/hosts/${hostId}/alert-marks?${params.toString()}`,
        { signal },
      );
      return res?.alerts ?? [];
    },
    enabled: hostId != null,
    refetchInterval: 60_000,
  });
}

export function useHostAlertMarks(hostId: number | null | undefined, range: string) {
  return useQuery(hostAlertMarksQuery(hostId, range));
}

/** One config change detected on a device. */
export interface HostConfigChangeMark {
  id: number;
  status: string;
  diff_lines_added: number;
  diff_lines_removed: number;
  detected_at: string;
}

/**
 * The config changes detected on one device inside `range`, for the marks on
 * its charts. Empty for a user without Config Drift access (no retry).
 */
export function hostConfigChangeMarksQuery(hostId: number | null | undefined, range: string) {
  return queryOptions<HostConfigChangeMark[]>({
    queryKey: ['annotations', 'host-config-changes', hostId, range],
    queryFn: async ({ signal }) => {
      const { start, end } = annotationWindow(range);
      const params = new URLSearchParams({ start: start.toISOString(), end: end.toISOString() });
      const res = await apiRequest<{ changes?: HostConfigChangeMark[] }>(
        `/config-drift/hosts/${hostId}/change-marks?${params.toString()}`,
        { signal },
      );
      return res?.changes ?? [];
    },
    enabled: hostId != null,
    refetchInterval: 60_000,
    retry: false,
  });
}

export function useHostConfigChangeMarks(hostId: number | null | undefined, range: string) {
  return useQuery(hostConfigChangeMarksQuery(hostId, range));
}

/** One deployment that targets a device. */
export interface HostDeploymentMark {
  id: number;
  name: string;
  status: string;
  started_at: string;
  finished_at: string | null;
}

/**
 * The deployments that targeted one device and started inside `range`, for
 * the marks on its charts. Empty for a user without Deployments access (no
 * retry).
 */
export function hostDeploymentMarksQuery(hostId: number | null | undefined, range: string) {
  return queryOptions<HostDeploymentMark[]>({
    queryKey: ['annotations', 'host-deployments', hostId, range],
    queryFn: async ({ signal }) => {
      const { start, end } = annotationWindow(range);
      const params = new URLSearchParams({ start: start.toISOString(), end: end.toISOString() });
      const res = await apiRequest<{ deployments?: HostDeploymentMark[] }>(
        `/deployments/hosts/${hostId}/marks?${params.toString()}`,
        { signal },
      );
      return res?.deployments ?? [];
    },
    enabled: hostId != null,
    refetchInterval: 60_000,
    retry: false,
  });
}

export function useHostDeploymentMarks(hostId: number | null | undefined, range: string) {
  return useQuery(hostDeploymentMarksQuery(hostId, range));
}

// ── Top interfaces by bandwidth (dashboard panel) ─────────────────────────

export interface BandwidthSample {
  ts?: string;
  in_bps?: number | null;
  out_bps?: number | null;
}

export interface TopInterface {
  host_id: number;
  hostname: string;
  if_index: number;
  if_name: string;
  if_speed_mbps?: number;
  peak_bps: number;
  samples: BandwidthSample[];
}

interface TopInterfacesResponse {
  range: string;
  interfaces: TopInterface[];
}

export interface TopInterfacesArgs {
  range?: '1h' | '6h' | '24h' | '7d';
  limit?: number;
  enabled?: boolean;
  refetchInterval?: RefetchInterval;
}

export function useTopInterfaces({
  range = '6h',
  limit = 5,
  enabled = true,
  refetchInterval = false,
}: TopInterfacesArgs) {
  return useQuery<TopInterface[]>({
    queryKey: ['top-interfaces', range, limit],
    queryFn: async ({ signal }) => {
      const params = new URLSearchParams({ range, limit: String(limit) });
      const res = await apiRequest<TopInterfacesResponse>(
        `/dashboard/top-interfaces?${params.toString()}`,
        { signal },
      );
      return res?.interfaces ?? [];
    },
    enabled,
    refetchInterval,
  });
}

// ── Interfaces with the most errors (dashboard panel) ─────────────────────

/** The ranges `GET /api/dashboard/top-interface-errors` knows (raw samples: at most a day). */
export const TOP_INTERFACE_ERROR_RANGES = ['1h', '6h', '24h'] as const;
export type TopInterfaceErrorRange = (typeof TOP_INTERFACE_ERROR_RANGES)[number];

/** One interface, with its in and out errors per second averaged over the range. */
export interface TopInterfaceErrors {
  host_id: number;
  hostname: string | null;
  if_index: number | null;
  if_name: string;
  in_errors_per_sec: number;
  out_errors_per_sec: number;
  errors_per_sec: number;
  peak_errors_per_sec: number;
  sample_count: number;
}

interface TopInterfaceErrorsResponse {
  range: TopInterfaceErrorRange;
  interfaces: TopInterfaceErrors[];
}

export function useTopInterfaceErrors({
  range,
  limit = 5,
  enabled = true,
  refetchInterval = false,
}: {
  range: TopInterfaceErrorRange;
  limit?: number;
  enabled?: boolean;
  refetchInterval?: RefetchInterval;
}) {
  return useQuery<TopInterfaceErrors[]>({
    queryKey: ['top-interface-errors', range, limit],
    queryFn: async ({ signal }) => {
      const params = new URLSearchParams({ range, limit: String(limit) });
      const res = await apiRequest<TopInterfaceErrorsResponse>(
        `/dashboard/top-interface-errors?${params.toString()}`,
        { signal },
      );
      return res?.interfaces ?? [];
    },
    enabled,
    refetchInterval,
  });
}

// ── Top lists: interfaces by utilization percent ──────────────────────────

/** One interface of the Top lists page, with its utilization percent averaged over the period. */
export interface TopInterfaceUtilization {
  host_id: number;
  hostname: string | null;
  if_index: number | null;
  if_name: string;
  if_speed_mbps: number | null;
  utilization_pct: number;
  peak_utilization_pct: number;
  sample_count: number;
}

interface TopInterfaceUtilizationResponse {
  range: string;
  interfaces: TopInterfaceUtilization[];
}

export function useTopInterfaceUtilization({ period, count }: { period: string; count: number }) {
  return useQuery<TopInterfaceUtilization[]>({
    queryKey: ['top-interface-utilization', period, count],
    queryFn: async ({ signal }) => {
      const params = new URLSearchParams({ range: period, limit: String(count) });
      const res = await apiRequest<TopInterfaceUtilizationResponse>(
        `/dashboard/top-interface-utilization?${params.toString()}`,
        { signal },
      );
      return res?.interfaces ?? [];
    },
  });
}

// ── Top lists: devices by packet loss and by response time ────────────────

/** One device of a Top lists ranking: the average, peak and count of the polls that measured the value. */
export interface TopDevicePollMetric {
  host_id: number;
  hostname: string | null;
  ip_address: string | null;
  value: number;
  peak_value: number;
  sample_count: number;
}

interface TopDevicesResponse {
  range: string;
  devices: TopDevicePollMetric[];
}

function useTopDevices(kind: 'loss' | 'response-time', { period, count }: { period: string; count: number }) {
  return useQuery<TopDevicePollMetric[]>({
    queryKey: ['top-device', kind, period, count],
    queryFn: async ({ signal }) => {
      const params = new URLSearchParams({ range: period, limit: String(count) });
      const res = await apiRequest<TopDevicesResponse>(`/dashboard/top-device-${kind}?${params.toString()}`, { signal });
      return res?.devices ?? [];
    },
  });
}

/** One interface of the flapping ranking: how many times it changed between up and down in the window. */
export interface TopFlappingInterface {
  host_id: number;
  hostname: string | null;
  if_index: number | null;
  if_name: string;
  flap_count: number;
  last_change_at: string;
}

/** One device of the most-alerts ranking: the alerts raised in the window, and how many are still open or critical. */
export interface TopDeviceAlerts {
  host_id: number;
  hostname: string | null;
  ip_address: string | null;
  alert_count: number;
  open_count: number;
  critical_count: number;
}

function useTopList<T>(path: string, key: 'interfaces' | 'devices', { period, count }: { period: string; count: number }) {
  return useQuery<T[]>({
    queryKey: ['top-list', path, period, count],
    queryFn: async ({ signal }) => {
      const params = new URLSearchParams({ range: period, limit: String(count) });
      const res = await apiRequest<Record<string, T[]>>(`/dashboard/${path}?${params.toString()}`, { signal });
      return res?.[key] ?? [];
    },
  });
}

export const useTopInterfaceFlaps = (args: { period: string; count: number }) =>
  useTopList<TopFlappingInterface>('top-interface-flaps', 'interfaces', args);
export const useTopDeviceAlerts = (args: { period: string; count: number }) =>
  useTopList<TopDeviceAlerts>('top-device-alerts', 'devices', args);

export const useTopDeviceLoss = (args: { period: string; count: number }) => useTopDevices('loss', args);
export const useTopDeviceResponseTime = (args: { period: string; count: number }) => useTopDevices('response-time', args);
