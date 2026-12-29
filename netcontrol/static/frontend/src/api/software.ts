/**
 * Software version tracker API - the versions every tracked device runs,
 * their spread per platform, the advisories and Cisco field notices they are
 * checked against, the resulting alerts, and the Cisco PSIRT sync.
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { apiRequest } from './client';
import type { SoftwareEolState, SoftwareEolStatus } from './softwareEol';

// ── Types ──────────────────────────────────────────────────────────────────

export type Severity = 'critical' | 'high' | 'medium' | 'low' | 'info';

/** A catalogue entry: a security advisory (PSIRT, GitHub, imported, by hand) or a Cisco field notice. */
export type AdvisoryKind = 'advisory' | 'field-notice';

export type DeviceLifecycleStatus = SoftwareEolState | 'end_of_sale';

export interface SoftwareDevice {
  id: number;
  /** `host:<id>` for an inventory host, `<provider>:<org_ref>:<serial>` for a topology device. */
  device_key: string;
  source: 'inventory' | 'meraki' | 'cato' | 'fmc' | 'panorama' | 'appgate' | 'opnsense' | string;
  org_ref: number;
  host_id: number | null;
  name: string;
  model: string;
  serial: string;
  /** Inventory group, Meraki network, Cato site, Cisco FMC or Panorama box (device, HA pair or cluster) Appgate site or OPNsense firewall. */
  site: string;
  org_name: string;
  platform: string;
  platform_label?: string;
  version: string;
  raw_version: string;
  previous_version: string;
  changed_at: string;
  first_seen: string;
  last_seen: string;
  behind_newest?: boolean;
  /** Application probes: the newer release the application reports as available. */
  update_available?: string;
  alert_count?: number;
  /** All open alerts for this device, including acknowledged ones. */
  alerts_by_severity?: Record<string, number>;
  unacknowledged_alerts?: number;
  worst_severity?: string;
  /** End-of-life status of the release series the device runs. */
  lifecycle?: SoftwareEolStatus | null;
  /** The worse of the series and hardware statuses, for the Versions filter. */
  lifecycle_status?: DeviceLifecycleStatus;
  /**
   * The hardware status the vendor reports (Meraki): '' when none, absent
   * from an older server.
   */
  eox_status?: string;
  /** `YYYY-MM-DD`, '' when the vendor gave none. */
  eox_end_of_sale?: string;
  eox_end_of_support?: string;
}

export type HardwareEoxStatus = 'end_of_sale' | 'end_of_support' | 'near_end_of_support';

export interface SoftwareVersionCount {
  version: string;
  count: number;
  behind_newest: boolean;
}

export interface SoftwarePlatformSpread {
  platform: string;
  label: string;
  device_count: number;
  version_count: number;
  newest_version: string;
  most_common_version: string;
  behind_newest: number;
  versions: SoftwareVersionCount[];
}

export interface SoftwareAdvisory {
  id?: number;
  /** A field notice's ID is stored as `FN74035`. */
  advisory_id: string;
  kind: AdvisoryKind;
  source: 'manual' | 'import' | 'cisco-psirt' | string;
  title: string;
  severity: Severity | string;
  cvss: number | null;
  /** '' = every platform. */
  platform: string;
  /** Case-insensitive substring of the model; '' = every model. */
  product_match: string;
  /** Version specifications; `*` alone = every version (a hardware field notice matched by model). */
  affected_versions: string[];
  fixed_versions: string[];
  cves: string[];
  /** Cisco bug IDs, such as `CSCwf67316`. */
  bug_ids: string[];
  url: string;
  published: string;
  summary: string;
  enabled: boolean;
  created_at?: string;
  updated_at?: string;
  /** Where the severity comes from; only `default` and `enriched` are changed by CVE enrichment. */
  severity_source?: SeveritySource;
  /** `nvd` when the CVSS score was filled in from NVD; '' when it is the advisory's own. */
  cvss_source?: string;
  /** A CVE of the advisory is in the CISA Known Exploited Vulnerabilities catalogue. */
  known_exploited?: boolean;
  kev_date_added?: string;
  kev_due_date?: string;
  /** CISA's knownRansomwareCampaignUse: 'Known', 'Unknown' or ''. */
  kev_ransomware?: string;
  enriched_at?: string;
}

export type SeveritySource = 'default' | 'enriched' | 'vendor' | 'admin';

