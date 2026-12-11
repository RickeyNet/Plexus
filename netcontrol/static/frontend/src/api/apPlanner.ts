// Wi-Fi AP planner (Network Tools > AP Planner): access points placed on the
// floor plans of /api/geo (the same sites, floors and images as Floor Plans),
// their planned and Meraki-read radio settings, and the Meraki import job.
import { type QueryClient, queryOptions, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { apiRequest, type ReadOptions } from './client';
import { scanJobPollInterval, scanJobPollIsFinal } from './compliance';
import type { GeoApSource } from './floorPlan';

// ── Types ───────────────────────────────────────────────────────────────────

export type ApBand = '2.4' | '5' | '6';

/** One radio of an AP: planned (editable) or as last read from Meraki. */
export interface ApRadio {
  band: ApBand;
  enabled: boolean;
  channel: number | null;
  /** 20, 40, 80 or 160. */
  width_mhz: number | null;
  power_dbm: number | null;
}

/** Where an AP's position came from; null while it is not placed. */
export type ApPositionSource = 'vendor' | 'gps' | 'manual';

/**
 * The AP's name against the one Meraki last reported: equal (or Meraki has
 * reported none), different, or different with the choice to keep it made. A
 * name given in Plexus stays over every import.
 */
export type ApNameState = 'same' | 'differs' | 'kept';

export interface ApUtilization {
  band: string;
  label: string;
  utilization: number | null;
}

export interface ApPlacement {
  id: number;
  floor_id: number;
  /** Meraki organization the AP was imported from; null for a planned AP. */
  org_ref: number | null;
  serial: string | null;
  name: string;
  /** The name Meraki last reported; '' when it has reported none. */
  vendor_name: string;
  name_state: ApNameState;
  model: string;
  mac: string;
  /** 0..1 of the image width / height; null = not placed (the tray). */
  x_pct: number | null;
  y_pct: number | null;
  position_source: ApPositionSource | null;
  /** Moved by hand: a Meraki import keeps the position. */
  locked: boolean;
  /**
   * New from Meraki: it appeared in a later import, Sync or auto-sync and its
   * place is to be checked. Placing it or "Confirm location" clears it.
   */
  needs_review: boolean;
  lat: number | null;
  lng: number | null;
  /** Planned radio settings, editable. */
  radios: ApRadio[];
  /** Radio settings last read from Meraki. */
  observed: ApRadio[];
  observed_at: string | null;
  rf_profile: string;
  notes: string;
  /** "online", "offline", "alerting", "dormant" or "" (unknown, planned). */
  status: string;
  clients: number | null;
  utilization: ApUtilization[];
  created_at: string;
  updated_at: string;
}

/** POST /api/geo/floors/{id}/aps. */
export interface ApCreateInput {
  name: string;
  serial?: string;
  x_pct?: number | null;
  y_pct?: number | null;
  radios?: ApRadio[];
  notes?: string;
}

/**
 * PUT /api/geo/floors/{id}/aps/{ap}: a key left out keeps its value. x/y
 * numbers make it "manual" and locked and clear `needs_review`;
 * `needs_review: false` confirms its place; `floor_id` moves it to another
 * floor of the site, unplaced and locked (409 when its serial is there).
 * `name_choice` (not with `name`) takes the Meraki name or keeps the AP's own
 * over it, until Meraki renames the AP.
 */
export interface ApUpdateInput {
  name?: string;
  name_choice?: 'meraki' | 'plexus';
  x_pct?: number | null;
  y_pct?: number | null;
  radios?: ApRadio[];
  notes?: string;
  locked?: boolean;
  needs_review?: false;
  floor_id?: number;
}

/** Why an AP needs a location: new in a later import, or imported and never placed. */
export type PendingReason = 'new' | 'unplaced';

export interface PendingAp {
  id: number;
  floor_id: number;
  floor_name: string;
  name: string;
  reason: PendingReason;
}

/** A site's APs that need a location: `count` in all, `aps` the first few (new first). */
export interface PendingApSite {
  site_id: number;
  site_name: string;
  count: number;
  /** The floor to open for them. */
  floor_id: number;
  aps: PendingAp[];
}

/** GET /api/geo/aps/pending. */
export interface PendingAps {
  total: number;
  sites: PendingApSite[];
}

/** PUT /api/geo/ap-sources/{id}: a key left out keeps its value. */
export interface ApSourceUpdate {
  auto_sync?: boolean;
  fallback_floor_id?: number | null;
  read_radios?: boolean;
}

export interface AutoPlaceResult {
  placed: number;
  method: 'corners' | 'anchors' | null;
  skipped_no_location: number;
  message: string;
}

export interface MerakiFloorNetwork {
  id: string;
  name: string;
  ap_count: number;
}

/** One Meraki source (organization) and the networks of its last snapshot. */
export interface MerakiFloorSource {
  org_ref: number;
  org_name: string;
  snapshot_at: string | null;
  /** The bundled demo organization (no API key). */
  demo?: boolean;
  networks: MerakiFloorNetwork[];
}

export interface MerakiImportInput {
  org_ref: number;
  network_id: string;
  /**
   * Null: the site the network's floors are in from an earlier import, else
   * the site named like the network (created when there is none).
   */
  site_id?: number | null;
  /** Floor for APs whose network has no Meraki floor plan for them. */
  fallback_floor_id?: number | null;
  /** Read each AP's channel and power (two organization-wide calls; one or two per AP when Meraki refuses those). */
  read_radios: boolean;
  /** Import the network again after each collection of the source (default true). */
  auto_sync?: boolean;
}

export interface MerakiImportFloor {
  floor_id: number;
  name: string;
  created: boolean;
  /** The floor has an image now (imported, or kept from before when the download failed). */
  image: boolean;
}

export interface MerakiImportResult {
  site_id: number;
  site_name?: string;
  floors: MerakiImportFloor[];
  aps_placed: number;
  aps_unplaced: number;
  /** APs moved by hand whose position the import kept. */
  aps_kept: number;
  /** APs this run added (marked needs_review when `reimport`). */
  aps_added?: number;
  /** The network was linked before this run (a re-import, Sync or auto-sync): the APs it added are marked New. */
  reimport?: boolean;
  /** Names of APs that went to no floor. */
  aps_unassigned: string[];
  radios_read: number;
  warnings: string[];
  /** The link of the site and the network the import made or updated (none after a failed first import). */
  source_id?: number | null;
}

export type MerakiImportStatus = 'running' | 'completed' | 'partial' | 'failed';

export interface MerakiImportJob {
  job_id: string;
  status: MerakiImportStatus;
  /** Plain words: "starting", "reading floor plans", "reading radios", "floors", "access points". */
  progress: { phase: string; done: number; total: number };
  started_at?: string | null;
  finished_at?: string | null;
  result?: MerakiImportResult | null;
  error?: string | null;
}

// ── Requests ────────────────────────────────────────────────────────────────

const floorAps = (floorId: number) => `/geo/floors/${floorId}/aps`;

export const apPlannerApi = {
  list: (floorId: number, opts?: ReadOptions) => apiRequest<ApPlacement[]>(floorAps(floorId), opts),
  create: (floorId: number, body: ApCreateInput) =>
    apiRequest<ApPlacement>(floorAps(floorId), { method: 'POST', body }),
  update: (floorId: number, apId: number, body: ApUpdateInput) =>
    apiRequest<ApPlacement>(`${floorAps(floorId)}/${apId}`, { method: 'PUT', body }),
  remove: (floorId: number, apId: number) =>
    apiRequest<void>(`${floorAps(floorId)}/${apId}`, { method: 'DELETE' }),
  resetPosition: (floorId: number, apId: number) =>
    apiRequest<ApPlacement>(`${floorAps(floorId)}/${apId}/reset-position`, { method: 'POST' }),
  autoPlace: (floorId: number) =>
    apiRequest<AutoPlaceResult>(`${floorAps(floorId)}/auto-place`, { method: 'POST' }),
  merakiNetworks: (opts?: ReadOptions) => apiRequest<MerakiFloorSource[]>('/geo/meraki/networks', opts),
  startImport: (body: MerakiImportInput) =>
    apiRequest<{ job_id: string }>('/geo/meraki/import', { method: 'POST', body }),
  importJob: (jobId: string, opts?: ReadOptions) =>
    apiRequest<MerakiImportJob>(`/geo/meraki/import/${encodeURIComponent(jobId)}`, opts),
  pending: (opts?: ReadOptions) => apiRequest<PendingAps>('/geo/aps/pending', opts),
  updateSource: (sourceId: number, body: ApSourceUpdate) =>
    apiRequest<GeoApSource>(`/geo/ap-sources/${sourceId}`, { method: 'PUT', body }),
  removeSource: (sourceId: number) => apiRequest<void>(`/geo/ap-sources/${sourceId}`, { method: 'DELETE' }),
  syncSource: (sourceId: number) =>
    apiRequest<{ job_id: string }>(`/geo/ap-sources/${sourceId}/sync`, { method: 'POST' }),
};

// ── Query keys ──────────────────────────────────────────────────────────────

// A floor's APs sit under the floor's key, so invalidating ['geo'] (any floor
// or site change) refreshes them too; so is the pending list, which the
// Dashboard shares. The Meraki lists and import jobs live outside ['geo']: a
// floor edit must not refetch a settled job, whose record the server drops a
// while after it ends.
export const apPlannerKeys = {
  aps: (floorId: number | null) => ['geo', 'floor', floorId, 'aps'] as const,
  pending: ['geo', 'aps', 'pending'] as const,
  meraki: ['geo-meraki'] as const,
  merakiNetworks: ['geo-meraki', 'networks'] as const,
  importJob: (jobId: string | null) => ['geo-meraki', 'import', jobId] as const,
};

/**
 * After a change to a floor's APs: the floor (its APs included), every site
 * and the overview, which show AP counts, and the APs that need a location
 * (the planner and the Dashboard).
 */
export function invalidateFloorAps(qc: QueryClient, floorId: number): Promise<unknown> {
  return Promise.all([
    qc.invalidateQueries({ queryKey: ['geo', 'floor', floorId] }),
    qc.invalidateQueries({ queryKey: ['geo', 'site'] }),
    qc.invalidateQueries({ queryKey: ['geo', 'sites'] }),
    qc.invalidateQueries({ queryKey: ['geo', 'overview'] }),
    qc.invalidateQueries({ queryKey: apPlannerKeys.pending }),
  ]);
}

/** After a change to a site's Meraki links: the site (its `ap_sources`) and the pending list. */
function invalidateApSources(qc: QueryClient): Promise<unknown> {
  return Promise.all([
    qc.invalidateQueries({ queryKey: ['geo', 'site'] }),
    qc.invalidateQueries({ queryKey: apPlannerKeys.pending }),
  ]);
}

/**
 * Puts a saved AP into the cached lists at once, before the refetch lands:
 * on its floor, and out of `fromFloorId` when it moved to another floor.
 */
function storeAp(qc: QueryClient, ap: ApPlacement, fromFloorId: number = ap.floor_id) {
  if (fromFloorId !== ap.floor_id) {
    qc.setQueryData<ApPlacement[]>(apPlannerKeys.aps(fromFloorId), (list) => list?.filter((row) => row.id !== ap.id));
  }
  qc.setQueryData<ApPlacement[]>(apPlannerKeys.aps(ap.floor_id), (list) =>
    list && (list.some((row) => row.id === ap.id) ? list.map((row) => (row.id === ap.id ? ap : row)) : [...list, ap]),
  );
}

// ── Queries ─────────────────────────────────────────────────────────────────

/** A floor's APs; disabled for a null id. The options alone serve `queryClient.fetchQuery` (the map export). */
export function floorApsQueryOptions(floorId: number | null) {
  return queryOptions({
    queryKey: apPlannerKeys.aps(floorId),
    queryFn: ({ signal }) => apPlannerApi.list(floorId as number, { signal }),
    enabled: floorId !== null,
  });
}

export function useFloorAps(floorId: number | null) {
  return useQuery(floorApsQueryOptions(floorId));
}

/**
 * The APs that need a location, per site (`floor-plan`). The Dashboard reads
 * the same query with its own refresh (useDashboardPendingAps).
 */
export function pendingApsQueryOptions() {
  return queryOptions({
    queryKey: apPlannerKeys.pending,
    queryFn: ({ signal }) => apPlannerApi.pending({ signal }),
  });
}

export function usePendingAps(enabled = true) {
  return useQuery({ ...pendingApsQueryOptions(), enabled });
}

/** The Meraki sources and their networks (needs `topology`: pass `enabled` from canUseFeature). */
export function useMerakiFloorNetworks(enabled: boolean) {
  return useQuery({
    queryKey: apPlannerKeys.merakiNetworks,
    queryFn: ({ signal }) => apPlannerApi.merakiNetworks({ signal }),
    enabled,
  });
}

/**
 * Polls a Meraki import job until it settles (every 1.5 s while it runs;
 * a transient failure is retried slower, a 404 ends it). When it settles the
 * import has written sites, floors and APs, so every geo query is refreshed.
 */
export function importJobQueryOptions(qc: QueryClient, jobId: string | null) {
  return queryOptions({
    queryKey: apPlannerKeys.importJob(jobId),
    queryFn: async ({ signal }) => {
      const job = await apPlannerApi.importJob(jobId as string, { signal });
      if (job.status !== 'running') void qc.invalidateQueries({ queryKey: ['geo'] });
      return job;
    },
    enabled: jobId !== null,
    refetchInterval: (query) => scanJobPollInterval(query.state),
    // A job record is kept a short while after it ends; keep polling in a hidden tab.
    refetchIntervalInBackground: true,
    retry: (failureCount, error) => !scanJobPollIsFinal(error) && failureCount < 2,
  });
}

export function useMerakiImportJob(jobId: string | null) {
  return useQuery(importJobQueryOptions(useQueryClient(), jobId));
}

// ── Mutations ───────────────────────────────────────────────────────────────

type FloorAp = { floorId: number; apId: number };

/**
 * The AP mutations' options, bound to `qc`: a change to a floor's APs
 * refreshes that floor (its APs included), the sites and the overview (AP
 * counts); a saved AP is put into the cached list at once.
 */
export function apPlannerMutations(qc: QueryClient) {
  return {
    create: {
      mutationFn: ({ floorId, body }: { floorId: number; body: ApCreateInput }) => apPlannerApi.create(floorId, body),
      onSuccess: (_ap: ApPlacement, vars: { floorId: number }) => invalidateFloorAps(qc, vars.floorId),
    },
    update: {
      mutationFn: ({ floorId, apId, body }: FloorAp & { body: ApUpdateInput }) => apPlannerApi.update(floorId, apId, body),
      onSuccess: (ap: ApPlacement, vars: FloorAp) => {
        storeAp(qc, ap, vars.floorId);
        return Promise.all([
          invalidateFloorAps(qc, vars.floorId),
          ap.floor_id !== vars.floorId && invalidateFloorAps(qc, ap.floor_id),
        ]);
      },
    },
    remove: {
      mutationFn: ({ floorId, apId }: FloorAp) => apPlannerApi.remove(floorId, apId),
      onSuccess: (_data: void, vars: FloorAp) => invalidateFloorAps(qc, vars.floorId),
    },
    resetPosition: {
      mutationFn: ({ floorId, apId }: FloorAp) => apPlannerApi.resetPosition(floorId, apId),
      onSuccess: (ap: ApPlacement, vars: FloorAp) => {
        storeAp(qc, ap);
        return invalidateFloorAps(qc, vars.floorId);
      },
    },
    autoPlace: {
      mutationFn: (floorId: number) => apPlannerApi.autoPlace(floorId),
      onSuccess: (_result: AutoPlaceResult, floorId: number) => invalidateFloorAps(qc, floorId),
    },
    updateSource: {
      mutationFn: ({ sourceId, body }: { sourceId: number; body: ApSourceUpdate }) =>
        apPlannerApi.updateSource(sourceId, body),
      onSuccess: () => invalidateApSources(qc),
    },
    removeSource: {
      mutationFn: (sourceId: number) => apPlannerApi.removeSource(sourceId),
      onSuccess: () => invalidateApSources(qc),
    },
  };
}

export function useCreateAp() {
  return useMutation(apPlannerMutations(useQueryClient()).create);
}

export function useUpdateAp() {
  return useMutation(apPlannerMutations(useQueryClient()).update);
}

export function useDeleteAp() {
  return useMutation(apPlannerMutations(useQueryClient()).remove);
}

export function useResetApPosition() {
  return useMutation(apPlannerMutations(useQueryClient()).resetPosition);
}

export function useAutoPlaceAps() {
  return useMutation(apPlannerMutations(useQueryClient()).autoPlace);
}

/** Starts a Meraki import; follow it with useMerakiImportJob (it refreshes every geo query when it settles). */
export function useStartMerakiImport() {
  return useMutation({
    mutationFn: (body: MerakiImportInput) => apPlannerApi.startImport(body),
  });
}

/** Changes a Meraki link of a site (auto-sync, fallback floor, radios). */
export function useUpdateApSource() {
  return useMutation(apPlannerMutations(useQueryClient()).updateSource);
}

/** Unlinks a Meraki network from its site; the floors and APs stay. */
export function useDeleteApSource() {
  return useMutation(apPlannerMutations(useQueryClient()).removeSource);
}

/** Imports a link's network again now; follow it with useMerakiImportJob. */
export function useSyncApSource() {
  return useMutation({
    mutationFn: (sourceId: number) => apPlannerApi.syncSource(sourceId),
  });
}
