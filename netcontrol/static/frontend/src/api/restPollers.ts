/**
 * REST poller API hooks (netcontrol/routes/rest_pollers.py): user-defined
 * polls of a JSON endpoint whose values are custom metrics. Backend
 * endpoints under /api/rest-pollers. Read with monitoring (the secret
 * masked); writes and the test fetch are admin-only.
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { apiRequest } from './client';

export interface RestPollerStatus {
  at: number;
  ok: boolean;
  error: string;
}

export interface RestPoller {
  id: number;
  name: string;
  description: string;
  enabled: boolean;
  url: string;
  auth_header: string;
  /** The mask when a secret is stored, else empty; never the secret. */
  secret: string;
  has_secret: boolean;
  verify_tls: boolean;
  timeout_seconds: number;
  entries_json: string;
  host_ids: number[];
  group_ids: number[];
  last_status: RestPollerStatus | null;
}

export interface RestPollerPayload {
  name: string;
  description: string;
  enabled: boolean;
  url: string;
  auth_header: string;
  /** Omitted or the mask keeps the stored secret; '' clears it. */
  secret?: string;
  verify_tls: boolean;
  timeout_seconds: number;
  entries_json: string;
  host_ids: number[];
  group_ids: number[];
}

export interface RestPollerTestResult {
  url: string;
  ok: boolean;
  status?: number;
  error: string;
  /** [metric, row, number, text] */
  values: [string, string, number | null, string | null][];
  missing?: string[];
}

const KEY = ['rest-pollers'];

export function useRestPollers(enabled = true) {
  return useQuery<{ pollers: RestPoller[] }>({
    queryKey: KEY,
    queryFn: ({ signal }) => apiRequest('/rest-pollers', { signal }),
    enabled,
  });
}

export function useCreateRestPoller() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (data: RestPollerPayload) => apiRequest<RestPoller>('/rest-pollers', { method: 'POST', body: data }),
    onSuccess: () => qc.invalidateQueries({ queryKey: KEY }),
  });
}

export function useUpdateRestPoller() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, data }: { id: number; data: Partial<RestPollerPayload> }) =>
      apiRequest<RestPoller>(`/rest-pollers/${id}`, { method: 'PUT', body: data }),
    onSuccess: () => qc.invalidateQueries({ queryKey: KEY }),
  });
}

export function useDeleteRestPoller() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: number) => apiRequest(`/rest-pollers/${id}`, { method: 'DELETE' }),
    onSuccess: () => qc.invalidateQueries({ queryKey: KEY }),
  });
}

export function useTestRestPoller() {
  return useMutation({
    mutationFn: ({ id, hostId }: { id: number; hostId: number }) =>
      apiRequest<RestPollerTestResult>(`/rest-pollers/${id}/test`, { method: 'POST', body: { host_id: hostId } }),
  });
}