export interface SoftwareAdvisoryPayload {
  /** A field notice's number may be typed `FN74035`, `FN 74035` or `74035`; the server stores `FN74035`. */
  advisory_id: string;
  /** Omit for a security advisory. */
  kind?: AdvisoryKind;
  title?: string;
  severity?: string;
  cvss?: number | null;
  platform?: string;
  product_match?: string;
  affected_versions: string[];
  fixed_versions?: string[];
  cves?: string[];
  /** `CSC` + 2 letters + 5 digits each; the server rejects anything else. */
  bug_ids?: string[];
  url?: string;
  published?: string;
  summary?: string;
  enabled?: boolean;
  /** 'admin': the severity is the administrator's; 'default': CVE enrichment may set it. Omit to infer. */
  severity_source?: 'admin' | 'default';
}

export interface SoftwareAlert {
  id: number;
  device_key: string;
  advisory_id: string;
  /** The kind of the catalogue entry the alert is on. */
  kind: AdvisoryKind;
  severity: Severity | string;
  first_seen: string;
  last_seen: string;
  acknowledged_at: string;
  acknowledged_by: string;
  resolved_at: string;
  acknowledged: boolean;
  resolved: boolean;
  title: string;
  url: string;
  cvss: number | null;
  advisory_source: string;
  /** `unconfirmed`: a Meraki advisory that states no affected version, matched to every device of the family. */
  match_confidence?: 'confirmed' | 'unconfirmed' | string;
  match_note?: string;
  fixed_versions: string[];
  cves: string[];
  bug_ids: string[];
  device_name: string | null;
  model: string | null;
  version: string | null;
  platform: string | null;
  site: string | null;
  org_name: string | null;
  device_source: string | null;
  host_id: number | null;
  severity_source?: string;
  known_exploited?: boolean;
  kev_date_added?: string;
  kev_due_date?: string;
  kev_ransomware?: string;
}

export interface SoftwareVersionChange {
  device_key: string;
  name: string;
  platform: string;
  model: string;
  site: string;
  source: string;
  previous_version: string;
  version: string;
  changed_at: string;
}

export interface SoftwareSettings {
  refresh_interval_seconds: number;
  notify_enabled: boolean;
  notify_min_severity: Severity | string;
  psirt_enabled: boolean;
  psirt_client_id: string;
  has_psirt_secret: boolean;
  psirt_interval_seconds: number;
  psirt_last_sync_at: string;
  psirt_last_sync_status: string;
  psirt_last_sync_message: string;
  psirt_platforms: string[];
  /** Cisco product search for Meraki families (needs the PSIRT credentials). */
  meraki_advisories_enabled?: boolean;
  meraki_firmware_status_enabled?: boolean;
  meraki_eox_alerts_enabled?: boolean;
  /** NVD second source for Meraki advisories that state no versions. */
  meraki_nvd_enabled?: boolean;
  meraki_max_pages?: number;
  last_refresh_at: string;
  /** Days before a series' end of life that it counts as ending. */
  eol_warn_days?: number;
  /** NVD / CISA KEV enrichment of the advisories' CVE ids (off by default). */
  cve_enrichment_enabled?: boolean;
  has_nvd_api_key?: boolean;
  /** '' = the default address (nvd_default_url / kev_default_url). */
  nvd_base_url?: string;
  kev_url?: string;
  nvd_default_url?: string;
  kev_default_url?: string;
  cve_last_run_at?: string;
  cve_last_run_status?: string;
  cve_last_run_message?: string;
  cve_last_run_counts?: CveEnrichmentCounts;
  cve_running?: boolean;
  /** GitHub security advisories of the monitored applications (off by default). */
  ghsa_enabled?: boolean;
  ghsa_repositories?: string[];
  ghsa_last_sync_at?: string;
  ghsa_last_sync_status?: string;
  ghsa_last_sync_message?: string;
  ghsa_running?: boolean;
  /** Admin settings view only: where the connectivity check's path traces start. */
  connectivity_source_address?: string;
  /** Admin settings view only: the user (name or email) the connectivity check's path traces are from. */
  connectivity_source_user?: string;
}

export interface CveEnrichmentCounts {
  cves?: number;
  looked_up?: number;
  failed?: number;
  remaining?: number;
  known_exploited?: number;
  kev_downloaded?: boolean;
  advisories_updated?: number;
  became_known_exploited?: number;
}

