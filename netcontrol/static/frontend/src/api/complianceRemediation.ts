import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { apiRequest } from './client';
import { invalidateCompliance, useScanJobPoll, type ScanJobStart, type ScanJobStatus } from './compliance';

// Fixing failed host compliance rules on devices
// (netcontrol/routes/compliance_remediation.py).

export type RemediationRisk = 'low' | 'medium' | 'high';

/** A rule's fix: its commands and what they do to the device. */
export interface RemediationRule {
  name: string;
  type?: string | null;
  pattern?: string | null;
  remediation: string[] | null;
  remediation_description?: string | null;
  remediation_impact?: string | null;
  /** Missing on a custom rule nobody rated. */
  remediation_risk?: RemediationRisk | null;
  /** The commands hold example values that must be edited before a push. */
  remediation_needs_edit?: boolean | null;
  /** The example values found in the commands (documentation addresses, <placeholders>). */
  remediation_placeholders?: string[] | null;
}

export interface RemediationRulesResponse {
  profile_id: number;
  profile_name: string;
  /** The caller may change the commands before a push (deployments.write). */
  can_edit_commands: boolean;
  rules: RemediationRule[];
}

/** A host whose latest scan for the profile fails the rule. */
export interface RemediationHost {
  host_id: number;
  hostname: string;
  ip_address: string;
  group_id: number | null;
  result_id: number;
  scanned_at: string | null;
  detail: string;
  /** The caller may change this host (only writable hosts can be fixed). */
  writable: boolean;
  /** Lines of its latest config backup the fix touches (secrets masked); null with no backup. */
  config_lines: string[] | null;
  config_captured_at: string | null;
  /** With `commands_per_host`: what the fix pushes to this host; null when its config is not known here. */
  commands: string[] | null;
}

export interface RemediationHostsResponse {
  profile_id: number;
  profile_name: string;
  rule: RemediationRule;
  can_edit_commands: boolean;
  /** The fix is fitted to each host (its VTY blocks): see the host's `commands`. */
  commands_per_host: boolean;
  hosts: RemediationHost[];
}

export interface RemediateRequest {
  result_id: number;
  rule_name: string;
  credential_id: number;
  dry_run?: boolean;
  /** Edited commands; omit to push the rule's own. */
  commands?: string[];
  /** False: running-config only, so a reload reverts the fix. */
  save_config?: boolean;
}

export interface RemediateResponse {
  dry_run: boolean;
  host: string;
  rule: string;
  commands: string[];
  edited: boolean;
  save_config: boolean;
  rule_now_passes?: boolean;
  rescan_id?: number;
  rescan_passed?: number;
  rescan_total?: number;
  message: string;
}

export interface BulkRemediateRequest {
  profile_id: number;
  rule_name: string;
  host_ids: number[];
  credential_id: number;
  commands?: string[];
  save_config: boolean;
  /** Required for a high-risk fix. */
  acknowledge_risk: boolean;
}

export type RemediationOutcome = 'applied' | 'still_failing' | 'failed' | 'skipped';

export interface RemediationHostOutcome {
  host_id: number;
  hostname: string;
  ip_address?: string | null;
  outcome: RemediationOutcome;
  /** Why it failed or was skipped. */
  error: string | null;
  rule_now_passes?: boolean;
  rescan_id?: number;
  rescan_passed?: number;
  rescan_total?: number;
}

export interface RemediationJobCounts {
  applied: number;
  still_failing: number;
  failed: number;
  skipped: number;
}

export interface RemediationJob {
  job_id: string;
  kind: string;
  status: ScanJobStatus;
  progress: RemediationJobCounts & {
    hosts_total: number;
    hosts_done: number;
    profile_id: number;
    profile_name: string;
    rule_name: string;
  };
  result: (RemediationJobCounts & { hosts_total: number; results: RemediationHostOutcome[] }) | null;
  error: string | null;
}

export function useRemediationRules(profileId: number | null) {
  return useQuery<RemediationRulesResponse>({
    queryKey: ['compliance-remediation', 'rules', profileId],
    queryFn: ({ signal }) => apiRequest(`/compliance/remediation/rules?profile_id=${profileId}`, { signal }),
    enabled: profileId != null,
  });
}

export function useRemediationHosts(profileId: number | null, ruleName: string | null) {
  return useQuery<RemediationHostsResponse>({
    queryKey: ['compliance-remediation', 'hosts', profileId, ruleName],
    queryFn: ({ signal }) => {
      const qs = new URLSearchParams({ profile_id: String(profileId), rule_name: ruleName ?? '' });
      return apiRequest(`/compliance/remediation/hosts?${qs.toString()}`, { signal });
    },
    enabled: profileId != null && !!ruleName,
  });
}

/** Fix one rule on the host of one scan result (`dry_run` previews). */
export function useRemediateFinding() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (data: RemediateRequest) =>
      apiRequest<RemediateResponse>('/compliance/remediate', { method: 'POST', body: data }),
    onSuccess: () => invalidateCompliance(qc),
  });
}

/** Start fixing one rule on chosen hosts; follow it with useRemediationJob. */
export function useBulkRemediate() {
  return useMutation({
    mutationFn: (data: BulkRemediateRequest) =>
      apiRequest<ScanJobStart & { hosts_total: number }>('/compliance/remediate-bulk', {
        method: 'POST',
        body: data,
      }),
  });
}

/**
 * Polls a bulk fix job until it settles, then refreshes the compliance lists
 * (the failing-host lists included, see invalidateCompliance).
 */
export function useRemediationJob(jobId: string | null) {
  return useScanJobPoll<RemediationJob>(
    ['compliance-remediation', 'job', jobId],
    jobId ? `/compliance/remediation-jobs/${jobId}` : null,
  );
}
