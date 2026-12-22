/**
 * Synthetic probes, services and path tests: API types and hooks.
 * Backend endpoints under /api/monitoring/probes, /api/monitoring/services
 * and /api/monitoring/path-tests. The types mirror those endpoints' JSON.
 */
import { keepPreviousData, useMutation, useQuery, useQueryClient, type QueryClient } from '@tanstack/react-query';

import { apiRequest } from './client';

// ── Shared ────────────────────────────────────────────────────────────────

/** How often the three lists refetch, like the other monitoring lists. */
export const SERVICE_MONITORING_REFETCH_MS = 60_000;

/** SLA status of one metric, as `classify_sla_value` stores it. */
export type ServiceSlaStatusValue = 'met' | 'warn' | 'breach' | 'no_data';

// ── Probes ────────────────────────────────────────────────────────────────

export type ProbeType = 'http' | 'tcp' | 'dns' | 'icmp' | 'app';
/** The applications an `app` probe reads over their own API. */
export type ProbeApp = 'home_assistant' | 'jellyfin';
export type ProbeStatus = 'up' | 'down' | 'unknown';
export type ProbeSeverity = 'critical' | 'warning';
export type DnsRecordType = 'A' | 'AAAA' | 'CNAME' | 'MX' | 'TXT' | 'NS' | 'PTR' | 'SOA';

export interface HttpProbeOptions {
  method?: 'GET' | 'HEAD';
  expected_status?: string;
  body_contains?: string;
  verify_tls?: boolean;
  cert_warn_days?: number;
}

export interface TcpProbeOptions {
  tls?: boolean;
  verify_tls?: boolean;
  cert_warn_days?: number;
}

export interface DnsProbeOptions {
  server?: string;
  record_type?: DnsRecordType;
  expected?: string;
}

export interface IcmpProbeOptions {
  count?: number;
}

export interface AppProbeOptions {
  app?: ProbeApp;
  verify_tls?: boolean;
  cert_warn_days?: number;
}

/** The options of a probe; a missing key means its default. */
export type ProbeOptions = HttpProbeOptions & TcpProbeOptions & DnsProbeOptions & IcmpProbeOptions & AppProbeOptions;

/** One component an application reports (Home Assistant Core, its OS, a Jellyfin server). */
export interface ProbeAppComponent {
  key: string;
  label: string;
  installed: string;
  latest: string;
  /** null: the application does not say. */
  update_available: boolean | null;
  skipped?: string;
}

/** What an application reported about itself at the last check that read it. */
export interface ProbeAppFacts {
  app: ProbeApp;
  version: string;
  update_available: boolean | null;
  components: ProbeAppComponent[];
  facts: { label: string; value: string }[];
  warnings: string[];
  checked_at?: string;
}

export interface Probe {
  id: number;
  name: string;
  probe_type: ProbeType;
  target: string;
  port: number | null;
  host_id: number | null;
  hostname: string | null;
  enabled: boolean;
  interval_seconds: number;
  timeout_seconds: number;
  failures_to_alert: number;
  severity: ProbeSeverity;
  latency_warn_ms: number | null;
  options: ProbeOptions;
  status: ProbeStatus;
  status_since: string | null;
  last_checked_at: string | null;
  last_latency_ms: number | null;
  last_packet_loss_pct: number | null;
  last_detail: string;
  consecutive_failures: number;
  cert_expires_at: string | null;
  /** `app` probes: whether a token / API key is stored (it is never sent back). */
  has_credential?: boolean;
  /** `app` probes: the application's facts (null until a check read them). */
  app?: ProbeAppFacts | null;
  /** The remote poller that runs it (null: the Plexus server). */
  poller_id?: number | null;
  poller_name?: string | null;
  /** In the list: the address its checks leave from, '' when not known. */
  trace_source?: string;
  created_by: string;
  created_at: string;
  updated_at: string;
}

