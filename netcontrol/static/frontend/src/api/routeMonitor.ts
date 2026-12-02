/**
 * Route table monitoring of a host: its current table, the per-prefix
 * change history, the diff between two times and the watched prefixes
 * (docs/monitoring.md#route-table-monitoring).
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { apiRequest } from './client';

/** One (VRF, prefix) of a table, or one side of a change. */
export interface RouteEntry {
  protocol: string;
  next_hops: string[];
  distance: number | null;
  metric: number | null;
}

export interface RouteRow extends RouteEntry {
  vrf: string;
  prefix: string;
  /** A watch of the host or its group names this prefix. */
  watched: boolean;
}

/** GET /api/monitoring/hosts/{host_id}/routes. */
export interface HostRoutes {
  host_id: number;
  /** Whether the host's platform's route tables are parsed (PAN-OS: not yet). */
  applies: boolean;
  /** Settings > Monitoring > Route table monitoring. */
  enabled: boolean;
  captured_at: string | null;
  route_count: number | null;
  /** False when there is no capture, or it could not be read. */
  parsed: boolean;
  /** False for a capture cut at the size limit: routes past it are not shown. */
  complete: boolean;
  /** Rows matching the filter; `routes` holds at most the limit of them. */
  total: number;
  truncated: boolean;
  routes: RouteRow[];
}

export type RouteChangeKind = 'added' | 'withdrawn' | 'changed';

export interface RouteChange {
  id: number;
  changed_at: string;
  vrf: string;
  prefix: string;
  change: RouteChangeKind;
  before: RouteEntry | null;
  after: RouteEntry | null;
}

export interface RouteHistory {
  host_id: number;
  changes: RouteChange[];
  limit: number;
}

export interface RouteDiffItem {
  vrf: string;
  prefix: string;
  change: RouteChangeKind;
  before: RouteEntry | null;
  after: RouteEntry | null;
}

export interface RouteDiff {
  host_id: number;
  since: string;
  until: string;
  changes_read: number;
  diff: RouteDiffItem[];
}

export interface RouteWatch {
  id?: number;
  scope?: 'host' | 'group';
  prefix: string;
  vrf: string;
  expected_next_hop: string;
  note: string;
  created_by?: string;
  created_at?: string | null;
}

/** GET /api/monitoring/hosts/{host_id}/route-watches. */
export interface HostRouteWatches {
  host_id: number;
  group_id: number | null;
  watches: RouteWatch[];
  group_watches: RouteWatch[];
  /** A default route that is withdrawn alerts even when not watched. */
  default_route_alert: boolean;
}

export const hostRoutesKey = (hostId: number | null, q: string) => ['host-routes', hostId, q] as const;
export const routeHistoryKey = (hostId: number | null, prefix: string) => ['route-history', hostId, prefix] as const;
export const routeDiffKey = (hostId: number | null, since: string, until: string) =>
  ['route-diff', hostId, since, until] as const;
export const routeWatchesKey = (hostId: number | null) => ['route-watches', hostId] as const;

function query(params: Record<string, string>): string {
  const search = new URLSearchParams(Object.entries(params).filter(([, v]) => v !== ''));
  const text = search.toString();
  return text ? `?${text}` : '';
}

export function useHostRoutes(hostId: number | null, q = '') {
  return useQuery<HostRoutes>({
    queryKey: hostRoutesKey(hostId, q),
    queryFn: ({ signal }) => apiRequest(`/monitoring/hosts/${hostId}/routes${query({ q })}`, { signal }),
    enabled: hostId != null,
  });
}

export function useRouteHistory(hostId: number | null, prefix = '') {
  return useQuery<RouteHistory>({
    queryKey: routeHistoryKey(hostId, prefix),
    queryFn: ({ signal }) =>
      apiRequest(`/monitoring/hosts/${hostId}/routes/history${query({ prefix, limit: '500' })}`, { signal }),
    enabled: hostId != null,
  });
}

/** The net change of each prefix between two ISO times (`until` empty: now). */
export function useRouteDiff(hostId: number | null, since: string, until: string) {
  return useQuery<RouteDiff>({
    queryKey: routeDiffKey(hostId, since, until),
    queryFn: ({ signal }) =>
      apiRequest(`/monitoring/hosts/${hostId}/routes/diff${query({ since, until })}`, { signal }),
    enabled: hostId != null && since !== '',
  });
}

export function useRouteWatches(hostId: number | null) {
  return useQuery<HostRouteWatches>({
    queryKey: routeWatchesKey(hostId),
    queryFn: ({ signal }) => apiRequest(`/monitoring/hosts/${hostId}/route-watches`, { signal }),
    enabled: hostId != null,
  });
}

type WatchInput = Pick<RouteWatch, 'prefix' | 'vrf' | 'expected_next_hop' | 'note'>;

/** Replaces the watches of the host, or (with `groupId`) of its group. */
export function useSaveRouteWatches() {
  const qc = useQueryClient();
  return useMutation<unknown, Error, { hostId: number; groupId?: number | null; watches: WatchInput[] }>({
    mutationFn: ({ hostId, groupId, watches }) =>
      apiRequest(
        groupId != null ? `/monitoring/groups/${groupId}/route-watches` : `/monitoring/hosts/${hostId}/route-watches`,
        { method: 'PUT', body: { watches } },
      ),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['route-watches'] });
      void qc.invalidateQueries({ queryKey: ['host-routes'] });
      void qc.invalidateQueries({ queryKey: ['monitoring-alerts'] });
    },
  });
}
