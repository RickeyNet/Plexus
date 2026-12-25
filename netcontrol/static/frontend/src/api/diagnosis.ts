/**
 * Diagnosis runbooks: API types and hooks for /api/diagnosis/runbooks
 * (reads: jobs; create and save: jobs.write).
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { apiRequest } from './client';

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