export interface SoftwareSettingsPayload {
  refresh_interval_seconds?: number;
  notify_enabled?: boolean;
  notify_min_severity?: string;
  psirt_enabled?: boolean;
  psirt_client_id?: string;
  /** Write-only: omit to keep the stored secret, '' to clear it. */
  psirt_client_secret?: string;
  psirt_interval_seconds?: number;
  meraki_advisories_enabled?: boolean;
  meraki_firmware_status_enabled?: boolean;
  meraki_eox_alerts_enabled?: boolean;
  meraki_nvd_enabled?: boolean;
  /** 1-20. */
  meraki_max_pages?: number;
  eol_warn_days?: number;
  cve_enrichment_enabled?: boolean;
  /** Write-only: omit to keep the stored key, '' to clear it. */
  nvd_api_key?: string;
  nvd_base_url?: string;
  kev_url?: string;
  ghsa_enabled?: boolean;
  /** An IP address, '' to clear it. */
  connectivity_source_address?: string;
  /** A user name or email, '' to clear it. */
  connectivity_source_user?: string;
}

export interface SoftwareSummary {
  devices: number;
  platforms: number;
  versions: number;
  behind_newest: number;
  open_alerts: number;
  unacknowledged_alerts: number;
  /** Open alerts of severity critical or high. */
  critical_alerts: number;
  alerts_by_severity: Record<string, number>;
  /** Every catalogue entry, field notices included. */
  advisories: number;
  /** The catalogue entries that are field notices. */
  field_notices: number;
  enabled_advisories: number;
  sources: Record<string, number>;
  /** Counts by lifecycle_status for the devices in this response. */
  lifecycle?: Record<DeviceLifecycleStatus, number>;
  last_refresh_at: string;
}

export interface SoftwarePlatformInfo {
  key: string;
  label: string;
  /** Cisco PSIRT can be asked about this platform's versions. */
  psirt: boolean;
}

/** One advisory source of a platform's coverage. */
export interface SoftwareCoverageSource {
  /** `manual`, `import`, `cisco-psirt`, `cisco-psirt-meraki` or `github-ghsa`. */
  source: string;
  advisories: number;
  /** `ok`, or the reason code of a source that is not checking. */
  status: string;
  /** UTC start of the last answered sync; empty for entered sources and before a first run. */
  last_sync_at: string;
}

/** What checks one platform's tracked devices for advisories. */
export interface SoftwareAdvisoryCoverage {
  platform: string;
  label: string;
  devices: number;
  advisories: number;
  unconfirmed: number;
  sources: SoftwareCoverageSource[];
  /** Empty when the platform is checked, else why nothing checks it (a code). */
  reason: string;
}

export interface SoftwareOverview {
  summary: SoftwareSummary;
  platforms: SoftwarePlatformSpread[];
  platform_catalog: SoftwarePlatformInfo[];
  severities: string[];
  /** With `search`: the devices that match, or that have an open alert on a matching entry. */
  devices: SoftwareDevice[];
  /** With `search`: the alerts of the listed devices. */
  alerts: SoftwareAlert[];
  /** With `search`: entries whose ID, title, CVE or bug ID match, or with an open alert on a listed device. */
  advisories: SoftwareAdvisory[];
  /** The catalogue size before the search filter. */
  advisories_total: number;
  changes: SoftwareVersionChange[];
  settings: SoftwareSettings;
  /** One entry per platform with a tracked device. Absent from a server older than the field. */
  advisory_coverage?: SoftwareAdvisoryCoverage[];
}

export interface SoftwareRefreshResult {
  devices: number;
  added: number;
  changed: number;
  removed: number;
  changes: { device_key: string; name: string; from_version: string; to_version: string }[];
  refreshed_at: string;
  alerts: { open: number; new: number; reopened: number; resolved: number; notified: number };
}

export interface SoftwareHistoryEntry {
  version: string;
  platform: string;
  seen_from: string;
  seen_until: string;
}

export interface PsirtSyncJob {
  job_id: string;
  status: 'running' | 'completed' | 'partial' | 'failed';
  progress: { phase?: string; done?: number; total?: number; current?: string };
  result: {
    versions_checked?: number;
    advisories?: number;
    errors?: string[];
    message?: string;
    alerts?: { open: number; new: number };
  } | null;
  error: string | null;
}

export interface CveEnrichmentJob {
  job_id: string;
  status: 'running' | 'completed' | 'partial' | 'failed';
  progress: { phase?: string; done?: number; total?: number; current?: string };
  result: { status?: string; message?: string; counts?: CveEnrichmentCounts; errors?: string[] } | null;
  error: string | null;
}

// ── Query keys ─────────────────────────────────────────────────────────────

