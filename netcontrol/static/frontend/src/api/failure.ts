// What a simulated failure affects: GET /api/topology/failure/impact. It reads
// stored data only; nothing is sent to a device and nothing is saved.

import { keepPreviousData, useQuery } from '@tanstack/react-query';

import { apiRequest } from './client';

export type NodeId = number | string;

/** The failure set of a request: at most four picks, failed together. */
export interface FailurePicks {
  /** Map node ids. */
  devices: NodeId[];
  /** Map link ids. */
  links: NodeId[];
  /** Site ids. */
  sites: number[];
  /** Circuit ids. */
  circuits: number[];
}

export type PathAfter = 'survives' | 'survives_in_part' | 'blocked' | 'lost' | 'unknown' | 'ends_at_failed';

export interface FailedElement {
  /** device | link | interface | member | site | circuit */
  kind: string;
  label: string;
  node?: NodeId;
  edge?: NodeId;
  id?: number;
  /** What a site or a circuit is made of on the map. */
  parts?: string[];
}

/** The devices and links of the map a path passes. */
export interface DrawnPath {
  nodes: NodeId[];
  edges: NodeId[];
}

export interface ImpactPath {
  id: number;
  name: string;
  source: string;
  destination: string;
  protocol: string;
  port: number | null;
  /** The verdict of the trace now; null for a path that was not checked. */
  before: string | null;
  after: PathAfter;
  label: string;
  summary: string;
  /** False for a path the simulation did not take or did not reach in time. */
  checked: boolean;
  rules: string[];
  map?: { present: DrawnPath; simulated: DrawnPath };
}

export interface ImpactSavedPaths {
  /** False for an account limited to some inventory groups. */
  available: boolean;
  checked: number;
  not_checked: number;
  not_affected: number;
  affected: ImpactPath[];
}

export interface ImpactService {
  id: number;
  name: string;
  before: string;
  after: string;
  summary: string;
  sla_at_risk: boolean;
}

export interface ImpactSite {
  id: number;
  name: string;
  devices: number;
  failed: boolean;
  before: { state: string; devices_down: number };
  after: { state: string; devices_down: number; devices_unknown?: number };
}

export interface ImpactDevice {
  node: NodeId;
  host_id: number | null;
  label: string;
  before: string;
  after: string;
  reason: string;
}

export interface FailureImpact {
  failed: FailedElement[];
  saved_paths: ImpactSavedPaths;
  services: ImpactService[];
  sites: ImpactSite[];
  devices: ImpactDevice[];
  limited: boolean;
  left_out: string[];
  notes: string[];
  /** When the oldest route, configuration or routing state used was collected; null when no date is known. */
  oldest_capture: string | null;
}

/** The query string of a failure set (`?device=1&link=a&site=3`); '' for none. */
export function failureQuery(picks: FailurePicks): string {
  const params = new URLSearchParams();
  for (const id of picks.devices) params.append('device', String(id));
  for (const id of picks.links) params.append('link', String(id));
  for (const id of picks.sites) params.append('site', String(id));
  for (const id of picks.circuits) params.append('circuit', String(id));
  const text = params.toString();
  return text ? `?${text}` : '';
}

/** What failing `picks` together affects; `null` (nothing picked) asks nothing. */
export function useFailureImpact(picks: FailurePicks | null) {
  const query = picks ? failureQuery(picks) : '';
  return useQuery({
    queryKey: ['topology', 'failure', 'impact', query],
    queryFn: ({ signal }) => apiRequest<FailureImpact>(`/topology/failure/impact${query}`, { signal }),
    enabled: query !== '',
    // The result of the last failure set stays on screen while the next one runs.
    placeholderData: keepPreviousData,
    // A failed simulation is reported, not run again by itself: it can take a minute.
    retry: false,
  });
}
