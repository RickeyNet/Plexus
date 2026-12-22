// Escalation policies and on-call rotations (netcontrol/routes/escalation_policies.py,
// docs/alert-notification-channels.md "Escalation policies"). Reads follow
// monitoring access; changes are admin only.
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { apiRequest } from './client';

/** One step of a policy: notify these channels and the on-call member, this long after the raise. */
export interface EscalationStep {
  after_minutes: number;
  channel_ids: string[];
  rotation_id: number | null;
}

export interface EscalationPolicy {
  id: number;
  name: string;
  description: string;
  steps: EscalationStep[];
  /** How many times the whole chain goes round again (0: none). */
  repeat_count: number;
  /** Minutes after the last step before a repeat starts. */
  repeat_after_minutes: number;
  /** Followed by every alert whose rule names no policy. */
  is_default: boolean;
  enabled: boolean;
  /** Alert rules that name it. */
  rule_count?: number;
  created_at?: string;
  updated_at?: string;
}

export interface OncallMember {
  name: string;
  /** The notification channel that reaches this person. */
  channel_id: string;
}

export interface OncallRotation {
  id: number;
  name: string;
  description: string;
  /** In turn order. */
  members: OncallMember[];
  shift_hours: number;
  /** The first handover (UTC). */
  starts_at: string;
  /** Who is on call now. */
  oncall: OncallMember | null;
  next_handover_at: string | null;
}

export interface EscalationPoliciesResponse {
  policies: EscalationPolicy[];
  rotations: OncallRotation[];
}

const KEY = ['escalation-policies'];

export function useEscalationPolicies(enabled = true) {
  return useQuery<EscalationPoliciesResponse>({
    queryKey: KEY,
    queryFn: ({ signal }) => apiRequest('/escalation-policies', { signal }),
    enabled,
  });
}

export type EscalationPolicyInput = Omit<EscalationPolicy, 'id' | 'rule_count' | 'created_at' | 'updated_at'>;
export type OncallRotationInput = Pick<OncallRotation, 'name' | 'description' | 'members' | 'shift_hours' | 'starts_at'>;

function useInvalidating<TVars, TResult = unknown>(fn: (vars: TVars) => Promise<TResult>) {
  const qc = useQueryClient();
  return useMutation<TResult, Error, TVars>({
    mutationFn: fn,
    onSuccess: () => qc.invalidateQueries({ queryKey: KEY }),
  });
}

export function useSaveEscalationPolicy() {
  return useInvalidating(({ id, data }: { id?: number; data: Partial<EscalationPolicyInput> }) =>
    apiRequest<EscalationPolicy>(id ? `/escalation-policies/${id}` : '/escalation-policies', {
      method: id ? 'PUT' : 'POST',
      body: data,
    }),
  );
}

export function useDeleteEscalationPolicy() {
  return useInvalidating((id: number) => apiRequest(`/escalation-policies/${id}`, { method: 'DELETE' }));
}

export function useSaveOncallRotation() {
  return useInvalidating(({ id, data }: { id?: number; data: Partial<OncallRotationInput> }) =>
    apiRequest<OncallRotation>(id ? `/oncall-rotations/${id}` : '/oncall-rotations', {
      method: id ? 'PUT' : 'POST',
      body: data,
    }),
  );
}

export function useDeleteOncallRotation() {
  return useInvalidating((id: number) => apiRequest(`/oncall-rotations/${id}`, { method: 'DELETE' }));
}
