/**
 * The vendor security feeds Plexus downloads for the Linux package CVE
 * check (docs/os-cve-feeds.md): status, the download switch, sync now.
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { apiRequest } from './client';

export interface OsCveFeed {
  feed: string;
  label: string;
  url: string;
  /** A host of this release reported packages in the last 14 days. */
  wanted: boolean;
  wanted_at: string | null;
  /** When the stored data was downloaded. */
  fetched_at: string | null;
  attempted_at: string | null;
  state: 'pending' | 'ok' | 'error';
  /** A short message of Plexus's own about the last failed sync. */
  error: string;
  /** The stored data is older than `max_age_hours`: hosts get an error. */
  stale: boolean;
  definitions: number;
  tests: number;
  rejected: number;
}

export interface OsCveFeedStatus {
  enabled: boolean;
  running: boolean;
  refresh_hours: number;
  max_age_hours: number;
  /** What the feed parser's sandbox enforces on this host (Landlock level). */
  sandbox: OsCveSandbox;
  feeds: OsCveFeed[];
}

export interface OsCveSandbox {
  level: 'network' | 'files' | 'limits' | 'none';
  /** The Landlock ABI version of the kernel, 0 without Landlock. */
  abi: number;
  label: string;
}

export const OS_CVE_FEEDS_KEY = ['admin', 'os-cve-feeds'] as const;
const PATH = '/admin/os-cve-feeds';

export function useOsCveFeeds() {
  return useQuery<OsCveFeedStatus>({
    queryKey: OS_CVE_FEEDS_KEY,
    queryFn: ({ signal }) => apiRequest(PATH, { signal }),
    refetchInterval: (query) => (query.state.data?.running ? 5_000 : 60_000),
  });
}

export function useSetOsCveFeedsEnabled() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (enabled: boolean) =>
      apiRequest<OsCveFeedStatus>(`${PATH}/settings`, { method: 'PUT', body: { enabled } }),
    onSuccess: (data) => qc.setQueryData(OS_CVE_FEEDS_KEY, data),
  });
}

export function useSyncOsCveFeeds() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => apiRequest<{ started: boolean }>(`${PATH}/sync`, { method: 'POST' }),
    onSuccess: () => qc.invalidateQueries({ queryKey: OS_CVE_FEEDS_KEY }),
  });
}