export const KEYS = {
  overview: (platform: string, source: string, search: string) =>
    ['software-overview', platform, source, search] as const,
  history: (deviceKey: string) => ['software-history', deviceKey] as const,
  deviceAlerts: (deviceKey: string) => ['software-device-alerts', deviceKey] as const,
  settings: ['software-settings'] as const,
  psirtJob: (jobId: string | null) => ['software-psirt-job', jobId] as const,
  cveJob: (jobId: string | null) => ['software-cve-job', jobId] as const,
};

function invalidateAll(qc: ReturnType<typeof useQueryClient>) {
  qc.invalidateQueries({ queryKey: ['software-overview'] });
  qc.invalidateQueries({ queryKey: ['software-settings'] });
  qc.invalidateQueries({ queryKey: ['software-device-alerts'] });
}

// ── Queries ────────────────────────────────────────────────────────────────

interface SoftwareFilters {
  platform?: string;
  source?: string;
  search?: string;
  eolFilter?: string;
}

function softwareQuery({ platform, source, search, eolFilter }: SoftwareFilters) {
  const params = new URLSearchParams();
  if (platform) params.set('platform', platform);
  if (source) params.set('source', source);
  if (search?.trim()) params.set('search', search.trim());
  if (eolFilter) params.set('eol_status', eolFilter);
  return params.size ? `?${params}` : '';
}

/** The overview filters end of life locally; the workbook needs that choice too. */
export function softwareExportUrl(filters: SoftwareFilters = {}): string {
  return `/api/software/export${softwareQuery(filters)}`;
}

export function useSoftwareOverview(platform: string, source: string, search: string) {
  return useQuery<SoftwareOverview>({
    queryKey: KEYS.overview(platform, source, search),
    queryFn: ({ signal }) => apiRequest(`/software/overview${softwareQuery({ platform, source, search })}`, { signal }),
  });
}

export function useSoftwareHistory(deviceKey: string | null) {
  return useQuery<{ device_key: string; history: SoftwareHistoryEntry[] }>({
    queryKey: KEYS.history(deviceKey ?? ''),
    queryFn: ({ signal }) => apiRequest(`/software/history?device_key=${encodeURIComponent(deviceKey!)}`, { signal }),
    enabled: !!deviceKey,
  });
}

/** One tracked device's open alerts, each with its advisory's fields, most severe first. */
export function useSoftwareDeviceAlerts(deviceKey: string | null) {
  return useQuery<{ alerts: SoftwareAlert[] }>({
    queryKey: KEYS.deviceAlerts(deviceKey ?? ''),
    queryFn: ({ signal }) => apiRequest(`/software/alerts?device_key=${encodeURIComponent(deviceKey!)}`, { signal }),
    enabled: !!deviceKey,
  });
}

export function useSoftwareSettings(enabled: boolean) {
  return useQuery<{ settings: SoftwareSettings }>({
    queryKey: KEYS.settings,
    queryFn: ({ signal }) => apiRequest('/software/settings', { signal }),
    enabled,
  });
}

export function usePsirtSyncJob(jobId: string | null) {
  return useQuery<PsirtSyncJob>({
    queryKey: KEYS.psirtJob(jobId),
    queryFn: ({ signal }) => apiRequest(`/software/psirt/jobs/${jobId}`, { signal }),
    enabled: jobId != null,
    // A sync is a background job with no push channel; poll until it settles.
    refetchInterval: (query) => (query.state.data?.status === 'running' ? 2000 : false),
  });
}

export function useCveEnrichmentJob(jobId: string | null) {
  return useQuery<CveEnrichmentJob>({
    queryKey: KEYS.cveJob(jobId),
    queryFn: ({ signal }) => apiRequest(`/software/cve-enrichment/jobs/${jobId}`, { signal }),
    enabled: jobId != null,
    // A run is a background job (NVD is asked at its rate limit); poll until it settles.
    refetchInterval: (query) => (query.state.data?.status === 'running' ? 2000 : false),
  });
}

// ── Mutations ──────────────────────────────────────────────────────────────

export function useRefreshSoftware() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => apiRequest<SoftwareRefreshResult>('/software/refresh', { method: 'POST' }),
    onSuccess: () => invalidateAll(qc),
  });
}

export function useSaveSoftwareAdvisory() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ payload, existing }: { payload: SoftwareAdvisoryPayload; existing: boolean }) =>
      existing
        ? apiRequest(`/software/advisories/${encodeURIComponent(payload.advisory_id)}`, {
            method: 'PUT',
            body: payload,
          })
        : apiRequest('/software/advisories', { method: 'POST', body: payload }),
    onSuccess: () => invalidateAll(qc),
  });
}

