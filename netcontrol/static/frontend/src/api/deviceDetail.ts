import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { apiRequest } from './client';
import type { AvailabilityTransition, HealthReason, HostHealth } from './monitoring';
import { usePreviousPeriod } from '@/lib/compare';
import { rangeQuery } from '@/lib/timeRangeMap';

// ── Types ──────────────────────────────────────────────────────────────────

export interface MetricPoint {
  sampled_at?: string;
  period_start?: string;
  timestamp?: string;
  val_avg?: number;
  value?: number;
  /** The sample's labels (JSON text): one series per label set, "{}" for the host's own value. */
  labels_json?: string;
}

export interface MetricQueryResult {
  data: MetricPoint[];
}

export interface InterfaceTimeSeriesEntry {
  if_index: number;
  if_name?: string;
  if_speed_mbps?: number;
  sampled_at: string;
  in_rate_bps?: number | null;
  out_rate_bps?: number | null;
  utilization_pct?: number | null;
  /** Samples behind a bucketed point (ranges over 6 h). */
  sample_count?: number;
}

export interface InterfaceTimeSeriesResult {
  /** Ordered by if_index, then time ascending; bucket averages when bucket_seconds > 0. */
  data?: InterfaceTimeSeriesEntry[];
  interfaces?: InterfaceTimeSeriesEntry[];
  /** Each interface's newest raw sample in the range, ordered by if_index. */
  latest?: InterfaceTimeSeriesEntry[];
  /** Bucket width of `data` in seconds; 0 for raw samples. */
  bucket_seconds?: number;
  /** Where `data` comes from: the samples (`detail`) or the `hourly` / `daily` tier (90d, 365d). */
  tier?: 'detail' | 'hourly' | 'daily';
  /** Each interface's 95th percentile of the in and out rate over the range (bit/s). */
  p95?: { if_index: number; in_rate_bps: number | null; out_rate_bps: number | null; samples: number }[];
  /** What `p95` is the percentile of: the samples, or the tier's hourly or daily averages. */
  p95_basis?: 'samples' | 'hourly' | 'daily';
}

export interface PollIfDetail {
  if_index: number;
  name?: string;
  status?: string;
  speed_mbps?: number;
  in_octets?: number;
  out_octets?: number;
  /** A port-channel's members bundled now, and its members known (LACP). */
  lacp_active_members?: number;
  lacp_members?: number;
  /** The interface description (ifAlias) and type number (ifType). */
  alias?: string;
  /** The poll got an answer for the description; absent on older polls. */
  alias_read?: boolean;
  if_type?: number | null;
  /** An operator's bandwidth in and out (Mbit/s), used for utilization over the speed. */
  in_bandwidth_mbps?: number;
  out_bandwidth_mbps?: number;
  /** 32: the device has no 64-bit octet counters; the 32-bit ones are read. */
  counter_bits?: number;
}

export interface MonitoringPoll {
  hostname?: string;
  ip_address?: string;
  vrf_name?: string;
  device_type?: string;
  cpu_percent?: number | null;
  memory_percent?: number | null;
  uptime_seconds?: number | null;
  if_up_count?: number;
  if_down_count?: number;
  if_admin_down?: number;
  polled_at?: string;
  if_details?: string | PollIfDetail[];
  // Populated when ICMP monitoring is enabled. Drives the Liveness pill
  // that surfaces "pings but SNMP broken" as a distinct state.
  icmp_alive?: boolean | number | null;
  icmp_rtt_ms?: number | null;
  poll_status?: string;
}

export interface PollHistoryResult {
  polls?: MonitoringPoll[];
}

export interface MonitoringAlert {
  id: number;
  created_at: string;
  severity: string;
  metric?: string;
  message?: string;
  acknowledged?: boolean;
}

export interface MonitoringAlertsResult {
  alerts?: MonitoringAlert[];
}

export interface ComplianceResult {
  profile_name?: string;
  status?: string;
  score?: number | null;
  scanned_at?: string;
}

export interface SyslogEvent {
  timestamp?: string;
  severity?: string;
  message?: string;
  event_data?: string;
}

export interface InterfaceErrorMetric {
  max_value?: number | null;
}

export interface InterfaceErrorSummaryEntry {
  if_index: number;
  if_name?: string;
  metrics?: Record<string, InterfaceErrorMetric>;
}

export interface InterfaceErrorSummary {
  interfaces?: InterfaceErrorSummaryEntry[];
}

export interface InterfaceErrorEvent {
  id: number;
  created_at: string;
  if_index: number;
  if_name?: string;
  metric_name?: string;
  current_rate?: number | null;
  spike_factor?: number | null;
  severity?: string;
  root_cause_hint?: string;
  root_cause_category?: string;
  acknowledged?: boolean;
  resolved_at?: string | null;
}

