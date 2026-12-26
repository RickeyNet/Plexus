import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { apiRequest } from './client';

// The user's alert grouping rules (`netcontrol/routes/correlation_rules.py`;
// docs/monitoring.md#correlation-rules).

export type GroupingRelation = 'same_device' | 'linked_devices' | 'same_site';

export interface GroupingRuleBody {
  /** What the incident is called. */
  title: string;
  /** Each names an alert: its metric, its type or its alert rule. */
  alert_a: string;
  alert_b: string;
  relation: GroupingRelation;
  window_minutes: number;
}

export interface GroupingRule extends GroupingRuleBody {
  id: number;
  enabled: boolean;
  created_by: string;
}

/** An alert a test would have grouped. */
export interface GroupingTestAlert {
  id: number;
  host_id: number;
  hostname: string;
  metric: string;
  alert_type: string;
  rule_name: string;
  message: string;
  created_at: string;
}

/** `POST .../test`: what a rule would have grouped. `groups` and each group's `alerts` are capped, the counts are of all. */
export interface GroupingTestResult {
  days: number;
  alerts_a: number;
  alerts_b: number;
  alert_count: number;
  group_count: number;
  /** Only the newest alerts were read. */
  truncated: boolean;
  groups: {
    title: string;
    opened_at: string;
    severity: string;
    hosts: number;
    alert_count: number;
    alerts: GroupingTestAlert[];
  }[];
}

const PATH = '/monitoring/correlation-rules';
const KEY = ['grouping-rules'];

export function useGroupingRules() {
  return useQuery<GroupingRule[]>({
    queryKey: KEY,
    queryFn: async ({ signal }) => (await apiRequest<{ rules: GroupingRule[] }>(PATH, { signal })).rules,
  });
}

function useRuleMutation<Vars>(mutationFn: (vars: Vars) => Promise<unknown>) {
  const qc = useQueryClient();
  // Settled, not success: a rule someone else deleted leaves the list too.
  return useMutation<unknown, Error, Vars>({
    mutationFn,
    onSettled: () => void qc.invalidateQueries({ queryKey: KEY }),
  });
}

export function useCreateGroupingRule() {
  return useRuleMutation((body: GroupingRuleBody) => apiRequest(PATH, { method: 'POST', body }));
}

export function useUpdateGroupingRule() {
  return useRuleMutation(({ id, data }: { id: number; data: GroupingRuleBody }) =>
    apiRequest(`${PATH}/${id}`, { method: 'PUT', body: data }),
  );
}

export function useEnableGroupingRule() {
  return useRuleMutation(({ id, enabled }: { id: number; enabled: boolean }) =>
    apiRequest(`${PATH}/${id}/enabled`, { method: 'POST', body: { enabled } }),
  );
}

export function useDeleteGroupingRule() {
  return useRuleMutation((id: number) => apiRequest(`${PATH}/${id}`, { method: 'DELETE' }));
}

/** Saves nothing, so there is nothing to refetch. */
export function useTestGroupingRule() {
  return useMutation<GroupingTestResult, Error, GroupingRuleBody>({
    mutationFn: (body) => apiRequest<GroupingTestResult>(`${PATH}/test`, { method: 'POST', body }),
  });
}
