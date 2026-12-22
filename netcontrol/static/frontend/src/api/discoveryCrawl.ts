/** Discovery crawl API - the CDP / LLDP crawl from seed devices, its
 * setting, last summary and the review list of what it found (admin only). */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { apiRequest } from './client';

export interface CrawlSeedHost {
  id: number;
  hostname: string;
  ip_address: string;
}

export interface CrawlConfig {
  enabled: boolean;
  interval_hours: number;
  seed_host_ids: number[];
  seed_hosts: CrawlSeedHost[];
  seed_group_ids: number[];
  max_hops: number;
  address_ranges: string[];
  max_devices: number;
}

export interface CrawlStatus {
  running: boolean;
  ok?: boolean;
  error?: string;
  started_at?: string;
  finished_at?: string;
  seeds?: number;
  seeds_without_snmp?: number;
  walked?: number;
  no_answer?: number;
  found?: number;
  new?: number;
  in_inventory?: number;
  out_of_range?: number;
  no_address?: number;
  device_limit_reached?: boolean;
  no_ranges?: boolean;
}

export interface CrawlSettingsResponse {
  config: CrawlConfig;
  status: CrawlStatus;
}

/** What the settings form sends: seed devices by name or address. */
export interface CrawlSettingsBody {
  enabled: boolean;
  interval_hours: number;
  seed_hosts: string[];
  seed_group_ids: number[];
  max_hops: number;
  address_ranges: string[];
  max_devices: number;
}

export type CrawlFindStatus = 'new' | 'added' | 'dismissed';

export interface CrawlFind {
  id: number;
  ip_address: string;
  hostname: string;
  platform: string;
  protocol: string;
  seen_from_host_id: number | null;
  seen_from_name: string;
  seen_from_ip: string;
  local_interface: string;
  remote_interface: string;
  hops: number;
  /** 1 answered SNMP, 0 did not answer, -1 not walked. */
  snmp_answered: number;
  status: CrawlFindStatus;
  added_host_id: number | null;
  first_seen: string;
  last_seen: string;
}

export interface AddFindsResult {
  group_id: number;
  added: number;
  matched: number;
  not_added: number[];
}

const BASE = '/admin/discovery-crawl';
const KEY = ['admin', 'discovery-crawl'] as const;

export function useDiscoveryCrawl() {
  return useQuery<CrawlSettingsResponse>({
    queryKey: [...KEY, 'settings'],
    queryFn: ({ signal }) => apiRequest(BASE, { signal }),
    // While a crawl runs, look again until its summary is in.
    refetchInterval: (query) => (query.state.data?.status.running ? 3000 : false),
  });
}

export function useUpdateDiscoveryCrawl() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: CrawlSettingsBody) =>
      apiRequest<CrawlSettingsResponse>(BASE, { method: 'PUT', body }),
    onSuccess: (data) => qc.setQueryData([...KEY, 'settings'], data),
  });
}

export function useRunDiscoveryCrawl() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => apiRequest<{ started: boolean }>(`${BASE}/run-now`, { method: 'POST' }),
    onSuccess: () => qc.invalidateQueries({ queryKey: KEY }),
  });
}

export function useCrawlFinds(status: CrawlFindStatus | 'all') {
  return useQuery<{ finds: CrawlFind[] }>({
    queryKey: [...KEY, 'finds', status],
    queryFn: ({ signal }) =>
      apiRequest(`${BASE}/finds?status=${encodeURIComponent(status)}`, { signal }),
  });
}

export function useAddCrawlFinds() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: { ids: number[]; group_id: number; device_type: string }) =>
      apiRequest<AddFindsResult>(`${BASE}/finds/add`, { method: 'POST', body }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: [...KEY, 'finds'] });
      void qc.invalidateQueries({ queryKey: ['inventory'] });
    },
  });
}

export function useSetCrawlFindsStatus() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ ids, action }: { ids: number[]; action: 'dismiss' | 'restore' }) =>
      apiRequest<{ changed: number }>(`${BASE}/finds/${action}`, { method: 'POST', body: { ids } }),
    onSuccess: () => qc.invalidateQueries({ queryKey: [...KEY, 'finds'] }),
  });
}
