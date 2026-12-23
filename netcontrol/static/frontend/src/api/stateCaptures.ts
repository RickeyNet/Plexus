/**
 * State captures (`/api/state-captures`): the routes, routing neighbors,
 * interface states and MAC and ARP counts of devices at one moment, taken on
 * demand or around a deployment, and what differs between two of them.
 */
import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { apiRequest } from './client';
import type { CommandRun, CommandRunHost, CommandRunStatus } from './commandRuns';

export type StateArea =
  | 'routes'
  | 'neighbors'
  | 'interfaces'
  | 'mac'
  | 'arp'
  | 'stp'
  | 'trunks'
  | 'port_channels'
  | 'modules'
  | 'stack'
  | 'environment'
  | 'cdp_lldp'
  | 'fhrp'
  | 'vlans'
  | 'poe'
  | 'err_disabled';

export interface StateCapture
  extends Pick<CommandRun, 'hosts_total' | 'hosts_ok' | 'hosts_partial' | 'hosts_failed' | 'hosts_skipped'> {
  id: number;
  name: string;
  /** The inventory group it was taken of; null for chosen devices. */
  group_id: number | null;
  group_name: string | null;
  deployment_id: number | null;
  deployment_name: string | null;
  /** Empty for a capture on demand. */
  phase: '' | 'before' | 'after';
  created_by: string;
  created_at: string;
  finished_at: string | null;
  status: CommandRunStatus;
}

export interface StateCaptureHost extends Omit<CommandRunHost, 'started_at'> {
  /** What was read; empty for a device that was not. `absent`: it has no such table. */
  areas: Partial<Record<StateArea, { status: 'ok' | 'failed' | 'absent'; error: string; count: number }>>;
}

export interface StateCaptureDetail extends StateCapture {
  hosts: StateCaptureHost[];
}

export interface StateChange {
  item: string;
  /** Null: not there. */
  before: string | null;
  after: string | null;
  /** A route that is gone, a neighbor or an interface that is no longer up. */
  worse: boolean;
}

export interface StateAreaDiff {
  area: StateArea;
  label: string;
  /** `unread`: read before and not after; `not_compared`: not read before. */
  result: 'same' | 'changed' | 'unread' | 'not_compared';
  /** The size of the table, null when it was not read. */
  before: number | null;
  after: number | null;
  error: string;
  total: number;
  lost: number;
  /** The first differences, losses first; empty for MAC and ARP, compared by size. */
  items: StateChange[];
}

export interface StateHostDiff {
  /** Null: an upgrade's device that is not in the inventory. */
  host_id: number | null;
  hostname: string;
  before_error: string;
  after_error: string;
  areas: StateAreaDiff[];
  /** A deployment's only: why the device breaks its rule. */
  reasons?: string[];
}

export interface StateCaptureComparison {
  before: StateCapture;
  after: StateCapture;
  hosts: StateHostDiff[];
}

/** What a deployment's verification accepts; null: that is not checked. */
export interface StateChecks {
  enabled: boolean;
  neighbors_lost: number | null;
  interfaces_down: number | null;
  routes_lost_pct: number | null;
  mac_drop_pct: number | null;
  arp_drop_pct: number | null;
}

export interface DeploymentState {
  state_checks: StateChecks;
  before: StateCapture | null;
  after: StateCapture | null;
  hosts: StateHostDiff[];
}

export interface StateCaptureBody {
  name?: string;
  host_ids?: number[];
  group_id?: number;
  credential_id?: number;
}

const PATH = '/state-captures';
const KEY = ['state-captures'];

export const STATE_CAPTURE_PAGE = 50;

/** Newest first. Read again every few seconds while one is being taken. */
export function useStateCaptures(limit: number) {
  return useQuery<StateCapture[]>({
    queryKey: [...KEY, 'list', limit],
    queryFn: ({ signal }) => apiRequest(`${PATH}?limit=${limit}`, { signal }),
    refetchInterval: (query) => (query.state.data?.some((c) => c.status === 'running') ? 3_000 : 30_000),
    placeholderData: keepPreviousData,
  });
}

export function useStateCapture(id: number) {
  return useQuery<StateCaptureDetail>({
    queryKey: [...KEY, 'capture', id],
    queryFn: ({ signal }) => apiRequest(`${PATH}/${id}`, { signal }),
    refetchInterval: (query) => (query.state.data?.status === 'running' ? 2_000 : false),
  });
}

export function useCompareStateCaptures(beforeId: number, afterId: number) {
  return useQuery<StateCaptureComparison>({
    queryKey: [...KEY, 'compare', beforeId, afterId],
    queryFn: ({ signal }) => apiRequest(`${PATH}/${beforeId}/compare/${afterId}`, { signal }),
  });
}

export function useStartStateCapture() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: StateCaptureBody) =>
      apiRequest<{ id: number; status: string; hosts: number; skipped: number }>(PATH, { method: 'POST', body }),
    onSuccess: () => qc.invalidateQueries({ queryKey: KEY }),
  });
}

/** The state before and after a deployment; read again until the second capture is done. */
export function useDeploymentState(deploymentId: number, settling: boolean) {
  return useQuery<DeploymentState>({
    queryKey: ['deployment', deploymentId, 'state'],
    queryFn: ({ signal }) => apiRequest(`/deployments/${deploymentId}/state`, { signal }),
    refetchInterval: (query) => (settling || query.state.data?.after?.status === 'running' ? 5_000 : false),
  });
}
