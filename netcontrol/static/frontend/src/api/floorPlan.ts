import { type QueryClient, queryOptions, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { apiRequest, queryString } from './client';
import type { HostHealthSummary } from './monitoring';

// ── Types ───────────────────────────────────────────────────────────────────

/** One drawing of a floor, with its own image and device pins. */
export interface GeoFloorPlan {
  id: number;
  floor_id: number;
  name: string;
  /** The stored file; its name carries a content hash, so it changes with the image. */
  image_filename: string;
  sort_order: number;
  /** The plan the AP Planner and its map exports draw the floor on. */
  is_main: boolean;
  created_at: string;
  updated_at: string;
}

export interface GeoFloor {
  id: number;
  site_id: number;
  name: string;
  floor_number?: number | null;
  /** The main plan's image file; null while the floor has no plan. */
  image_filename?: string | null;
  /** The floor's plans, main plan first (one floor's GET and PUT only). */
  plans?: GeoFloorPlan[];
  /** How many plans the floor holds (the rows of a site's `floors`). */
  plan_count?: number;
  /** Pixel size of the stored image as last measured by a browser (defaults until then). */
  image_width?: number | null;
  image_height?: number | null;
  placed_device_count?: number;
  /** Real size of the drawing in meters (the AP planner's scale); null until set. */
  width_m?: number | null;
  height_m?: number | null;
  /** The floor has corner coordinates (Meraki), so APs with a location can be placed automatically. */
  georeferenced?: boolean;
  /** Where the floor came from: "meraki" for an imported floor plan. */
  vendor?: 'meraki' | null;
  /** The source and network an imported floor came from, so Sync can read it again. */
  vendor_source?: { org_ref: number; network_id: string } | null;
  /** Wi-Fi access points placed on, or assigned to, this floor. */
  ap_count?: number;
}

export interface GeoSiteSummary {
  id: number;
  name: string;
  address?: string | null;
  lat?: number | null;
  lng?: number | null;
  online_count: number;
  offline_count: number;
  unknown_count: number;
  placed_device_count: number;
  floor_count: number;
  /** Hosts whose site is this one, when the server reports it. */
  host_count?: number | null;
  /** The worst health state of the site's hosts; null: no host (`/geo/overview` only). */
  health_state?: string | null;
  /** The site's hosts by health state (`/geo/overview` only). */
  health_counts?: Record<string, number>;
}

/** A row of GET `/api/geo/sites`. */
export interface GeoSiteRow {
  id: number;
  name: string;
  address?: string | null;
  region_id?: number | null;
  tenant_id?: number | null;
  /** Hosts whose site is this one, when the server reports it. */
  host_count?: number | null;
}

/**
 * A link between a site and the Meraki network its floors were imported
 * from (the AP planner). Every import records one; after each collection of
 * the source, a link with `auto_sync` imports the network again.
 */
export interface GeoApSource {
  id: number;
  org_ref: number;
  org_name: string;
  network_id: string;
  network_name: string;
  /** Floor for APs on no Meraki floor plan; null: the site's first floor. */
  fallback_floor_id: number | null;
  read_radios: boolean;
  auto_sync: boolean;
  last_synced_at: string | null;
  last_status: '' | 'completed' | 'partial' | 'failed';
  last_message: string;
}

export interface GeoSite extends GeoSiteSummary {
  floors?: GeoFloor[];
  /** The site's Meraki network links; [] without the topology feature. */
  ap_sources?: GeoApSource[];
}

export interface FloorPlacement {
  host_id: number;
  /** The plan the pin is on; a host has at most one pin per plan. */
  plan_id?: number;
  hostname: string;
  ip_address?: string | null;
  status?: string | null;
  x_pct: number;
  y_pct: number;
}

/** The body of POST / PUT /api/geo/sites; on an update a key left out keeps its value. */
export interface SiteInput {
  name?: string;
  description?: string;
  address?: string;
  lat?: number | null;
  lng?: number | null;
  /** Location hierarchy and tenancy (null clears a region or tenant). */
  region_id?: number | null;
  status?: string;
  facility?: string;
  time_zone?: string;
  tenant_id?: number | null;
}

export interface FloorInput {
  name: string;
  floor_number?: number | null;
}

/** The body of PUT /api/geo/floors/{id}; a key left out keeps its value. */
export interface FloorUpdateInput {
  name?: string;
  floor_number?: number | null;
  /** Real size of the drawing in meters (AP planner scale). */
  width_m?: number | null;
  height_m?: number | null;
  /** Natural pixel size of the image, as the browser measured it. */
  image_width?: number;
  image_height?: number;
}

/** The body of PUT /api/geo/floors/{id}/plans/{plan_id}: rename, or make it the main plan. */
export interface FloorPlanUpdateInput {
  name?: string;
  main?: true;
}

// ── URL helpers ────────────────────────────────────────────────────────────

/** The floor's main plan image (the AP Planner draws it). */
export function floorImageUrl(floorId: number, cacheBust?: number | string): string {
  const suffix = cacheBust !== undefined ? `?t=${cacheBust}` : '';
  return `/api/geo/floors/${floorId}/image${suffix}`;
}

/**
 * One plan's image. Pass the plan's `image_filename` as `cacheBust`: it
 * changes when the image is replaced, so the new image shows at once.
 */
export function floorPlanImageUrl(floorId: number, planId: number, cacheBust?: number | string): string {
  return `/api/geo/floors/${floorId}/plans/${planId}/image${queryString({ t: cacheBust })}`;
}

// ── Queries ────────────────────────────────────────────────────────────────

export function useGeoOverview() {
  return useQuery({
    queryKey: ['geo', 'overview'],
    queryFn: ({ signal }) => apiRequest<GeoSiteSummary[]>('/geo/overview', { signal }),
  });
}

/** One device of a site that is not healthy. */
export interface GeoFlaggedHost {
  host_id: number;
  hostname: string | null;
  ip_address: string | null;
  state: HostHealthSummary['state'];
  /** Omitted unless the caller can read Monitoring. */
  monitoring?: Pick<HostHealthSummary, 'top_reason' | 'reason_count'>;
}

export interface GeoSiteFlagged {
  site_id: number;
  name: string;
  /** The site's readable hosts by health state, as on the overview. */
  health_counts: Record<string, number>;
  /** Down, unreachable, critical and warning hosts, worst first. */
  hosts: GeoFlaggedHost[];
}

export function useGeoSiteFlagged(siteId: number) {
  return useQuery({
    queryKey: ['geo', 'flagged', siteId],
    queryFn: ({ signal }) => apiRequest<GeoSiteFlagged>(`/geo/sites/${siteId}/flagged-hosts`, { signal }),
    // Recheck site access and Monitoring permission when the dialog reopens.
    gcTime: 0,
  });
}

/**
 * Every site, by name: the choices of a host's site and the site host counts.
 * The options alone serve `queryClient.fetchQuery` (the AP planner's map export).
 */
export function geoSitesQueryOptions() {
  return queryOptions({
    queryKey: ['geo', 'sites'],
    queryFn: async ({ signal }) => {
      const rows = await apiRequest<GeoSiteRow[]>('/geo/sites', { signal });
      return [...(rows ?? [])].sort((a, b) => a.name.localeCompare(b.name));
    },
  });
}

export function useGeoSites() {
  return useQuery(geoSitesQueryOptions());
}

/** A site with its floors and Meraki links; disabled for a null id. */
export function geoSiteQueryOptions(siteId: number | null) {
  return queryOptions({
    queryKey: ['geo', 'site', siteId],
    queryFn: ({ signal }) => apiRequest<GeoSite>(`/geo/sites/${siteId}`, { signal }),
    enabled: siteId !== null,
  });
}

export function useGeoSite(siteId: number | null) {
  return useQuery(geoSiteQueryOptions(siteId));
}

export function useGeoFloor(floorId: number | null) {
  return useQuery({
    queryKey: ['geo', 'floor', floorId],
    queryFn: ({ signal }) => apiRequest<GeoFloor>(`/geo/floors/${floorId}`, { signal }),
    enabled: floorId !== null,
  });
}

/** One plan's pins: under its floor's key, so a change to the floor refreshes them. */
export function floorPlacementsKey(floorId: number | null, planId: number | null) {
  return ['geo', 'floor', floorId, 'placements', planId] as const;
}

/** The device pins of one plan of a floor; disabled until both ids are known. */
export function floorPlacementsQueryOptions(floorId: number | null, planId: number | null) {
  return queryOptions({
    queryKey: floorPlacementsKey(floorId, planId),
    queryFn: ({ signal }) =>
      apiRequest<FloorPlacement[]>(
        `/geo/floors/${floorId}/placements${queryString({ plan_id: planId })}`,
        { signal },
      ),
    enabled: floorId !== null && planId !== null,
  });
}

export function useFloorPlacements(floorId: number | null, planId: number | null) {
  return useQuery(floorPlacementsQueryOptions(floorId, planId));
}

// ── Mutations ──────────────────────────────────────────────────────────────

function invalidateGeo(qc: ReturnType<typeof useQueryClient>) {
  qc.invalidateQueries({ queryKey: ['geo'] });
}

export function useCreateGeoFloor(siteId: number) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: FloorInput) =>
      apiRequest<GeoFloor>(`/geo/sites/${siteId}/floors`, {
        method: 'POST',
        body,
      }),
    onSuccess: () => invalidateGeo(qc),
  });
}

