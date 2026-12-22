import {
  hashKey,
  useMutation,
  useQuery,
  useQueryClient,
  type QueryClient,
  type QueryKey,
  type UseQueryOptions,
} from '@tanstack/react-query';

import { ApiError, apiRequest } from './client';

// ── Types ──────────────────────────────────────────────────────────────────

export interface ComplianceSummary {
  total_profiles?: number;
  active_assignments?: number;
  hosts_scanned?: number;
  hosts_non_compliant?: number;
  last_scan_at?: string | null;
}

export interface ComplianceProfile {
  id: number;
  name: string;
  description?: string;
  severity: 'low' | 'medium' | 'high' | 'critical' | string;
  rules?: string;
  assignment_count?: number;
}

export interface ComplianceAssignment {
  id: number;
  profile_id: number;
  profile_name?: string;
  group_id: number;
  group_name?: string;
  credential_id?: number;
  enabled: boolean;
  interval_seconds: number;
  last_scan_at?: string | null;
  host_count?: number;
}

export interface ComplianceScanResult {
  id: number;
  hostname?: string;
  ip_address?: string;
  profile_name?: string;
  status: string;
  passed_rules: number;
  failed_rules: number;
  total_rules: number;
  scanned_at?: string;
  findings?: string;
  /** Why the status is `error`; null for any other status. */
  error?: string | null;
  /**
   * On one result: rule name -> the commands its fix pushes to this host, for
   * fixes that depend on the host (its VTY blocks); null with no config backup.
   */
  host_commands?: Record<string, string[] | null>;
}

export interface ComplianceHostStatus {
  hostname?: string;
  ip_address?: string;
  profile_name?: string;
  status: string;
  passed_rules: number;
  total_rules: number;
  scanned_at?: string;
  /** Why the status is `error`; null for any other status. */
  error?: string | null;
}

export interface ComplianceFinding {
  name: string;
  type?: string;
  pattern?: string;
  detail?: string;
  passed: boolean;
  /** The rule does not concern this host (passed is true); not in the score. */
  not_applicable?: boolean;
  remediation?: string[];
}

export interface Credential {
  id: number;
  name: string;
}

export interface RunScanResult {
  id?: number;
  status: string;
  passed_rules?: number;
  failed_rules?: number;
  total_rules?: number;
  /** Why the status is `error`; null for any other status. */
  error?: string | null;
}

/** What starting a background scan returns (202): poll the job by its id. */
export interface ScanJobStart {
  job_id: string;
  status: string;
}

/** Status of a background scan job; `running` until it settles. */
export type ScanJobStatus = 'running' | 'completed' | 'partial' | 'failed';

export interface RunScanBulkHostResult {
  host_id: number;
  hostname: string;
  status: string;
  passed_rules: number;
  failed_rules: number;
  total_rules: number;
  result_id: number | null;
  /** Why the status is `error`; null for any other status. */
  error?: string | null;
}

export interface RunScanBulkResult {
  hosts_scanned: number;
  violations: number;
  errors: number;
  results: RunScanBulkHostResult[];
}

export interface ComplianceScanJobProgress {
  hosts_total: number;
  hosts_done: number;
  violations: number;
  errors: number;
  profile_id: number;
  profile_name: string;
  assignment_id: number | null;
}

/** A host compliance scan (bulk or assignment Scan Now) running server-side. */
export interface ComplianceScanJob {
  job_id: string;
  kind: string;
  status: ScanJobStatus;
  started_at: string | null;
  finished_at: string | null;
  progress: ComplianceScanJobProgress;
  result: RunScanBulkResult | null;
  error: string | null;
}

/** The assignment a grouped assignment scan row or skip row is about. */
export interface AssignmentScanLabel {
  assignment_id: number;
  profile_id: number;
  profile_name: string;
  group_id: number;
  group_name: string;
}

/** An assignment a grouped scan left out, and why (disabled, already running, no hosts…). */
export interface AssignmentBulkScanSkip extends AssignmentScanLabel {
  reason: string;
}