export interface InterfaceErrorDetailSeriesPoint {
  sampled_at: string;
  value: number;
}

export interface InterfaceErrorDetail {
  series?: Record<string, InterfaceErrorDetailSeriesPoint[]>;
}

export interface IpamSubnet {
  subnet: string;
  vrf_name?: string;
  utilization_pct?: number | null;
  used_count?: number | null;
  total_count?: number | null;
}

export interface IpamAddressContext {
  matched_subnet?: IpamSubnet | null;
  is_conflict?: boolean;
  conflict_groups?: string[];
}

/** An APC Smart-UPS's newest state, read over PowerNet-MIB by the poll. */
export interface UpsStatus {
  model?: string;
  firmware?: string;
  firmware_version?: string;
  serial?: string;
  output_status?: number | null;
  output_status_label?: string;
  battery_status?: number | null;
  battery_status_label?: string;
  battery_capacity_pct?: number | null;
  runtime_minutes?: number | null;
  output_load_pct?: number | null;
  battery_needs_replacing?: boolean;
  input_voltage_v?: number | null;
  input_frequency_hz?: number | null;
  output_voltage_v?: number | null;
  last_transfer_cause?: number | null;
  last_transfer_cause_label?: string;
  battery_temperature_c?: number | null;
  probe_temperature_c?: number | null;
  nmc_model?: string;
  nmc_firmware?: string;
  /** Set for a unit of another maker (an APC state has none of these):
   *  `ups` or `pdu`, the input power, the unit's own overload and hardware
   *  alarms, and a power strip's outlets. */
  unit?: 'ups' | 'pdu';
  input_power_w?: number | null;
  overloaded?: boolean;
  faults?: string[];
  outlets?: { name: string; power_w: number | null; state: string }[];
  outlet_power_max_w?: number | null;
  nmc_application?: string;
  nmc_application_firmware?: string;
  nmc_serial?: string;
}

/** A Synology NAS disk (SYNOLOGY-DISK-MIB row). `*_class` is the server's class of the code. */
export interface SynologyDisk {
  index: string;
  name: string;
  model?: string;
  type?: string;
  role?: string;
  role_label?: string;
  role_class?: string;
  temperature_c?: number | null;
  bad_sectors?: number | null;
  remaining_life?: number | null;
  status?: number | null;
  status_label?: string;
  status_class?: string;
  health?: number | null;
  health_label?: string;
  health_class?: string;
}

/** A Synology NAS volume, storage pool or dual pool (SYNOLOGY-RAID-MIB row). */
export interface SynologyVolume {
  index: string;
  name: string;
  is_volume?: boolean;
  free_bytes?: number | null;
  total_bytes?: number | null;
  used_pct?: number | null;
  hotspares?: number | null;
  status?: number | null;
  status_label?: string;
  status_class?: string;
  summary?: number | null;
  summary_label?: string;
  summary_class?: string;
}

/** A Synology NAS's newest state, read over the Synology MIBs by the poll.
 *  A storage system of another maker (TrueNAS, NetApp) has the same state
 *  with `reader` set: its pools or volumes, their space and its drives'
 *  temperatures, and none of the Synology-only fields. */
export interface SynologyStatus {
  reader?: string;
  version?: string;
  dsm_version?: string;
  upgrade_available?: number | null;
  upgrade_available_label?: string;
  temperature_c?: number | null;
  system_status_label?: string;
  system_status_class?: string;
  power_status_label?: string;
  power_status_class?: string;
  system_fan_status_label?: string;
  system_fan_status_class?: string;
  cpu_fan_status_label?: string;
  cpu_fan_status_class?: string;
  thermal_status_label?: string;
  thermal_status_class?: string;
  ha_cluster_status_label?: string;
  ha_cluster_status_class?: string;
  ha_heartbeat_status_label?: string;
  ha_heartbeat_status_class?: string;
  disks?: SynologyDisk[] | null;
  volumes?: SynologyVolume[] | null;
}

/** Socket codes have no published state mapping. Octet counts are decimal
 *  strings so a 64-bit counter survives the JSON round trip. */
export interface CatoSocketStatus {
  version?: string;
  serial?: string;
  ha_role?: number;
  ha_state?: number;
  wan_links?: {
    index: string;
    outlet_id?: string;
    state?: string;
    oper_state?: 'up' | 'down';
    in_octets?: string;
    out_octets?: string;
  }[];
  cloud_tunnels?: { index: string; if_index?: string; status_code: number }[];
}