/** The writable fields of a probe (POST, PUT and the test). */
export interface ProbeInput {
  name: string;
  probe_type: ProbeType;
  target: string;
  port: number | null;
  host_id: number | null;
  enabled: boolean;
  interval_seconds: number;
  timeout_seconds: number;
  failures_to_alert: number;
  severity: ProbeSeverity;
  latency_warn_ms: number | null;
  options: ProbeOptions;
  /** `app` probes, write-only: omit to keep the stored one, '' to clear it. */
  credential?: string;
  /** The test only: the stored probe whose credential to use when none is sent. */
  probe_id?: number;
  /** The remote poller that runs it (null: the Plexus server). */
  poller_id?: number | null;
}

/** POST /api/monitoring/probes/test: one check, nothing stored. */
export interface ProbeTestResult {
  status: 'up' | 'down';
  latency_ms: number | null;
  packet_loss_pct: number | null;
  detail: string;
  cert_expires_at: string | null;
  app?: ProbeAppFacts | null;
}

export interface ProbeResult {
  checked_at: string;
  status: 'up' | 'down';
  latency_ms: number | null;
  packet_loss_pct: number | null;
  detail: string;
}

export interface ProbeResultsSummary {
  checks: number;
  up_checks: number;
  uptime_pct: number | null;
  latency_avg_ms: number | null;
  latency_max_ms: number | null;
  packet_loss_avg_pct: number | null;
}

export interface ProbeResults {
  probe_id: number;
  hours: number;
  /** Oldest first, at most the newest 2000 of the period. */
  results: ProbeResult[];
  /** The whole period, not only the returned rows. */
  summary: ProbeResultsSummary;
}

// ── Services ──────────────────────────────────────────────────────────────

export type ServiceStatus = 'up' | 'degraded' | 'down' | 'unknown';
export type MemberType = 'host' | 'interface' | 'probe';
export type MemberState = 'up' | 'down' | 'unknown';

export interface ServiceMember {
  id: number;
  member_type: MemberType;
  host_id: number | null;
  hostname: string | null;
  if_name: string;
  probe_id: number | null;
  probe_name: string | null;
  /** "" for a required member; members sharing a name are a redundancy group. */
  group_name: string;
  state: MemberState;
  detail: string;
}

export interface ServiceSla {
  uptime_target_pct: number | null;
  uptime_warning_pct: number | null;
  latency_target_ms: number | null;
  latency_warning_ms: number | null;
  window_days: number;
}

export interface ServiceSlaMetricStatus {
  status: ServiceSlaStatusValue;
  value: number | null;
}

export interface ServiceAvailability {
  days: number;
  uptime_pct: number | null;
  latency_avg_ms: number | null;
  packet_loss_avg_pct: number | null;
  down_seconds: number;
  degraded_seconds: number;
  unknown_seconds: number;
}

export interface Service {
  id: number;
  name: string;
  description: string;
  enabled: boolean;
  status: ServiceStatus;
  status_since: string | null;
  members: ServiceMember[];
  sla: ServiceSla;
  sla_status: { uptime: ServiceSlaMetricStatus; latency: ServiceSlaMetricStatus };
  availability: ServiceAvailability;
  created_by: string;
  created_at: string;
  updated_at: string;
}

export interface ServiceHistoryPeriod {
  status: ServiceStatus;
  started_at: string;
  /** null for the open period. */
  ended_at: string | null;
}

export interface ServiceDailyUptime {
  /** A UTC day, YYYY-MM-DD. */
  day: string;
  uptime_pct: number | null;
}

export interface ServiceDetail extends Service {
  /** Newest first, at most 200. */
  history: ServiceHistoryPeriod[];
  /** One entry per UTC day of the window, oldest first. */
  daily: ServiceDailyUptime[];
}

export interface ServiceMemberInput {
  member_type: MemberType;
  host_id: number | null;
  if_name: string;
  probe_id: number | null;
  group_name: string;
}

