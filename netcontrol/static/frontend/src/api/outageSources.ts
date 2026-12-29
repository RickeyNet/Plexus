/**
 * Outside outage sources: admin-only settings under /api/admin/outage-sources.
 * The server lists the sources and says what each covers, costs and is sent.
 * The API token is written and never returned.
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { apiRequest } from './client';

export interface OutageSource {
  source: string;
  name: string;
  covers: string;
  paid: boolean;
  cost: string;
  /** Everything a request to the source holds, one line each. */
  sends: string[];
  token_help: string;
  /** The country a test asks about when none is saved or entered. */
  check_country: string;
  /** False for a source that is asked nothing about a country. */
  asks_country: boolean;
  /** What a test sends, when the source is asked nothing about a country. */
  test_sends: string;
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
    // Refused: someone else may have changed the source since it was read.
    onError: () => client.invalidateQueries({ queryKey: KEY }),
  });
}

/** Ask the source once with the entered key, or else the saved one. Saves nothing. */
export function useTestOutageSource(source: string) {
  return useMutation({
    mutationFn: (body: Pick<OutageSourceUpdate, 'api_token' | 'country'>) =>
      apiRequest<{ ok: boolean; message: string }>(`/admin/outage-sources/${source}/test`, { method: 'POST', body }),
  });
}
