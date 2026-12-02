/**
 * Manual "depends on" parents of inventory hosts and groups (host down root
 * cause, docs/monitoring.md#host-down-and-unreachable-hosts).
 */
import { useQuery, useQueryClient } from '@tanstack/react-query';

import { apiRequest } from './client';

export interface DependencyHost {
  id: number;
  hostname: string;
  ip_address: string;
  group_id: number | null;
}

export interface HostDependencies {
  host_id: number;
  /** The hosts this host itself depends on. */
  parents: DependencyHost[];
  /** Parents outside the caller's scope (counted only). */
  hidden_parents: number;
  /** The parents of the host's group (used when the host has none of its own). */
  group_parents: DependencyHost[];
  hidden_group_parents: number;
  /** Which parents the root cause uses: '' when none. */
  effective: 'host' | 'group' | '';
  /** The hosts that name this host as a parent. */
  dependants: DependencyHost[];
  hidden_dependants: number;
  /** The groups whose hosts depend on this host. */
  dependant_groups: { id: number; name: string }[];
  hidden_dependant_groups: number;
}

export interface GroupDependencies {
  group_id: number;
  parents: DependencyHost[];
  hidden_parents: number;
}

export type DependencyOwner = { kind: 'host' | 'group'; id: number };

export const dependencyKeys = {
  host: (id: number) => ['host-dependencies', id] as const,
  group: (id: number) => ['group-dependencies', id] as const,
};

function ownerPath(owner: DependencyOwner): string {
  return owner.kind === 'host' ? `/hosts/${owner.id}/dependencies` : `/inventory/${owner.id}/dependencies`;
}

export function useHostDependencies(hostId: number | null) {
  return useQuery<HostDependencies>({
    queryKey: dependencyKeys.host(hostId ?? 0),
    queryFn: ({ signal }) => apiRequest(`/hosts/${hostId}/dependencies`, { signal }),
    enabled: hostId != null,
  });
}

export function useGroupDependencies(groupId: number | null) {
  return useQuery<GroupDependencies>({
    queryKey: dependencyKeys.group(groupId ?? 0),
    queryFn: ({ signal }) => apiRequest(`/inventory/${groupId}/dependencies`, { signal }),
    enabled: groupId != null,
  });
}

/** Replace an owner's parents; refreshes every dependency query (a change moves dependants too). */
export function useSaveDependencies() {
  const qc = useQueryClient();
  return async (owner: DependencyOwner, parentIds: number[]): Promise<void> => {
    await apiRequest(ownerPath(owner), { method: 'PUT', body: { parent_ids: parentIds } });
    await Promise.all([
      qc.invalidateQueries({ queryKey: ['host-dependencies'] }),
      qc.invalidateQueries({ queryKey: ['group-dependencies'] }),
    ]);
  };
}