/** The writable fields of a service; `members` replaces all members. */
export interface ServiceInput {
  name: string;
  description: string;
  enabled: boolean;
  sla: ServiceSla;
  members: ServiceMemberInput[];
}

export interface ServiceEvaluateResult {
  services: number;
  evaluated_at: string;
}

// ── Path tests ────────────────────────────────────────────────────────────

export type PathTestProtocol = 'icmp' | 'udp';
export type PathTestStatus = 'reached' | 'unreached' | 'error' | 'unknown';

export interface PathHop {
  ttl: number;
  /** null for a hop that did not answer. */
  address: string | null;
  host_id: number | null;
  hostname: string | null;
  rtt_ms: number | null;
  loss_pct: number | null;
}

export interface PathTest {
  id: number;
  name: string;
  target: string;
  host_id: number | null;
  hostname: string | null;
  protocol: PathTestProtocol;
  port: number | null;
  max_hops: number;
  interval_seconds: number;
  enabled: boolean;
  alert_on_change: boolean;
  latency_warn_ms: number | null;
  failures_to_alert: number;
  status: PathTestStatus;
  status_since: string | null;
  last_run_at: string | null;
  last_rtt_ms: number | null;
  last_hop_count: number | null;
  last_error: string;
  last_changed_at: string | null;
  /** The hops of the newest run. */
  hops: PathHop[];
  /** The remote poller that runs it (null: the Plexus server). */
  poller_id?: number | null;
  poller_name?: string | null;
  /** In the list: the address its runs leave from, '' when not known. */
  trace_source?: string;
  created_by: string;
  created_at: string;
  updated_at: string;
}

export interface PathTestInput {
  name: string;
  target: string;
  host_id: number | null;
  protocol: PathTestProtocol;
  port: number | null;
  max_hops: number;
  interval_seconds: number;
  enabled: boolean;
  alert_on_change: boolean;
  latency_warn_ms: number | null;
  failures_to_alert: number;
  /** The remote poller that runs it (null: the Plexus server). */
  poller_id?: number | null;
}

export interface PathTestList {
  path_tests: PathTest[];
  /** false: the server cannot run a traceroute on its platform. */
  supported: boolean;
  unsupported_reason: string;
}

export interface PathTestRun {
  id: number;
  started_at: string;
  status: PathTestStatus;
  hop_count: number | null;
  rtt_ms: number | null;
  /** true on the run that confirmed a new path. */
  changed: boolean;
  path_hash: string;
  hops: PathHop[];
}

export interface PathTestRuns {
  path_test_id: number;
  hours: number;
  /** Newest first, at most 500. */
  runs: PathTestRun[];
}

// ── Query keys ────────────────────────────────────────────────────────────

export const serviceMonitoringKeys = {
  probes: ['monitoring-probes'] as const,
  probeResults: (id: number | null, hours: number) => ['monitoring-probe-results', id, hours] as const,
  services: (days: number) => ['monitoring-services', days] as const,
  servicesAll: ['monitoring-services'] as const,
  service: (id: number | null, days: number) => ['monitoring-service', id, days] as const,
  serviceAll: ['monitoring-service'] as const,
  pathTests: ['monitoring-path-tests'] as const,
  pathTestRuns: (id: number | null, hours: number, changesOnly: boolean) =>
    ['monitoring-path-test-runs', id, hours, changesOnly] as const,
  pathTestRunsAll: ['monitoring-path-test-runs'] as const,
  pathTestRun: (id: number, runId: number | null) => ['monitoring-path-test-run', id, runId] as const,
};

// A probe's state feeds the services it is a member of, so a probe change
// refreshes the services too.
function invalidateProbes(qc: QueryClient) {
  void qc.invalidateQueries({ queryKey: serviceMonitoringKeys.probes });
  void qc.invalidateQueries({ queryKey: ['monitoring-probe-results'] });
  void qc.invalidateQueries({ queryKey: serviceMonitoringKeys.servicesAll });
  void qc.invalidateQueries({ queryKey: serviceMonitoringKeys.serviceAll });
}