/** One assignment of a grouped scan and how it ended (`failed`: the run itself crashed). */
export interface AssignmentBulkScanRow extends AssignmentScanLabel {
  status: 'compliant' | 'non-compliant' | 'error' | 'failed' | string;
  hosts_scanned: number;
  non_compliant: number;
  errors: number;
  error: string | null;
  results: RunScanBulkHostResult[];
}

/** Progress of a running grouped assignment scan; `bulk` tells it apart from a single scan. */
export interface AssignmentBulkScanProgress {
  bulk: true;
  assignments_total: number;
  assignments_done: number;
  hosts_total: number;
  hosts_done: number;
  non_compliant: number;
  errors: number;
  failed: number;
  /** "profile → group" of the assignments being scanned right now. */
  running_assignments: string[];
}

/** Outcome of a settled grouped assignment scan. */
export interface AssignmentBulkScanResult {
  bulk: true;
  assignments_total: number;
  assignments_scanned: number;
  assignments_failed: number;
  hosts_scanned: number;
  non_compliant: number;
  errors: number;
  results: AssignmentBulkScanRow[];
  skipped: AssignmentBulkScanSkip[];
}

/** A grouped assignment scan job, polled on the same path as the other host scans. */
export interface AssignmentBulkScanJob {
  job_id: string;
  kind: string;
  status: ScanJobStatus;
  started_at: string | null;
  finished_at: string | null;
  progress: AssignmentBulkScanProgress;
  result: AssignmentBulkScanResult | null;
  error: string | null;
}

/** What starting a grouped assignment scan returns (202). */
export interface AssignmentBulkScanStart extends ScanJobStart {
  assignments_total: number;
  skipped: AssignmentBulkScanSkip[];
}

/** True when a host scan job (running or settled) is a grouped assignment scan. */
export function isAssignmentBulkScanJob(
  job: ComplianceScanJob | AssignmentBulkScanJob,
): job is AssignmentBulkScanJob {
  return (job.progress as { bulk?: boolean } | null)?.bulk === true;
}

// ── Queries ────────────────────────────────────────────────────────────────

export function useComplianceSummary() {
  return useQuery<ComplianceSummary>({
    queryKey: ['compliance-summary'],
    queryFn: ({ signal }) => apiRequest('/compliance/summary', { signal }),
  });
}

export function useComplianceProfiles() {
  return useQuery<ComplianceProfile[]>({
    queryKey: ['compliance-profiles'],
    queryFn: ({ signal }) => apiRequest('/compliance/profiles', { signal }),
  });
}

export function useComplianceProfile(id: number | null) {
  return useQuery<ComplianceProfile>({
    queryKey: ['compliance-profile', id],
    queryFn: ({ signal }) => apiRequest(`/compliance/profiles/${id}`, { signal }),
    enabled: id != null,
  });
}

export function useComplianceAssignments(profileId?: number) {
  const qs = profileId ? `?profile_id=${profileId}` : '';
  return useQuery<ComplianceAssignment[]>({
    queryKey: ['compliance-assignments', profileId ?? 'all'],
    queryFn: ({ signal }) => apiRequest(`/compliance/assignments${qs}`, { signal }),
  });
}

export function useComplianceScanResults(limit = 200) {
  return useQuery<ComplianceScanResult[]>({
    queryKey: ['compliance-results', limit],
    queryFn: ({ signal }) => apiRequest(`/compliance/results?limit=${limit}`, { signal }),
  });
}

export function useComplianceScanResult(id: number | null) {
  return useQuery<ComplianceScanResult>({
    queryKey: ['compliance-result', id],
    queryFn: ({ signal }) => apiRequest(`/compliance/results/${id}`, { signal }),
    enabled: id != null,
  });
}

export function useComplianceHostStatus() {
  return useQuery<ComplianceHostStatus[]>({
    queryKey: ['compliance-host-status'],
    queryFn: ({ signal }) => apiRequest('/compliance/status', { signal }),
  });
}

/** The inventory group listing (api/inventory owns the query and its key). */
export { useInventoryGroups } from './inventory';

export function useCredentials() {
  return useQuery<Credential[]>({
    queryKey: ['credentials'],
    queryFn: ({ signal }) => apiRequest('/credentials', { signal }),
  });
}

