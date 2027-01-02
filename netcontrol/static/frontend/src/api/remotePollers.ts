/**
 * Remote polling agents (docs/remote-pollers.md): the admin list and its
 * actions, and which poller polls a group or a host.
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { apiRequest } from './client';

export type PollerState = 'online' | 'offline' | 'disabled' | 'never';

/** Who polls a poller's hosts while it is offline: this server, its backup poller, or nobody. */
export type FailoverPolicy = 'central' | 'poller' | 'none';

/** Where a failed poller's hosts are polled meanwhile. */
export interface FailoverInfo {
  to: 'central' | 'poller';
  poller_id: number | null;
  poller_name: string | null;
}

export interface RemotePoller {
  job_peer?: string;
  job_groups?: number[];
  job_secrets?: number[];
  job_generation?: number;
  jobs_ready?: boolean;
  id: number;
  name: string;
  description: string;
  enabled: boolean;
  state: PollerState;
  token_prefix: string;
  created_by: string;
  created_at: string | null;
  token_rotated_at: string | null;
  last_seen_at: string | null;
  agent_version: string;
  last_address: string;
  last_counts: Record<string, number>;
  last_error: string;
  host_count: number;
  failover_policy: FailoverPolicy;
  backup_poller_id: number | null;
  /** Set while the poller is failed over (offline, or back for less than one poll interval). */
  failover: FailoverInfo | null;
}

/** The failover fields of the create and update calls. */
export interface FailoverChoice {
  failover_policy: FailoverPolicy;
  backup_poller_id: number | null;
}

export interface RemotePollerList {
  pollers: RemotePoller[];
  offline_after_seconds: number;
  allow_http: boolean;
}

export interface RemotePollerWithToken {
  poller: RemotePoller;
  token: string;
}

export interface PollerChoice {
  id: number;
  name: string;
  enabled: boolean;
}

export type HostPollerMode = 'inherit' | 'central' | 'poller';

export interface HostPoller {
  host_id: number;
  mode: HostPollerMode;
  poller_id: number | null;
  group_poller_id: number | null;
  effective_poller_id: number | null;
  /** The host's failed poller while it is polled by a failover (else null). */
  failover_from_poller_id?: number | null;
}

export interface GroupPoller {
  group_id: number;
  poller_id: number | null;
}

/** The remote poller of a Devices row (null: polled centrally). */
export interface PollRowPoller {
  id: number;
  name: string;
  state: PollerState;
  last_seen_at: string | null;
  /** Set while the host's poller is failed over: who polls it meanwhile. */
  failover?: FailoverInfo | null;
}

export const remotePollerKeys = {
  list: ['admin', 'remote-pollers'] as const,
  choices: ['remote-pollers', 'choices'] as const,
  host: (id: number) => ['remote-pollers', 'host', id] as const,
  group: (id: number) => ['remote-pollers', 'group', id] as const,
};

export function useRemotePollers() {
  return useQuery<RemotePollerList>({
    queryKey: remotePollerKeys.list,
    queryFn: ({ signal }) => apiRequest('/admin/remote-pollers', { signal }),
    refetchInterval: 60_000,
  });
}

function useInvalidatePollers() {
  const qc = useQueryClient();
  return () => qc.invalidateQueries({ queryKey: ['admin', 'remote-pollers'] }).then(() =>
    qc.invalidateQueries({ queryKey: ['remote-pollers'] }),
  );
}

export function useCreateRemotePoller() {
  const invalidate = useInvalidatePollers();
  return useMutation({
    mutationFn: (data: { name: string; description: string } & Partial<FailoverChoice>) =>
      apiRequest<RemotePollerWithToken>('/admin/remote-pollers', { method: 'POST', body: data }),
    onSuccess: invalidate,
    // The answer holds the token: drop it from the cache once the dialog is gone.
    gcTime: 0,
  });
}

