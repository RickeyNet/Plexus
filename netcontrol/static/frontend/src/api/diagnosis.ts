/**
 * Diagnosis runbooks and their runs: API types and hooks for /api/diagnosis
 * (reads: jobs; create, save, run and cancel: jobs.write).
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { parseBackendDate } from '@/lib/datetime';

import { apiRequest } from './client';
import type { FixProposal } from './fixProposals';

export type RunbookStepKind = 'show' | 'check' | 'poll' | 'ping' | 'path';

/** One step. A target is `next`, `step:N` (a later position) or `finish:CODE`. */
export interface RunbookStep {
  kind: RunbookStepKind;
  label: string;
  /** By kind: see `netcontrol/diagnosis_runbooks.py`. */
  params: Record<string, unknown>;
  on_pass: string;
  on_fail: string;
  on_not_read: string;
}

export interface RunbookBody {
  name: string;
  description: string;
  device_types: string[];
  /** Finding code to its sentence. */
  findings: Record<string, string>;
  default_finding: string;
  /** Alerts that start it: a metric, an alert type or an alert rule's name. */
  on_alerts: string[];
  steps: RunbookStep[];
}

export interface Runbook extends RunbookBody {
  id: number;
  version: number;
  built_in: boolean;
  created_by: string;
  updated_at: string;
}

const PATH = '/diagnosis/runbooks';
const KEY = ['diagnosis-runbooks'];

export function useRunbooks() {
  return useQuery<Runbook[]>({
    queryKey: KEY,
    queryFn: async ({ signal }) => (await apiRequest<{ runbooks: Runbook[] }>(PATH, { signal })).runbooks,
  });
}

/** Create (`id` null) or save a new version of a runbook. */
export function useSaveRunbook() {
  const qc = useQueryClient();
  return useMutation<Runbook, Error, { id: number | null; version?: number; body: RunbookBody }>({
    mutationFn: ({ id, version, body }) =>
      id == null
        ? apiRequest<Runbook>(PATH, { method: 'POST', body })
        : apiRequest<Runbook>(`${PATH}/${id}`, { method: 'PUT', body: { ...body, version } }),
    // Also after a refusal: it may say the runbook changed or is gone.
    onSettled: () => void qc.invalidateQueries({ queryKey: KEY }),
  });
}

/** Set only the alerts that start a runbook, a built-in one included. */
export function useSetRunbookAlerts() {
  const qc = useQueryClient();
  return useMutation<Runbook, Error, { id: number; version: number; on_alerts: string[] }>({
    mutationFn: ({ id, ...body }) => apiRequest<Runbook>(`${PATH}/${id}/on-alerts`, { method: 'PUT', body }),
    onSettled: () => void qc.invalidateQueries({ queryKey: KEY }),
  });
}

export type DiagnosisRunStatus = 'running' | 'finished' | 'cancelled' | 'interrupted' | 'skipped';

/** A run without its steps, as the list gives it. */
export interface DiagnosisRun {
  id: number;
  runbook_id: number;
  runbook_name: string;
  host_id: number;
  alert_id: number | null;
  path_test_id: number | null;
  /** Empty: Plexus started it when the alert was raised. */
  started_by: string;
  status: DiagnosisRunStatus;
  finding_code: string;
  /** The finding's sentence; empty while the run goes on. */
  finding_text: string;
  created_at: string;
  finished_at: string | null;
}

export interface DiagnosisRunStep {
  position: number;
  kind: RunbookStepKind;
  label: string;
  /** Empty: not ended yet. */
  result: '' | 'pass' | 'fail' | 'not_read' | 'skipped';
  summary: string;
  /** Where the output of a `show` step is kept. */
  command_run_id: number | null;
  command_run_host_id: number | null;
  /** The stored run of `path_test_id` that a `path` step read. */
  path_run_id: number | null;
  started_at: string | null;
}

export interface DiagnosisRunDetail extends DiagnosisRun {
  steps: DiagnosisRunStep[];
  fix_proposal?: FixProposal;
}

export interface DiagnosisStart {
  runbook_id: number;
  host_id: number;
  alert_id?: number;
  path_test_id?: number;
  credential_id?: number;
}

/** `joined`: the runbook was already going on on this device. */
export type DiagnosisStarted = DiagnosisRunDetail & { joined: boolean };

const RUNS = '/diagnosis/runs';
const RUNS_KEY = ['diagnosis-runs'];
const LIVE_MS = 2_000;
// Someone else may start a run on this device while the page is open.
const IDLE_MS = 15_000;

/** The runs on one device, newest first. */
export function useDiagnosisRuns(hostId: number) {
  return useQuery<DiagnosisRun[]>({
    queryKey: [...RUNS_KEY, 'host', hostId],
    queryFn: async ({ signal }) =>
      (await apiRequest<{ runs: DiagnosisRun[] }>(`${RUNS}?host_id=${hostId}`, { signal })).runs,
    refetchInterval: (query) => (query.state.data?.some((r) => r.status === 'running') ? LIVE_MS : IDLE_MS),
  });
}

/** The runs of one alert, newest first (none asked without one). */
export function useAlertDiagnosisRuns(alertId: number | undefined) {
  return useQuery<DiagnosisRun[]>({
    queryKey: [...RUNS_KEY, 'alert', alertId],
    queryFn: async ({ signal }) =>
      (await apiRequest<{ runs: DiagnosisRun[] }>(`${RUNS}?alert_id=${alertId}`, { signal })).runs,
    enabled: alertId != null,
    refetchInterval: (query) => (query.state.data?.some((r) => r.status === 'running') ? LIVE_MS : IDLE_MS),
  });
}

/** Keep a finished finding's proposal current while it can still appear or be withdrawn. */
export function useDiagnosisRun(id: number | null) {
  return useQuery<DiagnosisRunDetail>({
    queryKey: [...RUNS_KEY, 'run', id],
    queryFn: ({ signal }) => apiRequest(`${RUNS}/${id}`, { signal }),
    enabled: id != null,
    refetchInterval: (query) => {
      const run = query.state.data;
      if (run?.status === 'running') return LIVE_MS;
      if (run?.status !== 'finished') return false;
      const finished = parseBackendDate(run.finished_at)?.getTime() ?? 0;
      return run.fix_proposal || Date.now() - finished < 15 * 60_000 ? IDLE_MS : false;
    },
  });
}

export function useStartDiagnosis() {
  const qc = useQueryClient();
  return useMutation<DiagnosisStarted, Error, DiagnosisStart>({
    mutationFn: (body) => apiRequest(RUNS, { method: 'POST', body }),
    onSuccess: (run) => qc.setQueryData([...RUNS_KEY, 'run', run.id], run),
    onSettled: () => void qc.invalidateQueries({ queryKey: RUNS_KEY }),
  });
}

export function useCancelDiagnosis() {
  const qc = useQueryClient();
  return useMutation<DiagnosisRunDetail, Error, number>({
    mutationFn: (id) => apiRequest(`${RUNS}/${id}/cancel`, { method: 'POST' }),
    // Also after a refusal: it says the run has already ended.
    onSettled: () => void qc.invalidateQueries({ queryKey: RUNS_KEY }),
  });
}