// ── Mutations ──────────────────────────────────────────────────────────────

/**
 * Marks every compliance list stale. `except` names one query to leave alone:
 * a job poll passes its own key, since a query that invalidates itself from
 * its own fetch cancels that fetch and starts over, and never settles.
 */
export function invalidateCompliance(qc: QueryClient, except?: QueryKey) {
  const exceptHash = except ? hashKey(except) : null;
  const predicate = (query: { queryHash: string }) => query.queryHash !== exceptHash;
  qc.invalidateQueries({ queryKey: ['compliance-summary'], predicate });
  qc.invalidateQueries({ queryKey: ['compliance-profiles'], predicate });
  qc.invalidateQueries({ queryKey: ['compliance-assignments'], predicate });
  qc.invalidateQueries({ queryKey: ['compliance-results'], predicate });
  qc.invalidateQueries({ queryKey: ['compliance-host-status'], predicate });
  // The hosts failing a rule (fixing findings); not the fix job polls themselves.
  qc.invalidateQueries({ queryKey: ['compliance-remediation', 'hosts'], predicate });
  // Holds the Meraki scan job polls too (['compliance-meraki', 'scan-job', id]).
  qc.invalidateQueries({ queryKey: ['compliance-meraki'], predicate });
}

export interface ProfilePayload {
  name: string;
  description?: string;
  severity: string;
  rules: unknown[];
}

export function useCreateProfile() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (data: ProfilePayload) =>
      apiRequest('/compliance/profiles', { method: 'POST', body: data }),
    onSuccess: () => invalidateCompliance(qc),
  });
}

export function useUpdateProfile() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, data }: { id: number; data: ProfilePayload }) =>
      apiRequest(`/compliance/profiles/${id}`, { method: 'PUT', body: data }),
    onSuccess: () => invalidateCompliance(qc),
  });
}

export function useDeleteProfile() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: number) =>
      apiRequest(`/compliance/profiles/${id}`, { method: 'DELETE' }),
    onSuccess: () => invalidateCompliance(qc),
  });
}

export interface AssignmentPayload {
  profile_id: number;
  group_id: number;
  credential_id: number;
  interval_seconds: number;
}

export interface BulkAssignPayload {
  profile_ids: number[];
  group_ids: number[];
  credential_id: number;
  interval_seconds: number;
}

/** What a bulk assign returns: the pairs created and the ones that already existed. */
export interface BulkAssignResult {
  created: { id: number; profile_id: number; group_id: number }[];
  skipped: { profile_id: number; group_id: number }[];
  created_count: number;
  skipped_count: number;
}

/** Assign every profile to every inventory group in one request; existing pairs are skipped. */
export function useBulkCreateAssignments() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (data: BulkAssignPayload) =>
      apiRequest<BulkAssignResult>('/compliance/assignments/bulk', {
        method: 'POST',
        body: data,
      }),
    onSuccess: () => invalidateCompliance(qc),
  });
}

export function useUpdateAssignment() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, data }: { id: number; data: Partial<AssignmentPayload & { enabled: boolean }> }) =>
      apiRequest(`/compliance/assignments/${id}`, { method: 'PUT', body: data }),
    onSuccess: () => invalidateCompliance(qc),
  });
}

export function useDeleteAssignment() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: number) =>
      apiRequest(`/compliance/assignments/${id}`, { method: 'DELETE' }),
    onSuccess: () => invalidateCompliance(qc),
  });
}

export function useRunScan() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (data: { host_id: number; profile_id: number; credential_id: number }) =>
      apiRequest<RunScanResult>('/compliance/scan', { method: 'POST', body: data }),
    onSuccess: () => invalidateCompliance(qc),
  });
}

// Bulk and assignment scans run as background jobs: these start one and
// return its id; useComplianceScanJob follows it and refreshes the lists
// when it settles.
export function useRunScanBulk() {
  return useMutation({
    mutationFn: (data: { profile_id: number; credential_id: number; host_ids: number[] }) =>
      apiRequest<ScanJobStart>('/compliance/scan-bulk', { method: 'POST', body: data }),
  });
}

