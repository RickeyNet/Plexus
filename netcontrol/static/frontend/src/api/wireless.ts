/**
 * Wireless controllers and access points (docs/monitoring.md#wireless-access-points):
 * the APs of Cisco and Aruba controllers read over SNMP and of Meraki
 * organizations, with their state, clients and channel use. Backend
 * endpoints under /api/monitoring/wireless (reads: monitoring; forgetting an
 * AP: monitoring.write). The types mirror those endpoints' JSON.
 */
import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { apiRequest } from './client';

export type AccessPointState = 'up' | 'down' | 'disabled' | 'joining' | 'unknown';
export type WirelessSource = 'snmp' | 'meraki';

export interface AccessPointRadio {
  /** Radio slot (SNMP) or band key (Meraki: "2.4", "5", "6"). */
  slot: string;
  band: string;
  channel: number | null;
  /** Channel utilization in % (null: not read). */
  utilization: number | null;
  clients: number | null;
  /** Off when false; null or absent (a sample of an earlier version): not known. */
  enabled?: boolean | null;
}

export interface AccessPoint {
  id: number;
  source: WirelessSource;
  vendor: string;
  host_id: number | null;
  org_ref: number | null;
  /** The controller host's name, or the Meraki organization's. */
  controller: string;
  name: string;
  mac: string;
  model: string;
  serial: string;
  location: string;
  /** The Meraki network. */
  network: string;
  state: AccessPointState;
  raw_status: string;
  /** Absent from the controller's last read (it was joined before). */
  missing: boolean;
  clients: number | null;
  radios: AccessPointRadio[];
  max_utilization: number | null;
  /** Seconds since the AP joined its controller. */
  joined_seconds: number | null;
  /** Open alert kinds: "down", "util", "clients". */
  alerting: string[];
  first_seen: string | null;
  last_seen: string | null;
  state_since: string | null;
}

export interface WirelessController {
  /** `host:<id>` or `meraki:<source id>`. */
  key: string;
  source: WirelessSource;
  host_id: number | null;
  org_ref: number | null;
  name: string;
  vendor: string;
  result: string;
  message: string;
  read_at: string | null;
  aps_total: number;
  aps_joined: number;
  aps_down: number;
  clients: number;
  max_utilization: number | null;
}

export interface WirelessSettings {
  enabled: boolean;
  interval_seconds: number;
  util_threshold: number;
  util_consecutive: number;
  clients_threshold: number;
  down_summary_min: number;
}

export interface WirelessOverview {
  controllers: WirelessController[];
  access_points: AccessPoint[];
  settings: WirelessSettings;
}

export interface HostAccessPoints {
  host_id: number;
  access_points: AccessPoint[];
  /** The channel utilization alert threshold in %. */
  util_threshold: number;
}

export interface AccessPointSample {
  sampled_at: string;
  clients: number | null;
  radios: AccessPointRadio[];
}

export interface AccessPointHistory {
  access_point: AccessPoint;
  hours: number;
  days: number;
  samples: AccessPointSample[];
  uptime_pct: number | null;
  down_seconds: number;
  outages: { started_at: string; ended_at: string | null }[];
}

export const wirelessKeys = {
  all: ['wireless'] as const,
  overview: ['wireless', 'overview'] as const,
  host: (hostId: number) => ['wireless', 'host', hostId] as const,
  history: (apId: number, hours: number) => ['wireless', 'history', apId, hours] as const,
};

const REFETCH_MS = 60_000;

/** Every controller and AP the caller may read. */
export function useWireless() {
  return useQuery<WirelessOverview>({
    queryKey: wirelessKeys.overview,
    queryFn: ({ signal }) => apiRequest('/monitoring/wireless', { signal }),
    refetchInterval: REFETCH_MS,
  });
}

/** The APs of one controller host (the device page). */
export function useHostAccessPoints(hostId: number) {
  return useQuery<HostAccessPoints>({
    queryKey: wirelessKeys.host(hostId),
    queryFn: ({ signal }) => apiRequest(`/monitoring/wireless/hosts/${hostId}/access-points`, { signal }),
  });
}

export function useAccessPointHistory(apId: number | null, hours: number) {
  return useQuery<AccessPointHistory>({
    queryKey: wirelessKeys.history(apId ?? 0, hours),
    queryFn: ({ signal }) => apiRequest(`/monitoring/wireless/access-points/${apId}/history?hours=${hours}`, { signal }),
    enabled: apId != null,
    placeholderData: keepPreviousData,
  });
}

/** monitoring.write: forget an AP (a decommissioned one still listed as down). */
export function useForgetAccessPoint() {
  const qc = useQueryClient();
  return useMutation<unknown, Error, number>({
    mutationFn: (id) => apiRequest(`/monitoring/wireless/access-points/${id}`, { method: 'DELETE' }),
    onSuccess: () => void qc.invalidateQueries({ queryKey: wirelessKeys.all }),
  });
}
