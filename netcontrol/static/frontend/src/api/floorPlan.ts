import { queryOptions, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { apiRequest } from './client';

// ── Types ───────────────────────────────────────────────────────────────────

export interface GeoFloor {
  id: number;
  site_id: number;
  name: string;
  floor_number?: number | null;
  image_filename?: string | null;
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

// ── URL helpers ────────────────────────────────────────────────────────────

export function floorImageUrl(floorId: number, cacheBust?: number | string): string {
  const suffix = cacheBust !== undefined ? `?t=${cacheBust}` : '';
  return `/api/geo/floors/${floorId}/image${suffix}`;
}

// ── Queries ────────────────────────────────────────────────────────────────

export function useGeoOverview() {
  return useQuery({
    queryKey: ['geo', 'overview'],
    queryFn: ({ signal }) => apiRequest<GeoSiteSummary[]>('/geo/overview', { signal }),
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

export function useFloorPlacements(floorId: number | null) {
  return useQuery({
    queryKey: ['geo', 'floor', floorId, 'placements'],
    queryFn: ({ signal }) => apiRequest<FloorPlacement[]>(`/geo/floors/${floorId}/placements`, { signal }),
    enabled: floorId !== null,
  });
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

export function useUpsertFloorPlacement() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({
      floorId,
      hostId,
      x_pct,
      y_pct,
    }: {
      floorId: number;
      hostId: number;
      x_pct: number;
      y_pct: number;
    }) =>
      apiRequest<FloorPlacement>(
        `/geo/floors/${floorId}/placements/${hostId}`,
        { method: 'PUT', body: { x_pct, y_pct } },
      ),
    onSuccess: (_data, vars) => {
      qc.invalidateQueries({
        queryKey: ['geo', 'floor', vars.floorId, 'placements'],
      });
      qc.invalidateQueries({ queryKey: ['geo', 'overview'] });
    },
  });
}

export function useDeleteFloorPlacement() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ floorId, hostId }: { floorId: number; hostId: number }) =>
      apiRequest<void>(`/geo/floors/${floorId}/placements/${hostId}`, {
        method: 'DELETE',
      }),
    onSuccess: (_data, vars) => {
      qc.invalidateQueries({
        queryKey: ['geo', 'floor', vars.floorId, 'placements'],
      });
      qc.invalidateQueries({ queryKey: ['geo', 'overview'] });
    },
  });
}