/**
 * Starts one background job scanning several host assignments, each with its
 * own profile, credential and group; an empty list scans every enabled
 * assignment the caller may change. Follow it with useComplianceScanJob.
 */
export function useScanAssignmentsBulk() {
  return useMutation({
    mutationFn: (assignmentIds: number[]) =>
      apiRequest<AssignmentBulkScanStart>('/compliance/assignments/scan-bulk', {
        method: 'POST',
        body: { assignment_ids: assignmentIds },
      }),
  });
}

export function useScanAssignmentNow() {
  return useMutation({
    mutationFn: (assignmentId: number) =>
      apiRequest<ScanJobStart>(`/compliance/assignments/${assignmentId}/scan-now`, {
        method: 'POST',
      }),
  });
}

/**
 * True when polling a scan job again cannot help: the job record is gone
 * (404) or the request is refused (another 4xx). A network failure, a
 * timeout, throttling and a server or proxy error (5xx) are transient: the
 * scan runs on the server whatever happens to one poll.
 */
export function scanJobPollIsFinal(error: unknown): boolean {
  return (
    error instanceof ApiError &&
    error.status >= 400 &&
    error.status < 500 &&
    error.status !== 408 &&
    error.status !== 429
  );
}

/**
 * Milliseconds until the next poll of a scan job, `false` to stop: every
 * 1.5 s while it runs, every 5 s after a transient failure, never once it
 * settled or its record is gone.
 */
export function scanJobPollInterval(state: {
  status: string;
  data?: { status: string };
  error: unknown;
}): number | false {
  if (state.data && state.data.status !== 'running') return false;
  if (state.status === 'error') return scanJobPollIsFinal(state.error) ? false : 5000;
  return 1500;
}

/**
 * Polls one background scan job until it settles. Scans have no push
 * channel, so this refetches every 1.5 s while the job runs and stops on a
 * terminal status or once the job record is gone (a 404 after it expired).
 * One failed poll does not end it: a transient failure is retried and the
 * poll goes on, slower. It also runs while the tab is hidden, since a job
 * record is kept only a few minutes after the job ends. When the job settles
 * it has written results, so every compliance list is refreshed: all but
 * the poll itself, which would otherwise cancel its own fetch and loop.
 */
export function scanJobPollOptions<J extends { status: string }>(
  qc: QueryClient,
  queryKey: QueryKey,
  path: string | null,
): UseQueryOptions<J> {
  return {
    queryKey,
    queryFn: async ({ signal }) => {
      const job = await apiRequest<J>(path as string, { signal });
      if (job.status !== 'running') invalidateCompliance(qc, queryKey);
      return job;
    },
    enabled: path != null,
    refetchInterval: (query) => scanJobPollInterval(query.state),
    refetchIntervalInBackground: true,
    retry: (failureCount, error) => !scanJobPollIsFinal(error) && failureCount < 2,
  };
}

export function useScanJobPoll<J extends { status: string }>(queryKey: QueryKey, path: string | null) {
  const qc = useQueryClient();
  return useQuery<J>(scanJobPollOptions<J>(qc, queryKey, path));
}

export function useComplianceScanJob(jobId: string | null) {
  return useScanJobPoll<ComplianceScanJob | AssignmentBulkScanJob>(
    ['compliance-scan-job', jobId],
    jobId ? `/compliance/scans/${jobId}` : null,
  );
}

export function useLoadBuiltinProfiles() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () =>
      apiRequest<{ loaded: number; skipped: number; total_available: number }>(
        '/compliance/profiles/load-builtin',
        { method: 'POST' },
      ),
    onSuccess: () => invalidateCompliance(qc),
  });
}

// ── Meraki organizations ───────────────────────────────────────────────────
//
// Profiles may carry rules of type "meraki" naming a check against the
// Dashboard API configuration of an organization (DHCP server policy for
// DHCP snooping, port access policies for port security, BPDU guard, ...).
// They are scanned per organization as background jobs, never over SSH.

export type MerakiTargetKind = 'org' | 'network' | 'device' | 'ssid';