/** The newest vendor-specific state of a host (`kind` '' when none). */
export interface VendorStatus {
  host_id: number;
  kind: string;
  status: UpsStatus & SynologyStatus & CatoSocketStatus;
  polled_at: string;
}

// ── Hooks ──────────────────────────────────────────────────────────────────

export function useMetricQuery(
  metric: string,
  hostId: number | null,
  range: string,
  enabled = true,
  compare = false,
) {
  const queryKey = ['metrics', metric, hostId, range];
  const readWindow = (window: Record<string, string>, signal: AbortSignal) => {
    const p = new URLSearchParams({ metric, host: String(hostId ?? '*'), ...window, step: 'auto' });
    return apiRequest<MetricQueryResult>(`/metrics/query?${p}`, { signal });
  };
  const on = hostId != null && enabled;
  const current = useQuery<MetricQueryResult>({
    queryKey,
    queryFn: ({ signal }) => readWindow(rangeQuery(range), signal),
    enabled: on,
  });
  const previous = usePreviousPeriod(queryKey, range, on && compare, readWindow);
  return { ...current, previous: compare ? previous : undefined };
}

export function useVendorStatus(hostId: number | null, enabled = true) {
  return useQuery<VendorStatus>({
    queryKey: ['device-vendor-status', hostId],
    queryFn: ({ signal }) => apiRequest(`/monitoring/hosts/${hostId}/vendor-status`, { signal }),
    enabled: hostId != null && enabled,
  });
}

/** What state the host is in and why (`netcontrol/host_health.py`); 404 for a host the caller cannot read. */
export function useHostHealth(hostId: number | null) {
  return useQuery<HostHealth>({
    queryKey: ['device-health', hostId],
    queryFn: ({ signal }) => apiRequest(`/monitoring/hosts/${hostId}/health`, { signal }),
    enabled: hostId != null,
    retry: false,
  });
}

/** One change inside the window, as the server sends it. */
export interface HealthHistoryChange {
  at: string;
  old_state: string;
  new_state: string;
  reason: HealthReason | null;
}

export interface HealthHistory {
  host_id: number;
  start: string;
  end: string;
  /** The host is polled now. */
  polled: boolean;
  /** How far the line may be drawn: the end while polled, else its newest poll (null: never). */
  tracked_until: string | null;
  /** The state the window opens with (the newest change before it); null: none stored. */
  state_at_start: string | null;
  reason_at_start: HealthReason | null;
  changes: HealthHistoryChange[];
}

/**
 * The host's stored health changes over the last `hours` and the state the
 * window opens with (`netcontrol/health_history.py`); 404 for a host the
 * caller cannot read.
 */
export function useHostHealthHistory(hostId: number | null, hours: number, enabled = true) {
  return useQuery<HealthHistory>({
    queryKey: ['device-health-history', hostId, hours],
    queryFn: ({ signal }) => apiRequest(`/monitoring/hosts/${hostId}/health-history?hours=${hours}`, { signal }),
    enabled: hostId != null && enabled,
    retry: false,
  });
}

export function useInterfaceTimeSeries(
  hostId: number | null,
  range: string,
  enabled = true,
  compare = false,
) {
  const queryKey = ['interface-timeseries', hostId, range];
  const readWindow = (window: Record<string, string>, signal: AbortSignal) =>
    apiRequest<InterfaceTimeSeriesResult>(`/metrics/interfaces/${hostId}?${new URLSearchParams(window)}`, { signal });
  const on = hostId != null && enabled;
  const current = useQuery<InterfaceTimeSeriesResult>({
    queryKey,
    queryFn: ({ signal }) => readWindow(rangeQuery(range), signal),
    enabled: on,
  });
  const previous = usePreviousPeriod(queryKey, range, on && compare, readWindow);
  return { ...current, previous: compare ? previous : undefined };
}

export function useMonitoringAlerts(hostId: number | null, limit = 50, enabled = true) {
  return useQuery<MonitoringAlertsResult>({
    // Device-scoped: distinct prefix so page-level ['monitoring-alerts']
    // invalidations (poll-now / time-range refresh) don't refetch this shape.
    queryKey: ['device-alerts', hostId, limit],
    // Bare-array endpoint; normalize to the declared wrapper shape (same
    // bug class as the poll-history hooks below — the tab reads .alerts).
    queryFn: async ({ signal }) => {
      const data = await apiRequest<MonitoringAlert[] | MonitoringAlertsResult>(
        `/monitoring/alerts?host_id=${hostId}&limit=${limit}`,
        { signal },
      );
      return Array.isArray(data) ? { alerts: data } : data;
    },
    enabled: hostId != null && enabled,
  });
}