function invalidateServices(qc: QueryClient) {
  void qc.invalidateQueries({ queryKey: serviceMonitoringKeys.servicesAll });
  void qc.invalidateQueries({ queryKey: serviceMonitoringKeys.serviceAll });
}

function invalidatePathTests(qc: QueryClient) {
  void qc.invalidateQueries({ queryKey: serviceMonitoringKeys.pathTests });
  void qc.invalidateQueries({ queryKey: serviceMonitoringKeys.pathTestRunsAll });
}

// ── Probe hooks ───────────────────────────────────────────────────────────

export function useProbes(enabled = true) {
  return useQuery<{ probes: Probe[] }>({
    queryKey: serviceMonitoringKeys.probes,
    queryFn: ({ signal }) => apiRequest('/monitoring/probes', { signal }),
    refetchInterval: SERVICE_MONITORING_REFETCH_MS,
    enabled,
  });
}

export function useProbeResults(id: number | null, hours: number) {
  return useQuery<ProbeResults>({
    queryKey: serviceMonitoringKeys.probeResults(id, hours),
    queryFn: ({ signal }) => apiRequest(`/monitoring/probes/${id}/results?hours=${hours}`, { signal }),
    enabled: id != null,
    placeholderData: keepPreviousData,
  });
}

export function useCreateProbe() {
  const qc = useQueryClient();
  return useMutation<Probe, Error, ProbeInput>({
    mutationFn: (data) => apiRequest('/monitoring/probes', { method: 'POST', body: data }),
    onSuccess: () => invalidateProbes(qc),
  });
}

export function useUpdateProbe() {
  const qc = useQueryClient();
  return useMutation<Probe, Error, { id: number; data: Partial<ProbeInput> }>({
    mutationFn: ({ id, data }) => apiRequest(`/monitoring/probes/${id}`, { method: 'PUT', body: data }),
    onSuccess: () => invalidateProbes(qc),
  });
}

export function useDeleteProbe() {
  const qc = useQueryClient();
  return useMutation<unknown, Error, number>({
    mutationFn: (id) => apiRequest(`/monitoring/probes/${id}`, { method: 'DELETE' }),
    onSuccess: () => invalidateProbes(qc),
  });
}

/** Admin: check a probe now; answers the probe after the check. */
export function useRunProbe() {
  const qc = useQueryClient();
  return useMutation<Probe, Error, number>({
    mutationFn: (id) => apiRequest(`/monitoring/probes/${id}/run`, { method: 'POST' }),
    onSuccess: () => invalidateProbes(qc),
  });
}

/** Admin: one check of unsaved probe settings; nothing is stored. */
export function useTestProbe() {
  return useMutation<ProbeTestResult, Error, ProbeInput>({
    mutationFn: (data) => apiRequest('/monitoring/probes/test', { method: 'POST', body: data }),
  });
}

// ── Service hooks ─────────────────────────────────────────────────────────

export function useServices(days: number) {
  return useQuery<{ services: Service[] }>({
    queryKey: serviceMonitoringKeys.services(days),
    queryFn: ({ signal }) => apiRequest(`/monitoring/services?days=${days}`, { signal }),
    refetchInterval: SERVICE_MONITORING_REFETCH_MS,
    // Keep the rows on screen while another window loads.
    placeholderData: keepPreviousData,
  });
}

export function useService(id: number | null, days: number) {
  return useQuery<ServiceDetail>({
    queryKey: serviceMonitoringKeys.service(id, days),
    queryFn: ({ signal }) => apiRequest(`/monitoring/services/${id}?days=${days}`, { signal }),
    enabled: id != null,
  });
}

