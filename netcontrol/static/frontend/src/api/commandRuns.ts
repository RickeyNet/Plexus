/**
 * The command runner (`/api/command-runs`): read-only show commands run on
 * devices, the output kept per device, two runs compared.
 */
import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { apiRequest } from './client';

/** `interrupted`: the server stopped before the run ended. */
export type CommandRunStatus = 'running' | 'success' | 'partial' | 'failed' | 'interrupted';

export interface CommandRun {
  id: number;
  name: string;
  /** The inventory group the run was started on; null for chosen devices. */
  group_id: number | null;
  group_name: string | null;
  /** Keys of the command sets, and the commands typed beside them. */
  sets: string[];
  commands: string[];
  created_by: string;
  created_at: string;
  finished_at: string | null;
  status: CommandRunStatus;
  hosts_total: number;
  hosts_ok: number;
  hosts_partial: number;
  hosts_failed: number;
  hosts_skipped: number;
}

export interface CommandRunHost {
  id: number;
  /** Null once the device has left the inventory. */
  host_id: number | null;
  hostname: string;
  ip_address: string;
  device_type: string;
  status: 'queued' | 'running' | 'success' | 'partial' | 'failed' | 'skipped' | 'interrupted';
  /** Why a device was skipped or not read. */
  error: string;
  started_at: string | null;
  finished_at: string | null;
}

export interface CommandRunDetail extends CommandRun {
  hosts: CommandRunHost[];
}

export interface CommandOutput {
  command: string;
  status: 'ok' | 'failed' | 'not_allowed';
  output: string;
  error: string;
  /** Only the first part of a very long answer is kept. */
  truncated: boolean;
}

export interface CommandRunHostOutput extends CommandRunHost {
  outputs: CommandOutput[];
  secrets_masked: boolean;
}

export interface CommandCatalog {
  sets: { key: string; label: string }[];
  platforms: { label: string; device_types: string[]; allowed: string[]; sets: Record<string, string[]> }[];
}

export interface CommandRunBody {
  name?: string;
  host_ids?: number[];
  group_id?: number;
  sets: string[];
  commands: string[];
  credential_id?: number;
}

export type CompareResult = 'same' | 'changed' | 'only_base' | 'only_other' | 'not_compared';

export interface CompareRow {
  host_id: number;
  hostname: string;
  command: string;
  result: CompareResult;
}

export interface CommandRunComparison {
  base: CommandRun;
  other: CommandRun;
  rows: CompareRow[];
}

export interface CommandRunHostComparison {
  host_id: number;
  hostname: string;
  diffs: { command: string; diff: string; added: number; removed: number }[];
  secrets_masked: boolean;
}

const PATH = '/command-runs';
const KEY = ['command-runs'];

export const COMMAND_RUN_PAGE = 50;

export function useCommandCatalog() {
  return useQuery<CommandCatalog>({
    queryKey: ['command-catalog'],
    queryFn: ({ signal }) => apiRequest(`${PATH}/catalog`, { signal }),
    staleTime: Infinity,
  });
}

/** A run made for an alert, on the alert's device. */
export interface AlertCommandRun extends Pick<CommandRun, 'id' | 'commands' | 'created_at' | 'finished_at'> {
  /** Empty: Plexus ran it when the alert was raised. */
  created_by: string;
  run_host_id: number;
  status: CommandRunHost['status'];
  error: string;
}

export interface AlertCommandsInfo {
  /** What a run would send now. */
  commands: string[];
  /** Why there is none, else empty. */
  reason: string;
  runs: AlertCommandRun[];
}

const alertPath = (alertId: number) => `/monitoring/alerts/${alertId}/commands`;

/** The show commands of an alert and the runs kept with it. */
export function useAlertCommands(alertId: number) {
  return useQuery<AlertCommandsInfo>({
    queryKey: [...KEY, 'alert', alertId],
    queryFn: ({ signal }) => apiRequest(alertPath(alertId), { signal }),
    refetchInterval: (query) =>
      query.state.data?.runs.some((run) => run.status === 'running' || run.status === 'queued') ? 2_000 : false,
  });
}

/** Run them now; the argument is the credential (null: the default one). */
export function useRunAlertCommands(alertId: number) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (credentialId: number | null) =>
      apiRequest<{ id: number; status: string }>(alertPath(alertId), {
        method: 'POST',
        body: { credential_id: credentialId },
      }),
    onSuccess: () => qc.invalidateQueries({ queryKey: [...KEY, 'alert', alertId] }),
  });
}

/** Newest first. Read again every few seconds while a run is going. */
export function useCommandRuns(limit: number) {
  return useQuery<CommandRun[]>({
    queryKey: [...KEY, 'list', limit],
    queryFn: ({ signal }) => apiRequest(`${PATH}?limit=${limit}`, { signal }),
    refetchInterval: (query) => (query.state.data?.some((run) => run.status === 'running') ? 3_000 : 30_000),
    placeholderData: keepPreviousData,
  });
}

export function useCommandRun(id: number) {
  return useQuery<CommandRunDetail>({
    queryKey: [...KEY, 'run', id],
    queryFn: ({ signal }) => apiRequest(`${PATH}/${id}`, { signal }),
    refetchInterval: (query) => (query.state.data?.status === 'running' ? 2_000 : false),
  });
}

export function useCommandRunOutput(runId: number, runHostId: number) {
  return useQuery<CommandRunHostOutput>({
    queryKey: [...KEY, 'output', runId, runHostId],
    queryFn: ({ signal }) => apiRequest(`${PATH}/${runId}/hosts/${runHostId}`, { signal }),
  });
}

export function useCompareCommandRuns(baseId: number, otherId: number) {
  return useQuery<CommandRunComparison>({
    queryKey: [...KEY, 'compare', baseId, otherId],
    queryFn: ({ signal }) => apiRequest(`${PATH}/${baseId}/compare/${otherId}`, { signal }),
  });
}

export function useCompareCommandRunHost(baseId: number, otherId: number, hostId: number) {
  return useQuery<CommandRunHostComparison>({
    queryKey: [...KEY, 'compare', baseId, otherId, hostId],
    queryFn: ({ signal }) => apiRequest(`${PATH}/${baseId}/compare/${otherId}/hosts/${hostId}`, { signal }),
  });
}

export function useStartCommandRun() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: CommandRunBody) =>
      apiRequest<{ id: number; status: string; hosts: number; skipped: number }>(PATH, { method: 'POST', body }),
    onSuccess: () => qc.invalidateQueries({ queryKey: KEY }),
  });
}
