import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { apiRequest } from './client';

export interface DashboardStats {
  total_hosts?: number;
  total_playbooks?: number;
  total_jobs?: number;
}

export interface DashboardGroup {
  id: number;
  name: string;
}

export interface DashboardMonitoring {
  open_alerts?: number;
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
}

export interface DashboardAlert {
  severity?: string;
  hostname?: string;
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

export function useDashboard() {
  return useQuery<DashboardResponse>({
    queryKey: ['dashboard'],
    queryFn: ({ signal }) => apiRequest('/dashboard', { signal }),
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
    enabled: id != null,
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
  return useQuery<MetricsQueryResponse>({
    queryKey: ['metrics-query', metric, host, range, step, group],
    queryFn: ({ signal }) => {
      const params = new URLSearchParams({ metric, host, range, step });
      if (group != null) params.set('group', String(group));
      return apiRequest(`/metrics/query?${params.toString()}`, { signal });
    },
    enabled,
    refetchInterval,
  });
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
}

interface AnnotationsResponse {
  annotations?: Annotation[];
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
      const end = new Date();
      const start = new Date(end.getTime() - rangeToMs(range));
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
