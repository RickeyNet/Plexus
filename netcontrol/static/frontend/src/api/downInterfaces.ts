// The down interfaces of every device and the choices set on many of them
// (netcontrol/down_interfaces.py, GET/POST /api/monitoring/interfaces/down).

import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { apiRequest, queryString } from './client';

export const DOWN_INTERFACES_PAGE_SIZE = 50;

export type DownInterfaceKind = 'network' | 'end_device' | 'unclassified' | 'critical';
export type DownInterfaceAction = 'never' | 'rules' | 'critical';

export interface DownInterface {
  host_id: number;
  hostname: string;
  group_name: string | null;
  if_name: string;
  alias: string;
  kind: DownInterfaceKind;
  /** The last known neighbor's name, or ''. */
  neighbor: string;
  never_monitored: boolean;
  /** Flagged critical by a user (not only through its neighbor link). */
  flagged: boolean;
  /** When it went down; null when not known. */
  since: string | null;
  /** Whether the caller may change its device. */
  writable: boolean;
}

export interface DownInterfaceFilters {
  group_id: number | null;
  q: string;
  kind: DownInterfaceKind | null;
  /** Only those the interface down alert scope counts. */
  counted: boolean;
  show: 'monitored' | 'never';
}

export interface DownInterfaceTarget {
  host_id: number;
  if_name: string;
}

interface ChoiceState {
  monitored: boolean | null;
  flags: string[];
}

export interface DownInterfaceUndo extends DownInterfaceTarget {
  before: ChoiceState;
  after: ChoiceState;
}

/** `always` is offered by a device's Interfaces tab only. */
export type DownInterfaceChoice = { action: DownInterfaceAction | 'always' } & (
  | { interfaces: DownInterfaceTarget[] }
  | { all_matching: DownInterfaceFilters & { expected: number } }
);

export function downInterfacesPath(filters: DownInterfaceFilters, offset: number): string {
  return `/monitoring/interfaces/down${queryString({
    ...filters,
    counted: filters.counted || null,
    limit: DOWN_INTERFACES_PAGE_SIZE,
    offset,
  })}`;
}

export function useDownInterfaces(filters: DownInterfaceFilters, offset: number) {
  return useQuery<{ interfaces: DownInterface[]; total: number }>({
    queryKey: ['down-interfaces', filters, offset],
    queryFn: ({ signal }) => apiRequest(downInterfacesPath(filters, offset), { signal }),
    refetchInterval: 60_000,
    placeholderData: keepPreviousData,
  });
}

function useChanged() {
  const client = useQueryClient();
  return () => {
    for (const key of ['down-interfaces', 'interface-choices', 'critical-interfaces']) {
      void client.invalidateQueries({ queryKey: [key] });
    }
  };
}

export function useSetDownInterfaces() {
  const changed = useChanged();
  return useMutation<{ changed: number; skipped: number; undo: DownInterfaceUndo[] }, Error, DownInterfaceChoice>({
    mutationFn: (body) => apiRequest('/monitoring/interfaces/down/choice', { method: 'POST', body }),
    onSettled: changed,
  });
}

export function useUndoDownInterfaces() {
  const changed = useChanged();
  return useMutation<{ restored: number; left: number }, Error, DownInterfaceUndo[]>({
    mutationFn: (changes) => apiRequest('/monitoring/interfaces/down/undo', { method: 'POST', body: { changes } }),
    onSettled: changed,
  });
}