export function useUpdateGeoFloor() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ floorId, body }: { floorId: number; body: FloorUpdateInput }) =>
      apiRequest<GeoFloor>(`/geo/floors/${floorId}`, { method: 'PUT', body }),
    onSuccess: () => invalidateGeo(qc),
  });
}

export function useDeleteGeoFloor() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (floorId: number) =>
      apiRequest<void>(`/geo/floors/${floorId}`, { method: 'DELETE' }),
    onSuccess: () => invalidateGeo(qc),
  });
}

export function useUploadFloorImage() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ floorId, file }: { floorId: number; file: File }) => {
      const form = new FormData();
      form.append('file', file);
      return apiRequest<unknown>(`/geo/floors/${floorId}/image`, {
        method: 'POST',
        body: form,
      });
    },
    onSuccess: () => invalidateGeo(qc),
  });
}

type FloorPlanRef = { floorId: number; planId: number };
type PlanImageUpload = { floorId: number; file: File };

function imageForm(file: File): FormData {
  const form = new FormData();
  form.append('file', file);
  return form;
}

/** Writes a plan list change into the cached floor, so the page follows it before the refetch answers. */
function patchCachedPlans(
  qc: QueryClient,
  floorId: number,
  change: (plans: GeoFloorPlan[]) => GeoFloorPlan[],
) {
  qc.setQueryData<GeoFloor>(['geo', 'floor', floorId], (floor) =>
    floor?.plans ? { ...floor, plans: change(floor.plans) } : floor,
  );
}

