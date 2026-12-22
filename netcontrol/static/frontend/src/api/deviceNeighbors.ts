/** The CDP / LLDP neighbors of a device (`GET /api/monitoring/hosts/{id}/neighbors`). */
import { useQuery } from '@tanstack/react-query';

import { apiRequest } from './client';

export interface DeviceNeighbor {
  local_interface: string;
  /** The neighbor's inventory host; null when it is not in the inventory (a phone, an unmanaged switch). */
  neighbor_host_id: number | null;
  neighbor_name: string;
  neighbor_ip: string;
  neighbor_interface: string;
  protocol: string;
}

export interface DeviceNeighbors {
  host_id: number;
  neighbors: DeviceNeighbor[];
}

export const deviceNeighborsKey = (hostId: number | null) => ['device-neighbors', hostId] as const;

export function useDeviceNeighbors(hostId: number | null) {
  return useQuery<DeviceNeighbors>({
    queryKey: deviceNeighborsKey(hostId),
    queryFn: ({ signal }) => apiRequest(`/monitoring/hosts/${hostId}/neighbors`, { signal }),
    enabled: hostId != null,
  });
}