export interface MerakiCheck {
  id: string;
  name: string;
  scope: MerakiTargetKind;
  category: string;
  category_label: string;
  description: string;
  ios_equivalent: string;
  params: Record<string, unknown>;
  products: string[];
  /** The profile rule that selects this check with its default parameters. */
  rule: Record<string, unknown>;
}

export interface MerakiComplianceOrg {
  id: number;
  name: string;
  org_id: string;
  has_api_key: boolean;
  is_sample: boolean;
  scanning: boolean;
  last_build_at?: string | null;
}

export interface MerakiAssignment {
  id: number;
  profile_id: number;
  profile_name?: string;
  profile_severity?: string;
  org_ref: number;
  org_name?: string;
  org_identifier?: string;
  org_has_api_key?: boolean;
  enabled: boolean;
  interval_seconds: number;
  last_scan_at?: string | null;
  last_scan_status?: string;
  last_scan_message?: string;
  scanning?: boolean;
}

export interface MerakiResult {
  id: number;
  scan_id: string;
  assignment_id?: number | null;
  profile_id: number;
  profile_name?: string;
  org_ref: number;
  org_name?: string;
  target_kind: MerakiTargetKind | string;
  target_id: string;
  target_name: string;
  network_id: string;
  network_name: string;
  model: string;
  serial: string;
  status: string;
  total_rules: number;
  passed_rules: number;
  failed_rules: number;
  unreadable_rules: number;
  scanned_at?: string;
}

export interface MerakiFinding {
  name: string;
  type?: string;
  check: string;
  scope: string;
  category: string;
  ios_equivalent: string;
  passed: boolean | null;
  detail: string;
  evidence: string[];
  unreadable: boolean;
}

export interface MerakiResultDetail extends MerakiResult {
  findings: MerakiFinding[];
}

export interface MerakiScanResult {
  scan_id: string;
  org_ref: number;
  org_name: string;
  profile_id: number;
  profile_name: string;
  status: string;
  message: string;
  collection_warnings: number;
  duration_seconds: number;
  targets: number;
  compliant: number;
  non_compliant: number;
  errors: number;
}

/** One assignment of a bulk Meraki scan and how its scan ended. */
export interface MerakiBulkScanRow {
  assignment_id: number;
  org_ref: number;
  org_name: string;
  profile_id: number;
  profile_name: string;
  status: 'compliant' | 'non-compliant' | 'error' | 'failed' | string;
  message: string;
  /** Set when the scan stored results ("Show results" filters on it). */
  scan_id: string | null;
  targets: number;
  non_compliant: number;
  errors: number;
}

/** An assignment a bulk Meraki scan left out, and why (e.g. already being scanned). */
export interface MerakiBulkScanSkip {
  assignment_id: number;
  org_ref: number;
  org_name: string;
  profile_id: number;
  profile_name: string;
  reason: string;
}

/** Outcome of a settled bulk Meraki scan job; `bulk` tells it apart from a single scan. */
export interface MerakiBulkScanResult {
  bulk: true;
  assignments_total: number;
  assignments_scanned: number;
  assignments_failed: number;
  orgs_total: number;
  targets: number;
  non_compliant: number;
  errors: number;
  collection_warnings: number;
  results: MerakiBulkScanRow[];
  skipped: MerakiBulkScanSkip[];
}

/** Progress of a running bulk Meraki scan job. */
export interface MerakiBulkScanProgress {
  bulk: true;
  assignments_total: number;
  assignments_done: number;
  orgs_total: number;
  orgs_done: number;
  non_compliant: number;
  errors: number;
  failed: number;
  /** Names of the organizations being collected right now. */
  running_orgs: string[];
  /** Dashboard API calls made, and known so far, by the collections of this job. */
  calls_done?: number;
  calls_total?: number;
}

/** What starting a bulk Meraki scan returns (202). */
export interface MerakiBulkScanStart extends ScanJobStart {
  assignments_total: number;
  skipped: MerakiBulkScanSkip[];
}

/**
 * A Meraki scan job, single (one assignment) or bulk (several assignments,
 * `kind` "meraki-compliance-bulk-scan"); both are polled on the same path.
 */