export interface JobDevice {
  central: boolean;
  id: number;
  hostname: string;
  address: string;
  pin: { address: string; port: number; fingerprint: string } | null;
}

export function useJobDevices(id: number) {
  return useQuery<JobDevice[]>({
    queryKey: [...remotePollerKeys.list, id, 'job-devices'],
    queryFn: ({ signal }) => apiRequest(`/admin/remote-pollers/${id}/job-devices`, { signal }),
  });
}

export function useJobPin() {
  const invalidate = useInvalidatePollers();
  return useMutation({
    mutationFn: ({ id, ...body }: { id: number; address: string; port: number; fingerprint: string }) =>
      apiRequest(`/admin/hosts/${id}/job-key`, { method: 'PUT', body }),
    onSuccess: invalidate,
  });
}

export function useJobPolicy(id: number) {
  const invalidate = useInvalidatePollers();
  return useMutation({
    mutationFn: (body: { generation: number; peer: string; groups: number[]; secrets: number[] }) =>
      apiRequest(`/admin/remote-pollers/${id}/jobs`, { method: 'PUT', body }),
    onSuccess: invalidate,
  });
}

export function useUpdateRemotePoller() {
  const invalidate = useInvalidatePollers();
  return useMutation({
    mutationFn: ({
      id,
      ...data
    }: { id: number; name?: string; description?: string; enabled?: boolean } & Partial<FailoverChoice>) =>
      apiRequest<{ poller: RemotePoller }>(`/admin/remote-pollers/${id}`, { method: 'PUT', body: data }),
    onSuccess: invalidate,
  });
}

export function useRotateRemotePollerToken() {
  const invalidate = useInvalidatePollers();
  return useMutation({
    mutationFn: (id: number) =>
      apiRequest<RemotePollerWithToken>(`/admin/remote-pollers/${id}/token`, { method: 'POST' }),
    onSuccess: invalidate,
    // The answer holds the token: drop it from the cache once the dialog is gone.
    gcTime: 0,
  });
}

export function useDeleteRemotePoller() {
  const invalidate = useInvalidatePollers();
  return useMutation({
    mutationFn: (id: number) => apiRequest(`/admin/remote-pollers/${id}`, { method: 'DELETE' }),
    onSuccess: invalidate,
  });
}

/** The pollers a group or host can be assigned to (names only). */
export function usePollerChoices() {
  return useQuery<PollerChoice[]>({
    queryKey: remotePollerKeys.choices,
    queryFn: ({ signal }) => apiRequest('/remote-pollers', { signal }),
    staleTime: 60_000,
  });
}

export function useHostPoller(hostId: number | null) {
  return useQuery<HostPoller>({
    queryKey: remotePollerKeys.host(hostId ?? 0),
    queryFn: ({ signal }) => apiRequest(`/hosts/${hostId}/poller`, { signal }),
    enabled: hostId != null,
  });
}

export function useGroupPoller(groupId: number | null) {
  return useQuery<GroupPoller>({
    queryKey: remotePollerKeys.group(groupId ?? 0),
    queryFn: ({ signal }) => apiRequest(`/inventory/${groupId}/poller`, { signal }),
    enabled: groupId != null,
  });
}

/** Save which poller polls a group (null: central) or a host; refreshes the assignment queries. */
export function useSavePolledBy() {
  const qc = useQueryClient();
  return async (
    owner: { kind: 'host' | 'group'; id: number },
    choice: { mode: HostPollerMode; poller_id: number | null },
  ): Promise<void> => {
    if (owner.kind === 'group') {
      await apiRequest(`/inventory/${owner.id}/poller`, { method: 'PUT', body: { poller_id: choice.poller_id } });
    } else {
      await apiRequest(`/hosts/${owner.id}/poller`, { method: 'PUT', body: choice });
    }
    await Promise.all([
      qc.invalidateQueries({ queryKey: ['remote-pollers'] }),
      qc.invalidateQueries({ queryKey: ['admin', 'remote-pollers'] }),
    ]);
  };
}
