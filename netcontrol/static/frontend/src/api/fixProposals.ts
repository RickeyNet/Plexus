/** Single-device suggestions. The server only puts eligible reviewers in the inbox. */
import { type QueryClient, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { apiRequest } from './client';

export interface FixProposal {
  id: number;
  revision: number;
  gate: { block?: string; warning?: string; ack?: string };
  host_id: number;
  hostname: string;
  if_name: string | null;
  alert_id: number | null;
  run_id: number | null;
  metric: string;
  finding_code: string | null;
  observed_at: string;
  expires_at: string;
  rule_name: string;
  requester: string;
  saved_job_id: number;
  job_name: string;
  job_version: number;
  inputs: Record<string, unknown>;
  dry_run?: string[] | null;
  verification: { check: string; success: string };
  require_change_window: boolean;
}

export function useFixInbox() {
  return useQuery<FixProposal[]>({
    queryKey: ['fix-proposals', 'pending'],
    queryFn: ({ signal }) => apiRequest('/fix-rules/proposals/pending', { signal }),
    refetchInterval: 15_000,
  });
}

export function invalidateFixes(client: QueryClient) {
  return Promise.all(['fix-rules', 'fix-proposals', 'monitoring-alerts', 'diagnosis-runs']
    .map(key => client.invalidateQueries({ queryKey: [key] })));
}

export function useFixDecision() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, ...body }: {
      id: number; revision: number; decision: 'approve' | 'deny' | 'cancel' | 'inspected'; warning_ack?: string;
    }) => apiRequest<{ job_id: number | null }>(`/fix-rules/proposals/${id}/decision`, { method: 'POST', body }),
    onSettled: () => Promise.all([
      invalidateFixes(qc),
      ...['jobs', 'job-queue', 'job'].map(key => qc.invalidateQueries({ queryKey: [key] })),
    ]),
  });
}

export interface FixResult {
  id: number;
  revision: number;
  alert_id: number | null;
  job_id: number | null;
  decided_by: string | null;
  decided_at: string | null;
  rule_id: number;
  state: string;
  rule_disabled: number;
  ended_at: string | null;
  check_poll_id: number | null;
}

export interface FixStatus extends FixResult {
  interrupted: boolean;
  stop_requested: number;
  check_attempts: number;
}

interface HistoryEntry extends FixResult {
  host_id: number;
  hostname: string;
  saved_job_id: number;
  job_version: number;
  run_id: number | null;
}

export function useFixHistory(offset: number) {
  return useQuery({
    queryKey: ['fix-proposals', 'history', offset],
    queryFn: ({ signal }) => apiRequest<{ items: HistoryEntry[]; has_more: boolean }>(
      `/fix-rules/proposals/history?offset=${offset}`, { signal },
    ),
    refetchInterval: offset === 0 ? 15_000 : false,
  });
}

export function useFixNotices() {
  return useQuery<FixStatus[]>({
    queryKey: ['fix-proposals', 'notices'],
    queryFn: ({ signal }) => apiRequest('/fix-rules/notices', { signal }),
    refetchInterval: 60_000,
  });
}

export function useFixStatus(id: number) {
  return useQuery({
    queryKey: ['fix-proposals', id],
    queryFn: ({ signal }) => apiRequest<FixStatus>(`/fix-rules/proposals/${id}`, { signal }),
    retry: false,
    refetchInterval: 15_000,
  });
}

export function useFixControl() {
  const qc = useQueryClient();
  const control = useQuery({
    queryKey: ['fix-proposals', 'control'],
    queryFn: ({ signal }) => apiRequest<{
      enabled: number;
      recovery_available: boolean;
      interrupted: {
        id: number; revision: number; job_id: number; host_id: number; started_at: string;
        ip_address: string; serial_number: string | null;
      }[];
    }>('/fix-rules/control', { signal }),
    refetchInterval: 15_000,
  });
  const change = useMutation({
    mutationFn: (enabled: boolean) => apiRequest('/fix-rules/control', { method: 'PUT', body: { enabled } }),
    onSettled: () => invalidateFixes(qc),
  });
  return { control, change };
}