export interface MerakiScanJob {
  job_id: string;
  kind?: string;
  status: 'running' | 'completed' | 'partial' | 'failed' | string;
  progress: Record<string, unknown>;
  result: MerakiScanResult | MerakiBulkScanResult | null;
  error: string | null;
}

/** True when a Meraki scan job result is the outcome of a bulk scan. */
export function isMerakiBulkScanResult(
  r: MerakiScanResult | MerakiBulkScanResult | null | undefined,
): r is MerakiBulkScanResult {
  return !!r && (r as Partial<MerakiBulkScanResult>).bulk === true;
}

/** True when a Meraki scan job (running or settled) is a bulk scan. */
export function isMerakiBulkScanJob(job: Pick<MerakiScanJob, 'kind' | 'progress' | 'result'>): boolean {
  return (
    job.kind === 'meraki-compliance-bulk-scan' ||
    job.progress?.bulk === true ||
    isMerakiBulkScanResult(job.result)
  );
}

export interface MerakiSummary {
  active_assignments: number;
  targets_scanned: number;
  targets_non_compliant: number;
  targets_error: number;
  last_scan_at: string | null;
  scans_running: number;
}

export type ComplianceExportFormat = 'xlsx' | 'csv';
export type MerakiExportFormat = ComplianceExportFormat;

/** What a host compliance export holds; an omitted filter keeps everything. */
export interface HostExportQuery {
  format?: ComplianceExportFormat;
  profileId?: number | null;
  /** An inventory group. */
  groupId?: number | null;
  /** List passing rules on the profile tabs too, not only the ones to fix. */
  includePassed?: boolean;
}

/**
 * URL of the host compliance export of the latest scan of each host and
 * profile: a workbook (summary, counts per profile and host, remediation
 * plan, one tab of findings per profile) or the findings as CSV.
 */
export function hostExportUrl(query: HostExportQuery = {}): string {
  const params = new URLSearchParams({ format: query.format ?? 'xlsx' });
  if (query.profileId != null) params.set('profile_id', String(query.profileId));
  if (query.groupId != null) params.set('group_id', String(query.groupId));
  if (query.includePassed) params.set('include_passed', 'true');
  return `/api/compliance/export?${params.toString()}`;
}

/** What a Meraki compliance export holds; an omitted filter keeps everything. */
export interface MerakiExportQuery {
  format?: MerakiExportFormat;
  orgRef?: number | null;
  profileId?: number | null;
  /** A topic (check category such as "switching"). */
  category?: string | null;
  /** List passing checks on the topic tabs too, not only the ones to fix. */
  includePassed?: boolean;
}

/**
 * URL of the Meraki compliance export of the latest scan of each target: a
 * workbook (summary, counts per topic and target, remediation plan, one tab
 * of findings per topic) or the findings as CSV.
 */
export function merakiExportUrl(query: MerakiExportQuery = {}): string {
  const params = new URLSearchParams({ format: query.format ?? 'xlsx' });
  if (query.orgRef != null) params.set('org_ref', String(query.orgRef));
  if (query.profileId != null) params.set('profile_id', String(query.profileId));
  if (query.category) params.set('category', query.category);
  if (query.includePassed) params.set('include_passed', 'true');
  return `/api/compliance/meraki/export?${params.toString()}`;
}

export function useMerakiChecks() {
  return useQuery<{ checks: MerakiCheck[]; categories: Record<string, string> }>({
    queryKey: ['compliance-meraki', 'checks'],
    queryFn: ({ signal }) => apiRequest('/compliance/meraki/checks', { signal }),
    staleTime: 10 * 60 * 1000,
  });
}

export function useMerakiComplianceOrgs() {
  return useQuery<MerakiComplianceOrg[]>({
    queryKey: ['compliance-meraki', 'orgs'],
    queryFn: ({ signal }) => apiRequest('/compliance/meraki/orgs', { signal }),
  });
}

