// Endpoint tracking: the watched MAC addresses, the new-address rules, the
// free ports per switch and the collection schedule (`/api/mac-tracking`,
// `/api/admin/mac-tracking`, netcontrol/routes/endpoint_tracking.py).

import { useMutation, useQuery, useQueryClient, type QueryClient } from '@tanstack/react-query';

import { apiRequest } from './client';

export type EndpointSeverity = 'info' | 'warning' | 'critical';

export interface MacWatchSettings {
  name: string;
  alert_appears: boolean;
  alert_moves: boolean;
  /** 1 to 8760: how long it must be gone for its return to be an appearance. */
  absent_hours: number;
  severity: EndpointSeverity;
}

export interface MacWatch extends MacWatchSettings {
  id: number;
  mac_address: string;
  /** Where it was last seen ("access-sw1 port Gi1/0/3"); empty when never. */
  location_text: string;
  /** Seen on a port between switches only: its own port is not known. */
  location_uplink: boolean;
  host_id: number | null;
  vlan: number;
  ip_address: string;
  last_seen_at: string | null;
  /** The first collection that no longer saw it; null while it is seen. */
  missing_since: string | null;
}

export type NewAddressScope = 'all' | 'groups' | 'hosts' | 'meraki';

export interface NewAddressRuleSettings {
  name: string;
  enabled: boolean;
  scope: NewAddressScope;
  /** Inventory group or device ids, by `scope`. */
  scope_ids: number[];
  /** Empty: every VLAN. */
  vlans: number[];
  skip_randomized: boolean;
  severity: EndpointSeverity;
}

export interface NewAddressRule extends NewAddressRuleSettings {
  id: number;
  /** Until then what it sees is learned and raises nothing. */
  learn_until: string | null;
}

export type PortStatus = 'in_use' | 'recent' | 'free' | 'watching' | 'unknown';

export interface SwitchPorts extends Record<PortStatus, number> {
  host_id: number;
  hostname: string;
  ip_address: string;
  group_name: string | null;
  ports: number;
  read_at: string | null;
}

export interface SwitchPort {
  port: string;
  description: string;
  status: PortStatus;
  shut_down: boolean;
  vlan: number;
  speed_mbps: number;
  last_used_at: string | null;
  watched_since: string | null;
}

export interface MacTrackingSchedule {
  enabled: boolean;
  /** 300 to 86400. */
  interval_seconds: number;
}

const BASE = '/mac-tracking';
const ROOT = ['mac-tracking'] as const;
const WATCHES = [...ROOT, 'watches'] as const;
const RULES = [...ROOT, 'new-address-rules'] as const;
const SCHEDULE = ['admin', 'mac-tracking'] as const;
const REFETCH_MS = 60_000;

const invalidate = (qc: QueryClient, key: readonly string[]) => qc.invalidateQueries({ queryKey: key });

/** `available`: false for a user limited to selected inventory groups. */
export function useMacWatches() {
  return useQuery<{ watches: MacWatch[]; available: boolean }>({
    queryKey: WATCHES,
    queryFn: ({ signal }) => apiRequest(`${BASE}/watches`, { signal }),
    refetchInterval: REFETCH_MS,
  });
}

export function useSaveMacWatch() {
  const qc = useQueryClient();
  return useMutation<MacWatch, Error, { id?: number; mac_address: string; data: MacWatchSettings }>({
    mutationFn: ({ id, mac_address, data }) =>
      id == null
        ? apiRequest(`${BASE}/watches`, { method: 'POST', body: { ...data, mac_address } })
        : apiRequest(`${BASE}/watches/${id}`, { method: 'PUT', body: data }),
    onSuccess: () => invalidate(qc, WATCHES),
  });
}

export function useDeleteMacWatch() {
  const qc = useQueryClient();
  return useMutation<unknown, Error, number>({
    mutationFn: (id) => apiRequest(`${BASE}/watches/${id}`, { method: 'DELETE' }),
    onSuccess: () => invalidate(qc, WATCHES),
  });
}

export function useNewAddressRules() {
  return useQuery<{ rules: NewAddressRule[]; available: boolean }>({
    queryKey: RULES,
    queryFn: ({ signal }) => apiRequest(`${BASE}/new-address-rules`, { signal }),
  });
}

export function useSaveNewAddressRule() {
  const qc = useQueryClient();
  return useMutation<NewAddressRule, Error, { id?: number; learn_hours: number; data: NewAddressRuleSettings }>({
    mutationFn: ({ id, learn_hours, data }) =>
      id == null
        ? apiRequest(`${BASE}/new-address-rules`, { method: 'POST', body: { ...data, learn_hours } })
        : apiRequest(`${BASE}/new-address-rules/${id}`, { method: 'PUT', body: data }),
    onSuccess: () => invalidate(qc, RULES),
  });
}

export function useDeleteNewAddressRule() {
  const qc = useQueryClient();
  return useMutation<unknown, Error, number>({
    mutationFn: (id) => apiRequest(`${BASE}/new-address-rules/${id}`, { method: 'DELETE' }),
    onSuccess: () => invalidate(qc, RULES),
  });
}

export function useFreePorts(days: number) {
  return useQuery<{ days: number; switches: SwitchPorts[] }>({
    queryKey: [...ROOT, 'free-ports', days],
    queryFn: ({ signal }) => apiRequest(`${BASE}/free-ports?days=${days}`, { signal }),
  });
}

export function useSwitchPorts(hostId: number, days: number) {
  return useQuery<{ days: number; switch: SwitchPorts | null; ports: SwitchPort[] }>({
    queryKey: [...ROOT, 'free-ports', days, hostId],
    queryFn: ({ signal }) => apiRequest(`${BASE}/free-ports/${hostId}?days=${days}`, { signal }),
  });
}

/** The free ports of every switch as CSV. */
export const freePortsExportUrl = (days: number) => `/api${BASE}/free-ports/export?days=${days}`;

export function useMacTrackingSchedule() {
  return useQuery<MacTrackingSchedule>({
    queryKey: SCHEDULE,
    queryFn: ({ signal }) => apiRequest('/admin/mac-tracking', { signal }),
  });
}

export function useUpdateMacTrackingSchedule() {
  const qc = useQueryClient();
  return useMutation<MacTrackingSchedule, Error, MacTrackingSchedule>({
    mutationFn: (body) => apiRequest('/admin/mac-tracking', { method: 'PUT', body }),
    onSuccess: () => invalidate(qc, SCHEDULE),
  });
}
