/** Single-device suggestions. The server only puts eligible reviewers in the inbox. */
import { useQuery } from '@tanstack/react-query';

import { apiRequest } from './client';

export interface FixProposal {
  id: number;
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
