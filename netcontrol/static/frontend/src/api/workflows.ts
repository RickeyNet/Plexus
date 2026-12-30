/**
 * Workflows API: saved jobs and approvals run as steps, joined by links that
 * say what follows a success, a failure or either (`/api/workflows`, feature
 * `jobs`; `jobs.write` for everything but reading).
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { detailRequest } from './customData';
import type { JobInputField } from './jobs';
import type { SavedJobVisibility } from './savedJobs';

// ── Types ──────────────────────────────────────────────────────────────────

export type WorkflowLinkOn = 'success' | 'failure' | 'always';
export type WorkflowNeeds = 'any' | 'all';

/** Where a step's task input gets its value: a workflow input or an earlier step's output. */
export type WorkflowBinding =
  | { from: 'input'; name: string }
  | { from: 'step'; step: string; output: string };

interface WorkflowStepBase {
  key: string;
  name: string;
  needs: WorkflowNeeds;
}

export interface WorkflowJobStep extends WorkflowStepBase {
  kind: 'job';
  saved_job_id: number | null;
  inputs?: Record<string, WorkflowBinding>;
  partial_ok?: boolean;
  /** Run only on the devices an earlier step finished (`ok`) or failed on. */
  devices?: { step: string; list: 'ok' | 'failed' };
}

export interface WorkflowApprovalStep extends WorkflowStepBase {
  kind: 'approval';
  timeout_minutes?: number;
  access_group_ids?: number[];
  note?: string;
}

export type WorkflowStep = WorkflowJobStep | WorkflowApprovalStep;

export interface WorkflowLink {
  from: string;
  to: string;
  on: WorkflowLinkOn;
}

export interface WorkflowGraph {
  format: number;
  steps: WorkflowStep[];
  links: WorkflowLink[];
}

/** A finding of the server's checks; `step` is null when it is about no one step. */
export interface WorkflowFinding {
  step: string | null;
  code: string;
  message: string;
}

/** What the signed-in user may see of a job step's saved job. */
export interface WorkflowSavedJob {
  id: number;
  name: string;
  playbook_name: string;
  target_name: string;
  commit: boolean;
  version: number;
  /** The values its task hands to later steps, name to type. */
  outputs: Record<string, string>;
  my_credential: { id: number; name: string } | null;
}

export interface Workflow {
  id: number;
  name: string;
  description: string;
  owner_name: string;
  visibility: SavedJobVisibility;
  graph: Partial<WorkflowGraph>;
  inputs_schema: JobInputField[] | null;
  /** One run at a time. */
  exclusive: boolean;
  max_run_minutes: number;
  notify_channel_ids: string[] | null;
  /** Goes up by one on every saved change; sent back with an edit. */
  version: number;
  created_at?: string | null;
  updated_at?: string | null;
  updated_by?: string | null;
  last_started_at?: string | null;
  can_edit: boolean;
  can_start: boolean;
  /** What stops the signed-in user from starting it, per step. */
  problems: WorkflowFinding[];
  /** By step key; null for a saved job the user cannot use. */
  saved_jobs: Record<string, WorkflowSavedJob | null>;
  /** Only for someone who may edit it. */
  access_group_ids?: number[];
}

export interface WorkflowCheckBody {
  graph: WorkflowGraph;
  inputs_schema: JobInputField[];
}

export interface WorkflowCheckResult {
  valid: boolean;
  /** Errors of the workflow's inputs, keyed `inputs_schema.<index>.<attr>`. */
  fields: Record<string, string>;
  errors: WorkflowFinding[];
  warnings: WorkflowFinding[];
}

export interface WorkflowFields extends WorkflowCheckBody {
  name: string;
  description: string;
  exclusive: boolean;
  max_run_minutes: number;
  visibility: SavedJobVisibility;
  access_group_ids: number[];
}

export interface WorkflowCreateBody extends Partial<WorkflowFields> {
  /** A workflow to copy: every field the request does not send is that workflow's. */
  from_workflow_id?: number;
}

export interface WorkflowUpdateBody extends WorkflowFields {
  version: number;
}

// ── Hooks ──────────────────────────────────────────────────────────────────

const KEYS = {
  all: ['workflows'] as const,
  detail: (id: number | null) => ['workflows', id] as const,
};

/** The workflows the signed-in user may see. */
export function useWorkflows() {
  return useQuery<Workflow[]>({
    queryKey: KEYS.all,
    queryFn: ({ signal }) => detailRequest<Workflow[]>('/workflows', { signal }),
  });
}

export function useWorkflow(id: number | null) {
  return useQuery<Workflow>({
    queryKey: KEYS.detail(id),
    queryFn: ({ signal }) => detailRequest<Workflow>(`/workflows/${id}`, { signal }),
    enabled: id != null,
    // The editor must start from the workflow as it is now.
    staleTime: 0,
    gcTime: 0,
  });
}

/** Checks steps, links and inputs for the signed-in user. Stores nothing. */
export function useValidateWorkflow() {
  return useMutation({
    mutationFn: (body: WorkflowCheckBody) =>
      detailRequest<WorkflowCheckResult>('/workflows/validate', { method: 'POST', body }),
  });
}

/** Create from fields, or copy a workflow (`from_workflow_id`). */
export function useCreateWorkflow() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: WorkflowCreateBody) =>
      detailRequest<{ id: number; version: number }>('/workflows', { method: 'POST', body }),
    onSuccess: () => qc.invalidateQueries({ queryKey: KEYS.all }),
  });
}

/** Edit (owner or admin). A 409 means someone changed it since `version` was read. */
export function useUpdateWorkflow() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, body }: { id: number; body: WorkflowUpdateBody }) =>
      detailRequest<{ id: number; version: number }>(`/workflows/${id}`, { method: 'PUT', body }),
    onSettled: () => qc.invalidateQueries({ queryKey: KEYS.all }),
  });
}

/** Delete (owner or admin). Runs already started go on. */
export function useDeleteWorkflow() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: number) => detailRequest<unknown>(`/workflows/${id}`, { method: 'DELETE' }),
    onSuccess: () => qc.invalidateQueries({ queryKey: KEYS.all }),
  });
}