export function useMerakiAssignments(profileId?: number) {
  const qs = profileId ? `?profile_id=${profileId}` : '';
  return useQuery<MerakiAssignment[]>({
    queryKey: ['compliance-meraki', 'assignments', profileId ?? 'all'],
    queryFn: ({ signal }) => apiRequest(`/compliance/meraki/assignments${qs}`, { signal }),
    // Keeps the "Scanning" state honest for scans started elsewhere.
    refetchInterval: (query) => (query.state.data?.some((a) => a.scanning) ? 4000 : false),
  });
}

export function useMerakiResults(limit = 200) {
  return useQuery<MerakiResult[]>({
    queryKey: ['compliance-meraki', 'results', limit],
    queryFn: ({ signal }) => apiRequest(`/compliance/meraki/results?limit=${limit}`, { signal }),
  });
}

export function useMerakiResult(id: number | null) {
  return useQuery<MerakiResultDetail>({
    queryKey: ['compliance-meraki', 'result', id],
    queryFn: ({ signal }) => apiRequest(`/compliance/meraki/results/${id}`, { signal }),
    enabled: id != null,
  });
}

export function useMerakiStatus() {
  return useQuery<MerakiResult[]>({
    queryKey: ['compliance-meraki', 'status'],
    queryFn: ({ signal }) => apiRequest('/compliance/meraki/status', { signal }),
  });
}

export function useMerakiSummary() {
  return useQuery<MerakiSummary>({
    queryKey: ['compliance-meraki', 'summary'],
    queryFn: ({ signal }) => apiRequest('/compliance/meraki/summary', { signal }),
  });
}

export function useMerakiScanJob(jobId: string | null) {
  return useScanJobPoll<MerakiScanJob>(
    ['compliance-meraki', 'scan-job', jobId],
    jobId ? `/compliance/meraki/scans/${jobId}` : null,
  );
}

export interface MerakiBulkAssignPayload {
  profile_ids: number[];
  org_refs: number[];
  interval_seconds: number;
}

/** What a bulk assign returns: the pairs created and the ones that already existed. */
export interface MerakiBulkAssignResult {
  created: { id: number; profile_id: number; org_ref: number }[];
  skipped: { profile_id: number; org_ref: number }[];
  created_count: number;
  skipped_count: number;
}

/** Assign every profile to every organization in one request; existing pairs are skipped. */
export function useBulkCreateMerakiAssignments() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (data: MerakiBulkAssignPayload) =>
      apiRequest<MerakiBulkAssignResult>('/compliance/meraki/assignments/bulk', {
        method: 'POST',
        body: data,
      }),
    onSuccess: () => invalidateCompliance(qc),
  });
}

export function useUpdateMerakiAssignment() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, data }: { id: number; data: { enabled?: boolean; interval_seconds?: number } }) =>
      apiRequest(`/compliance/meraki/assignments/${id}`, { method: 'PUT', body: data }),
    onSuccess: () => invalidateCompliance(qc),
  });
}

export function useDeleteMerakiAssignment() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: number) =>
      apiRequest(`/compliance/meraki/assignments/${id}`, { method: 'DELETE' }),
    onSuccess: () => invalidateCompliance(qc),
  });
}

export function useRunMerakiScan() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (data: { profile_id: number; org_ref: number }) =>
      apiRequest<ScanJobStart>('/compliance/meraki/scan', {
        method: 'POST',
        body: data,
      }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['compliance-meraki', 'assignments'] }),
  });
}

export function useScanMerakiAssignmentNow() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (assignmentId: number) =>
      apiRequest<ScanJobStart>(
        `/compliance/meraki/assignments/${assignmentId}/scan-now`,
        { method: 'POST' },
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['compliance-meraki', 'assignments'] }),
  });
}

/**
 * Scan several Meraki assignments as one background job; an empty list scans
 * every enabled assignment.
 */
export function useRunMerakiScanBulk() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (assignmentIds: number[]) =>
      apiRequest<MerakiBulkScanStart>('/compliance/meraki/scan-bulk', {
        method: 'POST',
        body: { assignment_ids: assignmentIds },
      }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['compliance-meraki', 'assignments'] }),
  });
}

export function useDeleteMerakiResult() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: number) => apiRequest(`/compliance/meraki/results/${id}`, { method: 'DELETE' }),
    onSuccess: () => invalidateCompliance(qc),
  });
}