// The /monitoring/polls* endpoints return a bare JSON array, not an
// object. Consumers (and the declared types) expect { polls: [...] },
// so normalize at the boundary. Without this latestPoll is always null
// and the interface/VLAN tables render empty.
export function useMonitoringPollHistory(hostId: number | null, limit = 1) {
  return useQuery<PollHistoryResult>({
    // Device-scoped: distinct prefix so page-level ['monitoring-poll-history']
    // invalidations don't refetch this (differently-shaped) device query.
    queryKey: ['device-poll-history', hostId, limit],
    queryFn: async ({ signal }) => {
      // include_details: the interface/VLAN tables parse if_details from the
      // latest poll; the API omits the blob columns unless asked.
      const data = await apiRequest<MonitoringPoll[] | PollHistoryResult>(
        `/monitoring/polls/${hostId}/history?limit=${limit}&include_details=true`,
        { signal },
      );
      return Array.isArray(data) ? { polls: data } : data;
    },
    enabled: hostId != null,
  });
}

export function useComplianceResults(hostId: number | null, limit = 20, enabled = true) {
  return useQuery<{ results?: ComplianceResult[] }>({
    queryKey: ['compliance-results', hostId, limit],
    // Bare-array endpoint; the tab reads .results — normalize like the hooks above.
    queryFn: async ({ signal }) => {
      const data = await apiRequest<ComplianceResult[] | { results?: ComplianceResult[] }>(
        `/compliance/results?host_id=${hostId}&limit=${limit}`,
        { signal },
      );
      return Array.isArray(data) ? { results: data } : data;
    },
    enabled: hostId != null && enabled,
  });
}

export function useSyslogEvents(hostId: number | null, limit = 100, enabled = true) {
  return useQuery<{ events?: SyslogEvent[] }>({
    queryKey: ['syslog-events', hostId, limit],
    // Bare-array endpoint; the tab reads .events — normalize like the hooks above.
    queryFn: async ({ signal }) => {
      const data = await apiRequest<SyslogEvent[] | { events?: SyslogEvent[] }>(
        `/metrics/events?host_id=${hostId}&limit=${limit}&event_type=syslog`,
        { signal },
      );
      return Array.isArray(data) ? { events: data } : data;
    },
    enabled: hostId != null && enabled,
  });
}

/** The host's and its interfaces' up / down changes, newest first (the device page Timeline). */
export function useHostTransitions(hostId: number | null, limit = 100, enabled = true) {
  return useQuery<{ transitions: AvailabilityTransition[] }>({
    queryKey: ['host-availability-transitions', hostId, limit],
    queryFn: ({ signal }) => apiRequest(`/availability/transitions?host_id=${hostId}&limit=${limit}`, { signal }),
    enabled: hostId != null && enabled,
  });
}

export function useInterfaceErrorSummary(hostId: number | null, days = 1) {
  return useQuery<InterfaceErrorSummary>({
    queryKey: ['interface-error-summary', hostId, days],
    queryFn: ({ signal }) => apiRequest(`/interfaces/${hostId}/errors?days=${days}`, { signal }),
    enabled: hostId != null,
  });
}

export function useInterfaceErrorEvents(hostId: number | null, limit = 50) {
  return useQuery<InterfaceErrorEvent[]>({
    queryKey: ['interface-error-events', hostId, limit],
    queryFn: ({ signal }) => apiRequest(`/interface-error-events?host_id=${hostId}&limit=${limit}`, { signal }),
    enabled: hostId != null,
  });
}

export function useInterfaceErrorDetail(
  hostId: number | null,
  ifIndex: number | null,
  enabled: boolean,
) {
  return useQuery<InterfaceErrorDetail>({
    queryKey: ['interface-error-detail', hostId, ifIndex],
    queryFn: ({ signal }) => apiRequest(`/interfaces/${hostId}/port/${ifIndex}/errors`, { signal }),
    enabled: enabled && hostId != null && ifIndex != null,
  });
}

export function useIpamAddressContext(ip: string | null, vrf: string | null) {
  return useQuery<IpamAddressContext>({
    queryKey: ['ipam-address-context', ip, vrf],
    queryFn: ({ signal }) => {
      const qs = vrf ? `?vrf=${encodeURIComponent(vrf)}` : '';
      return apiRequest(`/ipam/address/${encodeURIComponent(ip ?? '')}${qs}`, { signal });
    },
    enabled: !!ip,
  });
}

export function useAcknowledgeErrorEvent() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (eventId: number) =>
      apiRequest(`/interface-error-events/${eventId}/acknowledge`, { method: 'POST' }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['interface-error-events'] }),
  });
}

export function useResolveErrorEvent() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (eventId: number) =>
      apiRequest(`/interface-error-events/${eventId}/resolve`, { method: 'POST' }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['interface-error-events'] }),
  });
}
