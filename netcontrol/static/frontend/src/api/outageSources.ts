/**
 * Outside outage sources (Cloudflare Radar): admin-only settings under
 * /api/admin/outage-sources. The API token is written and never returned.
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { apiRequest } from './client';

export interface OutageSource {
  source: string;
  name: string;
  enabled: boolean;
  has_api_token: boolean;
  /** Two-letter code for sites whose vendor gives no country; '' for none. */
  country: string;
}

export interface OutageSourceUpdate {
  enabled?: boolean;
  api_token?: string;
  country?: string;
}

const KEY = ['outage-sources'];

export function useOutageSources() {
  return useQuery({
    queryKey: KEY,
    queryFn: ({ signal }) => apiRequest<{ sources: OutageSource[] }>('/admin/outage-sources', { signal }),
  });
}

export function useUpdateOutageSource(source: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: OutageSourceUpdate) =>
      apiRequest<{ sources: OutageSource[] }>(`/admin/outage-sources/${source}`, { method: 'PUT', body }),
    onSuccess: (data) => client.setQueryData(KEY, data),
  });
}
