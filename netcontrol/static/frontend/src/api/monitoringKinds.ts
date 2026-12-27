/**
 * Standing choices not to monitor a kind of inventory device, present and
 * future (`/api/monitoring-kind-rules`).
 */
import { type QueryClient, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { apiRequest } from './client';

const KINDS = '/monitoring-kind-rules';

/** What names a kind; '' is not a condition. */
export interface MonitoringKind {
  device_type: string;
  device_category: string;
  model: string;
}

export interface MonitoringKindRule extends MonitoringKind {
  id: number;
  enabled: number;
  created_by: string;
  created_at: string;
  match_count: number;
}

export interface MonitoringKindRules {
  rules: MonitoringKindRule[];
  /** The combinations the inventory holds, to choose from. */
  kinds: (MonitoringKind & { hosts: number })[];
}

export function useMonitoringKindRules() {
  return useQuery<MonitoringKindRules>({
    queryKey: ['monitoring-kind-rules'],
    queryFn: ({ signal }) => apiRequest(KINDS, { signal }),
  });
}

/** How many devices the kind matches now; null sends nothing. Never served stale. */
export function useMonitoringKindPreview(kind: MonitoringKind | null) {
  return useQuery<{ match_count: number }>({
    queryKey: ['monitoring-kind-preview', kind],
    queryFn: ({ signal }) => apiRequest(`${KINDS}/preview`, { method: 'POST', body: kind, signal }),
    enabled: kind != null,
    staleTime: 0,
    gcTime: 0,
  });
}

/** What all these devices have in common. */
export function fetchSharedMonitoringKind(hostIds: number[]): Promise<MonitoringKind> {
  return apiRequest(`${KINDS}/shared`, { method: 'POST', body: { host_ids: hostIds } });
}

/** A choice changes what is polled, counted and alerted; a failed write refreshes the list too. */
function invalidate(qc: Pick<QueryClient, 'invalidateQueries'>) {
  for (const root of ['monitoring-kind-rules', 'monitoring-polls', 'monitoring-summary', 'monitoring-alerts', 'inventory']) {
    void qc.invalidateQueries({ queryKey: [root] });
  }
}

export function useCreateMonitoringKindRule() {
  const qc = useQueryClient();
  return useMutation<{ ok: boolean; id: number; alerts_closed: number }, Error, MonitoringKind>({
    mutationFn: (kind) => apiRequest(KINDS, { method: 'POST', body: kind }),
    onSettled: () => invalidate(qc),
  });
}

export function useSetMonitoringKindRuleEnabled() {
  const qc = useQueryClient();
  return useMutation<{ ok: boolean }, Error, { id: number; enabled: boolean }>({
    mutationFn: ({ id, enabled }) => apiRequest(`${KINDS}/${id}/enabled`, { method: 'PUT', body: { enabled } }),
    onSettled: () => invalidate(qc),
  });
}

export function useDeleteMonitoringKindRule() {
  const qc = useQueryClient();
  return useMutation<{ ok: boolean }, Error, number>({
    mutationFn: (id) => apiRequest(`${KINDS}/${id}`, { method: 'DELETE' }),
    onSettled: () => invalidate(qc),
  });
}