export function useDeleteSoftwareAdvisory() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (advisoryId: string) =>
      apiRequest(`/software/advisories/${encodeURIComponent(advisoryId)}`, { method: 'DELETE' }),
    onSuccess: () => invalidateAll(qc),
  });
}

export function useImportSoftwareAdvisories() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (advisories: SoftwareAdvisoryPayload[]) =>
      apiRequest<{ imported: number }>('/software/advisories/import', {
        method: 'POST',
        body: { advisories },
      }),
    onSuccess: () => invalidateAll(qc),
  });
}

export function useAcknowledgeSoftwareAlert() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (alertId: number) =>
      apiRequest(`/software/alerts/${alertId}/acknowledge`, { method: 'POST' }),
    onSuccess: () => invalidateAll(qc),
  });
}

export function useSaveSoftwareSettings() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (payload: SoftwareSettingsPayload) =>
      apiRequest<{ settings: SoftwareSettings }>('/software/settings', { method: 'PUT', body: payload }),
    onSuccess: () => invalidateAll(qc),
  });
}

export function useTestPsirt() {
  return useMutation({
    mutationFn: () => apiRequest<{ ok: boolean; message: string }>('/software/psirt/test', { method: 'POST' }),
  });
}

/** Admin: list the GitHub advisories of the monitored applications now. */
export function useSyncGhsa() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () =>
      apiRequest<{ status: string; upserted: number; withdrawn: number; unmapped: number; errors: string[]; message: string }>(
        '/software/ghsa/sync',
        { method: 'POST' },
      ),
    onSuccess: () => invalidateAll(qc),
  });
}

export function useStartPsirtSync() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => apiRequest<{ job_id: string }>('/software/psirt/sync', { method: 'POST' }),
    onSuccess: () => invalidateAll(qc),
  });
}

export function useStartCveEnrichment() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => apiRequest<{ job_id: string }>('/software/cve-enrichment/run', { method: 'POST' }),
    onSuccess: () => invalidateAll(qc),
  });
}

// ── Feed connectivity check (admin) ─────────────────────────────────────────

export type ConnectivityStatus = 'ok' | 'warn' | 'fail' | 'skipped';

export interface ConnectivityTraceHop {
  label: string;
  in: string;
  out: string;
  status: string;
}

export interface ConnectivityTraceResult {
  destination: string;
  applies?: boolean;
  /** allowed | blocked | partial | unknown | unreachable */
  verdict: string;
  summary: string;
  internet?: boolean;
  delivered_to?: string;
  stopped_at?: string;
  decided_by?: string;
  egress?: string;
  nat?: string[];
  hops: ConnectivityTraceHop[];
}

export interface ConnectivityStage {
  key: 'address' | 'dns' | 'guard' | 'path' | 'request';
  label: string;
  status: ConnectivityStatus;
  message: string;
  detail: string;
  hint: string;
  /** Live request: the HTTP status of the answer. */
  http_status?: number;
  /** Live request: the kind of failure (dns, tls, proxy, refused, timeout, ...). */
  error?: string;
  trace?: {
    source: string;
    /** The user the traces are from, '' for none. */
    source_user?: string;
    target: string;
    protocol: string;
    port: number;
    via_proxy: boolean;
    results: ConnectivityTraceResult[];
  };
}

export interface ConnectivitySource {
  key: string;
  label: string;
  used_by: string;
  enabled: boolean;
  url: string;
  mirror: boolean;
  status: Exclude<ConnectivityStatus, 'skipped'>;
  summary: string;
  stages: ConnectivityStage[];
}

export interface ConnectivityReport {
  checked_at: string;
  source_address: string;
  /** The user the path traces were from, '' for none. */
  source_user?: string;
  counts: { ok: number; warn: number; fail: number };
  sources: ConnectivitySource[];
}

export interface ConnectivityCheckInput {
  /** The Plexus server's address on its network, '' for none (no path traces). */
  sourceAddress: string;
  /** The user (name or email) the server's traffic is known by, '' for none. */
  sourceUser: string;
}

/** Check every advisory feed from the server; the given address and user are saved as the stored ones. */
export function useCheckSourceConnectivity() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ sourceAddress, sourceUser }: ConnectivityCheckInput) =>
      apiRequest<ConnectivityReport>('/software/sources/check', {
        method: 'POST',
        body: { source_address: sourceAddress, source_user: sourceUser },
      }),
    onSuccess: () => qc.invalidateQueries({ queryKey: KEYS.settings }),
  });
}
