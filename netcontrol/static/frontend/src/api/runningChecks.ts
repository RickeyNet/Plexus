import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect } from 'react';

import { apiRequest } from './client';

/** What a running state check reads (`netcontrol/running_checks.py` `READS`). */
export type RunningCheckRead = 'command' | 'neighbors' | 'gateway' | 'route' | 'metric';
export type RunningCheckSeverity = 'info' | 'warning' | 'critical';

/** The settings of a reading: only the ones of its kind are there. */
export interface RunningCheckParams {
  command?: string;
  pattern?: string;
  regex?: boolean;
  protocol?: string;
  virtual_ip?: string;
  prefix?: string;
  vrf?: string;
  next_hop?: string;
  metric?: string;
}

export interface RunningCheckBody {
  name: string;
  description: string;
  enabled: boolean;
  /** Scope: one device, or an inventory group (both null: every device). */
  host_id: number | null;
  group_id: number | null;
  read: RunningCheckRead;
  params: RunningCheckParams;
  operator: string;
  expected: number;
  severity: RunningCheckSeverity;
  /** 0: not on a schedule, only on `on_alerts`. */
  interval_seconds: number;
  /** Alert metrics, alert types or alert rule names that start it. */
  on_alerts: string[];
}

/** `GET /api/monitoring/running-checks`: a check with the counts of the devices the user may read. */
export interface RunningCheck extends RunningCheckBody {
  id: number;
  /** The metric of the alerts it raises (`running_check_<id>`). */
  alert_metric: string;
  running: boolean;
  passing?: number;
  failing?: number;
  unread?: number;
  last_run_at: string | null;
  last_checked_at?: string | null;
}

/** The newest result of a check on one device. */
export interface RunningCheckResult {
  host_id: number;
  hostname: string;
  ip_address: string;
  device_type: string;
  status: 'pass' | 'fail' | 'unread';
  value: number | null;
  detail: string;
  run_on: 'schedule' | 'manual' | 'alert';
  checked_at: string;
  status_since: string;
}

const PATH = '/monitoring/running-checks';
const KEY = ['running-checks'];
/** While a run is going on its results arrive one device at a time. */
const RUNNING_REFETCH_MS = 2000;
const IDLE_REFETCH_MS = 30_000;

/** Every query of monitoring alerts (`api/monitoring.ts`): runs and edits raise and resolve them. */
const ALERTS_KEY = ['monitoring-alerts'];

export function useRunningChecks() {
  const qc = useQueryClient();
  const query = useQuery<RunningCheck[]>({
    queryKey: KEY,
    queryFn: ({ signal }) => apiRequest(PATH, { signal }),
    refetchInterval: (q) => (q.state.data?.some((c) => c.running) ? RUNNING_REFETCH_MS : IDLE_REFETCH_MS),
  });
  // New results came in: the open alert counts beside them changed too.
  const results = query.data?.map((c) => `${c.id}:${c.running}:${c.last_checked_at}`).join();
  useEffect(() => {
    if (results) void qc.invalidateQueries({ queryKey: ALERTS_KEY });
  }, [qc, results]);
  return query;
}

/** The results of one check (null: not asked). */
export function useRunningCheckResults(checkId: number | null) {
  return useQuery<{ check: RunningCheck; results: RunningCheckResult[] }>({
    queryKey: [...KEY, 'results', checkId],
    queryFn: ({ signal }) => apiRequest(`${PATH}/${checkId}/results`, { signal }),
    enabled: checkId != null,
    refetchInterval: (q) => (q.state.data?.check.running ? RUNNING_REFETCH_MS : IDLE_REFETCH_MS),
  });
}

function useCheckMutation<Data, Vars>(mutationFn: (vars: Vars) => Promise<Data>) {
  const qc = useQueryClient();
  return useMutation<Data, Error, Vars>({
    mutationFn,
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: KEY });
      void qc.invalidateQueries({ queryKey: ALERTS_KEY });
    },
  });
}

export function useCreateRunningCheck() {
  return useCheckMutation((body: RunningCheckBody) => apiRequest<RunningCheck>(PATH, { method: 'POST', body }));
}

export function useUpdateRunningCheck() {
  return useCheckMutation(({ id, data }: { id: number; data: Partial<RunningCheckBody> }) =>
    apiRequest<RunningCheck>(`${PATH}/${id}`, { method: 'PUT', body: data }),
  );
}

export function useDeleteRunningCheck() {
  return useCheckMutation((id: number) => apiRequest<{ ok: boolean }>(`${PATH}/${id}`, { method: 'DELETE' }));
}

export function useRunRunningCheck() {
  return useCheckMutation((id: number) => apiRequest<{ ok: boolean }>(`${PATH}/${id}/run`, { method: 'POST' }));
}
