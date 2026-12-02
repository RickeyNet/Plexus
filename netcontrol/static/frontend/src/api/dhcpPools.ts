/**
 * DHCP pool utilization (docs/monitoring.md#dhcp-pool-utilization): the
 * pools of Cisco IOS DHCP servers, Meraki appliances and IPAM DHCP servers,
 * with their alert level and history.
 */
import { keepPreviousData, useQuery } from '@tanstack/react-query';

import { apiRequest } from './client';

export type DhcpPoolLevel = 'ok' | 'warning' | 'critical';

export interface DhcpPool {
  id: number;
  source: string;
  source_label: string;
  host_id: number | null;
  hostname: string;
  dhcp_server_id: number | null;
  device_name: string;
  site: string;
  pool_name: string;
  subnet: string;
  address_range: string;
  vlan: string;
  size: number;
  used: number;
  free: number;
  utilization_pct: number;
  level: DhcpPoolLevel;
  level_since: string | null;
  first_seen_at: string | null;
  last_seen_at: string | null;
}

export interface DhcpPoolThresholds {
  enabled: boolean;
  warning_pct: number;
  critical_pct: number;
  min_free: number;
  min_size: number;
  hysteresis_pct: number;
}

export interface DhcpPoolList {
  pools: DhcpPool[];
  thresholds: DhcpPoolThresholds;
}

export interface DhcpPoolSample {
  at: string;
  size: number;
  used: number;
  utilization_pct: number;
}

export interface DhcpPoolHistory {
  pool: DhcpPool;
  hours: number;
  samples: DhcpPoolSample[];
}

export const dhcpPoolKeys = {
  list: (hostId: number | null) => ['dhcp-pools', hostId] as const,
  history: (poolId: number, hours: number) => ['dhcp-pool-history', poolId, hours] as const,
};

/** Every pool the caller may read, or those of one inventory host. */
export function useDhcpPools(hostId: number | null = null, enabled = true) {
  return useQuery<DhcpPoolList>({
    queryKey: dhcpPoolKeys.list(hostId),
    queryFn: ({ signal }) =>
      apiRequest(hostId != null ? `/monitoring/dhcp-pools?host_id=${hostId}` : '/monitoring/dhcp-pools', { signal }),
    enabled,
  });
}

export function useDhcpPoolHistory(poolId: number | null, hours: number) {
  return useQuery<DhcpPoolHistory>({
    queryKey: dhcpPoolKeys.history(poolId ?? 0, hours),
    queryFn: ({ signal }) => apiRequest(`/monitoring/dhcp-pools/${poolId}/history?hours=${hours}`, { signal }),
    enabled: poolId != null,
    placeholderData: keepPreviousData,
  });
}
