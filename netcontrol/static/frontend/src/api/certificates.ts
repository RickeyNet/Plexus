/**
 * Certificate inventory: API types and hooks. Backend endpoints under
 * /api/monitoring/certificates (reads: monitoring; check now and manual
 * entries: monitoring.write) and /api/admin/monitoring/certificates (settings
 * and overrides: admin). The types mirror those endpoints' JSON.
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { apiRequest } from './client';

export type CertificateSource = 'scan' | 'manual' | 'opnsense' | 'bigip';
export type CertificateTier = 'valid' | 'expiring' | 'critical' | 'expired' | 'unknown';

export interface Certificate {
  /** Unique across sources: `scan:12`, `manual:3`, `opnsense:<source>:<entity>`, `bigip:<source>:<entity>`. */
  key: string;
  /** null for an OPNsense or BIG-IP certificate (read only). */
  id: number | null;
  source: CertificateSource;
  host_id: number | null;
  hostname: string | null;
  ip_address: string | null;
  port: number | null;
  name: string;
  location: string;
  notes: string;
  /** `ok` / `missing` (checked), `manual`, `tracked` (OPNsense, BIG-IP). */
  status: string;
  detail: string;
  subject: string;
  common_name: string;
  issuer: string;
  issuer_common_name: string;
  sans: string[];
  serial: string;
  signature_algorithm: string;
  signature_hash: string;
  key_type: string;
  key_bits: number | null;
  not_before: string | null;
  not_after: string | null;
  days_left: number | null;
  tier: CertificateTier;
  fingerprint_sha256: string;
  trusted: boolean | null;
  self_signed: boolean;
  name_matches: boolean | null;
  /** Weak key or signature findings (empty when none). */
  weak: string[];
  /** What already alerts on this certificate's expiry ("" when this list does). */
  covered_by: string;
  first_seen_at: string | null;
  last_seen_at: string | null;
  last_checked_at: string | null;
  changed_at: string | null;
  created_by: string;
  read_only: boolean;
}

export interface CertificateList {
  certificates: Certificate[];
  warning_days: number;
  critical_days: number;
  enabled: boolean;
}

export interface CertificateChainEntry {
  subject: string;
  issuer: string;
  not_after: string;
  fingerprint_sha256: string;
  key_type: string;
  key_bits: number | null;
  signature_algorithm: string;
  self_signed: boolean;
  is_ca: boolean;
}

export interface CertificateChange {
  changed_at: string | null;
  old_fingerprint: string;
  new_fingerprint: string;
  old_not_after: string | null;
  new_not_after: string | null;
  old_issuer: string;
  new_issuer: string;
}

export interface CertificateDetail extends Certificate {
  chain: CertificateChainEntry[];
  changes: CertificateChange[];
  schedule: { next_scan_at: string | null; last_scan_at: string | null; last_result: string } | null;
}

export interface ManualCertificateInput {
  name: string;
  /** ISO date or time. */
  not_after: string;
  host_id: number | null;
  location: string;
  notes: string;
  common_name: string;
  issuer: string;
}

export interface CertificateCheckResult {
  host_id: number;
  /** Why the host was not contacted ("" when it was). */
  skipped: string;
  ports: { port: number; status: 'ok' | 'missing' | 'none'; detail: string }[];
}

export interface CertificateSettings {
  enabled: boolean;
  interval_hours: number;
  concurrency: number;
  timeout_seconds: number;
  ports: number[];
  warning_days: number;
  critical_days: number;
  weak_alerts: boolean;
  change_alerts: boolean;
}

export interface CertificateOverride {
  scope: 'host' | 'group';
  host_id: number | null;
  group_id: number | null;
  name: string | null;
  /** null: as its group / the global setting; false: opted out. */
  enabled: boolean | null;
  ports: number[];
  updated_by: string;
  updated_at: string | null;
}

export interface CertificateOverrideInput {
  enabled: boolean | null;
  ports: number[];
}

export const certificateKeys = {
  all: ['certificates'] as const,
  list: (hostId: number | null) => ['certificates', 'list', hostId] as const,
  detail: (id: number | null) => ['certificates', 'detail', id] as const,
  settings: ['admin', 'certificates', 'settings'] as const,
  overrides: ['admin', 'certificates', 'overrides'] as const,
};

/** Every certificate the caller may see; `hostId` keeps one host's. */
export function useCertificates(hostId: number | null = null) {
  return useQuery<CertificateList>({
    queryKey: certificateKeys.list(hostId),
    queryFn: ({ signal }) =>
      apiRequest(hostId != null ? `/monitoring/certificates?host_id=${hostId}` : '/monitoring/certificates', {
        signal,
      }),
  });
}

export function useCertificateDetail(id: number | null) {
  return useQuery<CertificateDetail>({
    queryKey: certificateKeys.detail(id),
    queryFn: ({ signal }) => apiRequest(`/monitoring/certificates/${id}`, { signal }),
    enabled: id != null,
  });
}

export function useCheckHostCertificates() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (hostId: number) =>
      apiRequest<CertificateCheckResult>(`/monitoring/certificates/hosts/${hostId}/check`, { method: 'POST' }),
    onSuccess: () => qc.invalidateQueries({ queryKey: certificateKeys.all }),
  });
}

export function useSaveManualCertificate() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, input }: { id: number | null; input: ManualCertificateInput }) =>
      id == null
        ? apiRequest<Certificate>('/monitoring/certificates', { method: 'POST', body: input })
        : apiRequest<Certificate>(`/monitoring/certificates/${id}`, { method: 'PUT', body: input }),
    onSuccess: () => qc.invalidateQueries({ queryKey: certificateKeys.all }),
  });
}

export function useDeleteCertificate() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: number) => apiRequest(`/monitoring/certificates/${id}`, { method: 'DELETE' }),
    onSuccess: () => qc.invalidateQueries({ queryKey: certificateKeys.all }),
  });
}

export function useCertificateSettings(enabled = true) {
  return useQuery<CertificateSettings>({
    queryKey: certificateKeys.settings,
    queryFn: ({ signal }) => apiRequest('/admin/monitoring/certificates/settings', { signal }),
    enabled,
  });
}

export function useUpdateCertificateSettings() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (data: CertificateSettings) =>
      apiRequest<CertificateSettings>('/admin/monitoring/certificates/settings', { method: 'PUT', body: data }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: certificateKeys.settings });
      qc.invalidateQueries({ queryKey: certificateKeys.all });
    },
  });
}

export function useCertificateOverrides(enabled = true) {
  return useQuery<{ overrides: CertificateOverride[] }>({
    queryKey: certificateKeys.overrides,
    queryFn: ({ signal }) => apiRequest('/admin/monitoring/certificates/overrides', { signal }),
    enabled,
  });
}

export function useSetCertificateOverride() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ scope, refId, input }: { scope: 'host' | 'group'; refId: number; input: CertificateOverrideInput }) =>
      apiRequest<{ overrides: CertificateOverride[] }>(`/admin/monitoring/certificates/overrides/${scope}/${refId}`, {
        method: 'PUT',
        body: input,
      }),
    onSuccess: () => qc.invalidateQueries({ queryKey: certificateKeys.overrides }),
  });
}