export function useCreateService() {
  const qc = useQueryClient();
  return useMutation<Service, Error, ServiceInput>({
    mutationFn: (data) => apiRequest('/monitoring/services', { method: 'POST', body: data }),
    onSuccess: () => invalidateServices(qc),
  });
}

export function useUpdateService() {
  const qc = useQueryClient();
  return useMutation<Service, Error, { id: number; data: Partial<ServiceInput> }>({
    mutationFn: ({ id, data }) => apiRequest(`/monitoring/services/${id}`, { method: 'PUT', body: data }),
    onSuccess: () => invalidateServices(qc),
  });
}

export function useDeleteService() {
  const qc = useQueryClient();
  return useMutation<unknown, Error, number>({
    mutationFn: (id) => apiRequest(`/monitoring/services/${id}`, { method: 'DELETE' }),
    onSuccess: () => invalidateServices(qc),
  });
}

/** Admin: evaluate the status and SLA of every service now. */
export function useEvaluateServices() {
  const qc = useQueryClient();
  return useMutation<ServiceEvaluateResult, Error, void>({
    mutationFn: () => apiRequest('/monitoring/services/evaluate', { method: 'POST' }),
    onSuccess: () => {
      invalidateServices(qc);
      void qc.invalidateQueries({ queryKey: ['monitoring-alerts'] });
    },
  });
}

// ── Path test hooks ───────────────────────────────────────────────────────

export function usePathTests() {
  return useQuery<PathTestList>({
    queryKey: serviceMonitoringKeys.pathTests,
    queryFn: ({ signal }) => apiRequest('/monitoring/path-tests', { signal }),
    refetchInterval: SERVICE_MONITORING_REFETCH_MS,
  });
}

export function usePathTestRuns(id: number | null, hours: number, changesOnly: boolean) {
  return useQuery<PathTestRuns>({
    queryKey: serviceMonitoringKeys.pathTestRuns(id, hours, changesOnly),
    queryFn: ({ signal }) =>
      apiRequest(`/monitoring/path-tests/${id}/runs?hours=${hours}&changes_only=${changesOnly}`, { signal }),
    enabled: id != null,
  });
}

/** One run of a path test; it never changes once stored. */
export function usePathTestRun(id: number, runId: number | null) {
  return useQuery<PathTestRun>({
    queryKey: serviceMonitoringKeys.pathTestRun(id, runId),
    queryFn: ({ signal }) => apiRequest(`/monitoring/path-tests/${id}/runs/${runId}`, { signal }),
    enabled: runId != null,
    staleTime: Infinity,
  });
}

export function useCreatePathTest() {
  const qc = useQueryClient();
  return useMutation<PathTest, Error, PathTestInput>({
    mutationFn: (data) => apiRequest('/monitoring/path-tests', { method: 'POST', body: data }),
    onSuccess: () => invalidatePathTests(qc),
  });
}

export function useUpdatePathTest() {
  const qc = useQueryClient();
  return useMutation<PathTest, Error, { id: number; data: Partial<PathTestInput> }>({
    mutationFn: ({ id, data }) => apiRequest(`/monitoring/path-tests/${id}`, { method: 'PUT', body: data }),
    onSuccess: () => invalidatePathTests(qc),
  });
}

export function useDeletePathTest() {
  const qc = useQueryClient();
  return useMutation<unknown, Error, number>({
    mutationFn: (id) => apiRequest(`/monitoring/path-tests/${id}`, { method: 'DELETE' }),
    onSuccess: () => invalidatePathTests(qc),
  });
}

/** Admin: run a path test now (up to about a minute); answers the test after the run. */
export function useRunPathTest() {
  const qc = useQueryClient();
  return useMutation<PathTest, Error, number>({
    mutationFn: (id) => apiRequest(`/monitoring/path-tests/${id}/run`, { method: 'POST' }),
    onSuccess: () => invalidatePathTests(qc),
  });
}