function storePlan(qc: QueryClient, plan: GeoFloorPlan) {
  patchCachedPlans(qc, plan.floor_id, (plans) => {
    const others = plans
      .filter((p) => p.id !== plan.id)
      .map((p) => (plan.is_main && p.is_main ? { ...p, is_main: false } : p));
    const at = plans.findIndex((p) => p.id === plan.id);
    if (at < 0) return [...others, plan];
    return [...others.slice(0, at), plan, ...others.slice(at)];
  });
}

/**
 * The plan and pin mutations' options, bound to `qc`. A plan change refreshes
 * every geo query (the floor's plans, the site's plan counts, the overview);
 * a pin change refreshes its plan's pins and the overview's counts.
 */
export function floorPlanMutations(qc: QueryClient) {
  const refreshPins = ({ floorId, planId }: FloorPlanRef) => {
    qc.invalidateQueries({ queryKey: floorPlacementsKey(floorId, planId) });
    qc.invalidateQueries({ queryKey: ['geo', 'overview'] });
  };
  return {
    /** Adds one plan; without `name` the server names it after the file. */
    uploadPlan: {
      mutationFn: ({ floorId, file, name }: PlanImageUpload & { name?: string }) =>
        apiRequest<GeoFloorPlan>(`/geo/floors/${floorId}/plans${queryString({ name })}`, {
          method: 'POST',
          body: imageForm(file),
        }),
      onSuccess: (plan: GeoFloorPlan) => {
        storePlan(qc, plan);
        invalidateGeo(qc);
      },
    },
    /** Replaces a plan's image; its pins stay. */
    replacePlanImage: {
      mutationFn: ({ floorId, planId, file }: PlanImageUpload & FloorPlanRef) =>
        apiRequest<GeoFloorPlan>(`/geo/floors/${floorId}/plans/${planId}/image`, {
          method: 'POST',
          body: imageForm(file),
        }),
      onSuccess: (plan: GeoFloorPlan) => {
        storePlan(qc, plan);
        invalidateGeo(qc);
      },
    },
    /** Renames a plan or makes it the main one. */
    updatePlan: {
      mutationFn: ({ floorId, planId, body }: FloorPlanRef & { body: FloorPlanUpdateInput }) =>
        apiRequest<GeoFloorPlan>(`/geo/floors/${floorId}/plans/${planId}`, { method: 'PUT', body }),
      onSuccess: (plan: GeoFloorPlan) => {
        storePlan(qc, plan);
        invalidateGeo(qc);
      },
    },
    /** Deletes a plan and its pins; the server makes the next plan the main one. */
    deletePlan: {
      mutationFn: ({ floorId, planId }: FloorPlanRef) =>
        apiRequest<{ ok: boolean }>(`/geo/floors/${floorId}/plans/${planId}`, { method: 'DELETE' }),
      onSuccess: (_data: { ok: boolean }, vars: FloorPlanRef) => {
        patchCachedPlans(qc, vars.floorId, (plans) => plans.filter((p) => p.id !== vars.planId));
        // The deleted plan's pins are gone with it: refresh the rest, not those.
        const gone = floorPlacementsKey(vars.floorId, vars.planId);
        qc.invalidateQueries({
          queryKey: ['geo'],
          predicate: (q) => !gone.every((part, i) => q.queryKey[i] === part),
        });
      },
    },
    upsertPlacement: {
      mutationFn: ({ floorId, planId, hostId, x_pct, y_pct }: FloorPlanRef & { hostId: number; x_pct: number; y_pct: number }) =>
        apiRequest<FloorPlacement>(`/geo/floors/${floorId}/placements/${hostId}`, {
          method: 'PUT',
          body: { x_pct, y_pct, plan_id: planId },
        }),
      onSuccess: (_data: FloorPlacement, vars: FloorPlanRef) => refreshPins(vars),
    },
    deletePlacement: {
      mutationFn: ({ floorId, planId, hostId }: FloorPlanRef & { hostId: number }) =>
        apiRequest<void>(`/geo/floors/${floorId}/placements/${hostId}${queryString({ plan_id: planId })}`, {
          method: 'DELETE',
        }),
      onSuccess: (_data: void, vars: FloorPlanRef) => refreshPins(vars),
    },
  };
}

export function useUploadFloorPlan() {
  return useMutation(floorPlanMutations(useQueryClient()).uploadPlan);
}

export function useReplaceFloorPlanImage() {
  return useMutation(floorPlanMutations(useQueryClient()).replacePlanImage);
}

export function useUpdateFloorPlan() {
  return useMutation(floorPlanMutations(useQueryClient()).updatePlan);
}

export function useDeleteFloorPlan() {
  return useMutation(floorPlanMutations(useQueryClient()).deletePlan);
}

export function useUpsertFloorPlacement() {
  return useMutation(floorPlanMutations(useQueryClient()).upsertPlacement);
}

export function useDeleteFloorPlacement() {
  return useMutation(floorPlanMutations(useQueryClient()).deletePlacement);
}
