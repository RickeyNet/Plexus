// SNMP definition catalogue, original YAML, and read-only draft previews.
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { apiRequest } from './client';

export interface DeviceDefinition {
  key: string;
  title: string;
  source: 'custom' | 'builtin';
  revision: number;
  enabled: boolean;
  updated_at: string | null;
  based_on_revision: number | null;
  builtin_revision: number | null;
  problem: string | null;
  types: string[];
  active_types: string[];
  replaced_by: Record<string, string>;
  same_match: string[];
}

export interface DefinitionHost {
  id: number;
  hostname: string;
  ip_address: string;
  device_type: string | null;
}

export interface DefinitionPreview {
  matched: boolean;
  reason: string;
  identity: Record<string, { value: string; oid: string } | null>;
  cpu_percent: number | null;
  memory: { memory_percent?: number; memory_used_mb?: number; memory_total_mb?: number } | null;
  uptime_seconds: number | null;
  tables: Record<string, { index: string; kind: string; name: string; status: string; class: string }[] | null>;
  poll_only_readers: string[];
  readings: { metric: string; raw_counter: boolean; values: [string, number | null, string | null][] }[];
}

const base = '/device-definitions';
const queryKey = ['device-definitions'] as const;

export function useDeviceDefinitions() {
  return useQuery({
    queryKey,
    queryFn: ({ signal }) => apiRequest<{ definitions: DeviceDefinition[]; hosts: DefinitionHost[] }>(base, { signal }),
  });
}

export function definitionPath(row: DeviceDefinition) {
  return `${base}/${row.source}/${encodeURIComponent(row.key)}`;
}

export function useDefinitionText(row: DeviceDefinition) {
  return useQuery({
    queryKey: [...queryKey, row.source, row.key, row.updated_at, row.revision],
    queryFn: ({ signal }) => apiRequest<string>(definitionPath(row), { signal }),
  });
}

export function useDefinitionDiff(row: DeviceDefinition) {
  return useQuery({
    queryKey: [...queryKey, 'diff', row.key, row.updated_at, row.builtin_revision],
    queryFn: ({ signal }) => apiRequest<{ diff: string }>(`${base}/compare/${row.key}`, { signal }),
  });
}

type Change =
  | { action: 'save'; row?: DeviceDefinition; body: string }
  | { action: 'toggle' | 'delete'; row: DeviceDefinition };

export function useChangeDefinition() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (change: Change) => {
      const row = change.row;
      if (change.action === 'save') {
        return row?.source === 'custom'
          ? apiRequest(`${base}/${row.key}`, { method: 'PUT', body: { body: change.body, updated_at: row.updated_at } })
          : apiRequest(base, { method: 'POST', body: { body: change.body } });
      }
      const { key, updated_at, enabled } = change.row;
      return change.action === 'delete'
        ? apiRequest(`${base}/${key}?updated_at=${encodeURIComponent(updated_at ?? '')}`, { method: 'DELETE' })
        : apiRequest(`${base}/${key}/enabled`, { method: 'POST', body: { enabled: !enabled, updated_at } });
    },
    onSettled: () => client.invalidateQueries({ queryKey }),
  });
}

export function useTestDefinition() {
  return useMutation({
    mutationFn: (body: { body: string; host_id: number }) =>
      apiRequest<DefinitionPreview>(`${base}/test`, { method: 'POST', body }),
  });
}

/** A device's limited SNMP walk with its private values replaced; nothing is stored or sent. */
export interface SupportFile {
  file_name: string;
  /** The whole file, exactly as it is saved. */
  content: string;
  rows: number;
  /** The device stopped answering or a limit was reached: part of the walk is missing. */
  incomplete: boolean;
  /** How many different values were replaced, by what they are ("addresses", "names"...). */
  replaced: Record<string, number>;
}

export function useMakeSupportFile() {
  return useMutation({
    mutationFn: (hostId: number) =>
      apiRequest<SupportFile>(`${base}/support-file`, { method: 'POST', body: { host_id: hostId } }),
  });
}
