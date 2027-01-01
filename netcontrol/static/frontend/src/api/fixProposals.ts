/** Single-device suggestions. The server only puts eligible reviewers in the inbox. */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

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

export function useFixDecision() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, ...body }: {
      id: number; revision: number; decision: 'approve' | 'deny' | 'cancel' | 'inspected'; warning_ack?: string;
    }) => apiRequest<{ job_id: number | null }>(`/fix-rules/proposals/${id}/decision`, { method: 'POST', body }),
    onSettled: () => {
      for (const key of ['fix-proposals', 'jobs', 'job-queue', 'job']) void qc.invalidateQueries({ queryKey: [key] });
    },
  });
}

export interface FixStatus {
  id: number;
  revision: number;
  alert_id: number | null;
  job_id: number;
  rule_id: number;
  state: string;
  interrupted: boolean;
  stop_requested: number;
  rule_disabled: number;
  ended_at: string | null;
  check_poll_id: number | null;
  check_attempts: number;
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
    onSettled: () => qc.invalidateQueries({ queryKey: ['fix-proposals'] }),
  });
  return { control, change };
}
