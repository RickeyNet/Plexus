// Saved paths: path traces kept under a name and run on a schedule, their
// runs, and two runs compared (`/api/topology/saved-paths`,
// netcontrol/routes/saved_paths.py).

import { useMutation, useQuery, useQueryClient, type QueryClient } from '@tanstack/react-query';

import { apiRequest } from './client';
import type { PathItemStage, PathTrace, PathTraceQuery, PathVerdict, ReachabilityStatus } from './meraki';

/** `unknown`: not run yet; `changed`: the newest run is not as the expected one. */
export type SavedPathStatus = 'unknown' | 'expected' | 'changed' | 'error';

/** A verdict of a run; `not_traced`: neither end was on the map. */
export type SavedPathVerdict = PathVerdict | 'not_traced' | '';

export interface SavedPathSettings {
  name: string;
  scheduled: boolean;
  /** 300 to 604800. */
  interval_seconds: number;
  alert_on_change: boolean;
}

export interface SavedPath extends SavedPathSettings {
  id: number;
  source: string;
  source_node: string;
  destination: string;
  destination_node: string;
  destination_app: string;
  protocol: string;
  port: number | null;
  source_user: string;
  status: SavedPathStatus;
  verdict: SavedPathVerdict;
  summary: string;
  last_run_at: string | null;
  last_changed_at: string | null;
  last_error: string;
  last_run_id: number | null;
  expected_run_id: number | null;
  created_by: string;
}

export interface SavedPathList {
  saved_paths: SavedPath[];
  /** False for a user limited to selected inventory groups. */
  available: boolean;
}

export interface SavedPathRun {
  id: number;
  started_at: string;
  /** When a run last gave this same result. */
  last_seen_at: string;
  run_count: number;
  /** The past date it was traced as of; null for a run over the data of its day. */
  as_of: string | null;
  verdict: SavedPathVerdict;
  summary: string;
  /** Its verdict or hops differ from the run before. */
  changed: boolean;
}

export interface SavedPathRunDetail extends SavedPathRun {
  result: PathTrace;
}

export interface ComparedHop {
  label: string | null;
  site: string | null;
  in: string | null;
  out: string | null;
  status: ReachabilityStatus;
}

export interface ComparedRow {
  change: 'same' | 'changed' | 'added' | 'removed';
  before: ComparedHop | null;
  after: ComparedHop | null;
  /** The rules, NAT, routes and links only one of the two has. */
  items: { change: 'added' | 'removed'; stage: PathItemStage; where: string; status: ReachabilityStatus; text: string }[];
}

export interface ComparedDirection {
  name: 'request' | 'reply';
  verdict_before: PathVerdict;
  verdict_after: PathVerdict;
  hops_changed: boolean;
  rows: ComparedRow[];
  /** Equal-cost paths, the one shown included. */
  paths_before: number;
  paths_after: number;
}

export interface PathComparison {
  changed: boolean;
  verdict_before: SavedPathVerdict;
  verdict_after: SavedPathVerdict;
  summary_before: string;
  summary_after: string;
  directions: ComparedDirection[];
}

export interface SavedPathComparison {
  before: SavedPathRun;
  after: SavedPathRun;
  comparison: PathComparison;
}

const BASE = '/topology/saved-paths';
const ROOT = ['topology', 'saved-paths'] as const;
const REFETCH_MS = 30_000;

/** What saving `query` sends: the trace over today's data, its node ids as text. */
export function savedPathBody(query: PathTraceQuery, settings: SavedPathSettings) {
  return {
    ...settings,
    source: query.source,
    source_node: String(query.source_node ?? ''),
    destination: query.destination ?? '',
    destination_node: String(query.destination_node ?? ''),
    destination_app: query.destination_app ?? '',
    protocol: query.protocol,
    port: query.port ?? null,
    source_user: query.source_user ?? '',
  };
}

const invalidate = (qc: QueryClient) => qc.invalidateQueries({ queryKey: ROOT });

/** Every saved path, or with `hostId` those whose last result crosses that device. */
export function useSavedPaths(hostId: number | null = null) {
  return useQuery<SavedPathList>({
    queryKey: [...ROOT, 'list', hostId],
    queryFn: ({ signal }) => apiRequest(hostId == null ? BASE : `${BASE}?host_id=${hostId}`, { signal }),
    refetchInterval: REFETCH_MS,
  });
}

export function useSavedPathRuns(id: number) {
  return useQuery<{ runs: SavedPathRun[] }>({
    queryKey: [...ROOT, id, 'runs'],
    queryFn: ({ signal }) => apiRequest(`${BASE}/${id}/runs`, { signal }),
    refetchInterval: REFETCH_MS,
  });
}

export function useSavedPathRun(id: number, runId: number | null) {
  return useQuery<SavedPathRunDetail>({
    queryKey: [...ROOT, id, 'run', runId],
    queryFn: ({ signal }) => apiRequest(`${BASE}/${id}/runs/${runId}`, { signal }),
    enabled: runId != null,
  });
}

export function useSavedPathComparison(id: number, before: number | null, after: number | null) {
  return useQuery<SavedPathComparison>({
    queryKey: [...ROOT, id, 'compare', before, after],
    queryFn: ({ signal }) => apiRequest(`${BASE}/${id}/compare?before=${before}&after=${after}`, { signal }),
    enabled: before != null && after != null && before !== after,
  });
}

export function useCreateSavedPath() {
  const qc = useQueryClient();
  return useMutation<SavedPath, Error, ReturnType<typeof savedPathBody>>({
    mutationFn: (body) => apiRequest(BASE, { method: 'POST', body }),
    onSuccess: () => invalidate(qc),
  });
}

export function useUpdateSavedPath() {
  const qc = useQueryClient();
  return useMutation<SavedPath, Error, { id: number; data: SavedPathSettings }>({
    mutationFn: ({ id, data }) => apiRequest(`${BASE}/${id}`, { method: 'PUT', body: data }),
    onSuccess: () => invalidate(qc),
  });
}

export function useDeleteSavedPath() {
  const qc = useQueryClient();
  return useMutation<unknown, Error, number>({
    mutationFn: (id) => apiRequest(`${BASE}/${id}`, { method: 'DELETE' }),
    // Refetch everything except the deleted path's own queries (its detail is
    // still mounted until the dialog goes back): they would only return 404.
    onSuccess: (_data, id) =>
      qc.invalidateQueries({ queryKey: ROOT, predicate: (q) => q.queryKey[2] !== id }),
  });
}

/** Run a saved path over today's data, or as of a past time (`asOf`, ISO). */
export function useRunSavedPath() {
  const qc = useQueryClient();
  return useMutation<{ run_id: number; saved_path: SavedPath }, Error, { id: number; asOf?: string }>({
    mutationFn: ({ id, asOf }) => apiRequest(`${BASE}/${id}/run`, { method: 'POST', body: { as_of: asOf ?? null } }),
    onSuccess: () => invalidate(qc),
  });
}

export function useAcceptSavedPath() {
  const qc = useQueryClient();
  return useMutation<SavedPath, Error, number>({
    mutationFn: (id) => apiRequest(`${BASE}/${id}/accept`, { method: 'POST' }),
    onSuccess: () => invalidate(qc),
  });
}
