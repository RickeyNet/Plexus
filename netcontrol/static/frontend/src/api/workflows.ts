/**
 * Workflows API: saved jobs and approvals run as steps, joined by links that
 * say what follows a success, a failure or either (`/api/workflows`, feature
 * `jobs`; `jobs.write` for changes, `jobs.approve` for approval decisions).
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { detailRequest } from './customData';
import type { JobInputField, RemotePlan, RunFrom } from './jobs';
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
  run_from?: RunFrom;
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
  run_from?: RunFrom;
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
  /** Omit to keep or inherit the current channels; send [] to clear them. */
  notify_channel_ids?: string[];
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

export type WorkflowRunState = 'running' | 'held' | 'cancelling' | 'success' | 'failed' | 'cancelled';
export type WorkflowStepState =
  | 'waiting'
  | 'awaiting_approval'
  | 'queued'
  | 'blocked'
  | 'interrupted'
  | 'success'
  | 'failed'
  | 'skipped'
  | 'cancelled';
/** What the starter or an admin may choose on a held step. */
export type WorkflowStepChoice = 'retry' | 'failed' | 'succeeded';

/** A run as the list answers it. */
export interface WorkflowRun {
  id: number;
  /** Null once the workflow was deleted; the run keeps its name. */
  workflow_id: number | null;
  workflow_name: string;
  workflow_version: number;
  exclusive: boolean;
  state: WorkflowRunState;
  /** `cancelled`, `job_cancelled`, `time_limit` or empty. */
  reason: string;
  /** Sent back with every action: the server refuses one made from an older view. */
  state_rev: number;
  started_by: string;
  /** '' by hand, 'schedule' or 'chat'. */
  started_via?: string;
  started_at: string | null;
  deadline_utc: string | null;
  finished_at: string | null;
  cancelled_by: string;
  can_cancel: boolean;
}

export interface WorkflowRunStep {
  key: string;
  name: string;
  kind: 'job' | 'approval';
  state: WorkflowStepState;
  reason: string;
  /** Why a held step is held, in words. */
  reason_text: string;
  attempt: number;
  saved_job_name: string;
  commit: boolean;
  job_id: number | null;
  job_status: string;
  hosts_ok: number;
  hosts_failed: number;
  hosts_skipped: number;
  host_count: number;
  outputs: Record<string, unknown>;
  deadline_utc: string | null;
  started_at: string | null;
  finished_at: string | null;
  decided_by: string;
  decided_at: string | null;
  comment: string;
  note: string;
  /** The viewer may approve or deny this step now. */
  can_decide: boolean;
  choices: WorkflowStepChoice[];
  /** The viewer may run the failed run again from this step. */
  can_rerun: boolean;
}

/** One run with its steps, in the order of the run's own copy of the workflow. */
export interface WorkflowRunDetail extends WorkflowRun {
  inputs: Record<string, unknown>;
  graph: Partial<WorkflowGraph>;
  steps: WorkflowRunStep[];
}

/** One waiting step the signed-in approver may decide, including its outgoing links. */
export interface WorkflowApproval extends Pick<WorkflowRun, 'workflow_name' | 'started_by' | 'state_rev' | 'deadline_utc'> {
  run_id: number;
  step: string;
  step_name: string;
  note: string;
  waiting_since: string | null;
  host_count: number;
  follows: { step: string; name: string; on: WorkflowLinkOn }[];
}

export type WorkflowRunAction =
  | { kind: 'cancel' }
  | { kind: 'resolve'; step: string; choice: WorkflowStepChoice }
  | { kind: 'approve' | 'deny'; step: string; comment: string }
  | { kind: 'rerun'; step: string };

/** True while a run can still change: its page reloads until this is false. */
export function runHasNotEnded(run: Pick<WorkflowRun, 'state'> | undefined): boolean {
  return run != null && (run.state === 'running' || run.state === 'held' || run.state === 'cancelling');
}

/** How often the page of a run that has not ended asks for it again. */
export const RUN_REFETCH_MS = 3000;
/** How often the list of runs is read again while one of them has not ended. */
export const RUN_LIST_REFETCH_MS = 10000;

// ── Hooks ──────────────────────────────────────────────────────────────────

const KEYS = {
  all: ['workflows'] as const,
  detail: (id: number | null) => ['workflows', id] as const,
  runs: ['workflow-runs'] as const,
  approvals: ['workflow-runs', 'approvals'] as const,
  run: (id: number | null) => ['workflow-runs', id] as const,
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

// ── Runs ───────────────────────────────────────────────────────────────────

export interface WorkflowStartBody {
  confirmation?: string;
  /** The version the starter was shown: a 409 says it changed since. */
  version: number;
  inputs?: Record<string, unknown>;
  /** Required when a step commits changes to devices. */
  commit_confirmed?: boolean;
  /** For every step; left out, each step uses the one its saved job remembers for the starter. */
  credential_id?: number;
}

export function previewWorkflow(id: number, body: WorkflowStartBody) {
  return detailRequest<{ plans: Record<string, RemotePlan>; confirmation: string }>(
    `/workflows/${id}/preview`, { method: 'POST', body },
  );
}

/** Start a run by hand, as the signed-in user. A refusal stores nothing. */
export function useStartWorkflow() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, body }: { id: number; body: WorkflowStartBody }) =>
      detailRequest<WorkflowRunDetail>(`/workflows/${id}/start`, { method: 'POST', body }),
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: KEYS.runs });
      void qc.invalidateQueries({ queryKey: KEYS.all });
      void qc.invalidateQueries({ queryKey: ['jobs'] });
    },
  });
}

/** The runs the signed-in user may see, newest first. Runs that ended stay as long as jobs do. */
export function useWorkflowRuns() {
  return useQuery<WorkflowRun[]>({
    queryKey: KEYS.runs,
    queryFn: ({ signal }) => detailRequest<WorkflowRun[]>('/workflow-runs', { signal }),
    refetchInterval: (query) => ((query.state.data ?? []).some(runHasNotEnded) ? RUN_LIST_REFETCH_MS : false),
  });
}

/** Nearest deadline first. A new request can arrive even when the list is empty. */
export function useWorkflowApprovals() {
  return useQuery({
    queryKey: KEYS.approvals,
    queryFn: ({ signal }) => detailRequest<WorkflowApproval[]>('/workflow-runs/approvals', { signal }),
    refetchInterval: RUN_LIST_REFETCH_MS,
    staleTime: 0,
    gcTime: 0,
  });
}

/**
 * One run with its steps, read again every few seconds until it has ended.
 * A run that could not be read is not asked for again on its own.
 */
export function useWorkflowRun(id: number | null) {
  return useQuery<WorkflowRunDetail>({
    queryKey: KEYS.run(id),
    queryFn: ({ signal }) => detailRequest<WorkflowRunDetail>(`/workflow-runs/${id}`, { signal }),
    enabled: id != null,
    staleTime: 0,
    refetchInterval: (query) => (runHasNotEnded(query.state.data) ? RUN_REFETCH_MS : false),
  });
}

function runActionRequest(runId: number, stateRev: number, action: WorkflowRunAction): { path: string; body: Record<string, unknown> } {
  const base = `/workflow-runs/${runId}`;
  const step = 'step' in action ? `${base}/steps/${encodeURIComponent(action.step)}` : base;
  switch (action.kind) {
    case 'cancel':
      return { path: `${base}/cancel`, body: { state_rev: stateRev } };
    case 'resolve':
      return { path: `${step}/resolve`, body: { state_rev: stateRev, choice: action.choice } };
    case 'rerun':
      return { path: `${step}/rerun`, body: { state_rev: stateRev } };
    default:
      return { path: `${step}/${action.kind}`, body: { state_rev: stateRev, comment: action.comment } };
  }
}

/**
 * Cancel a run, choose on a held step, approve or deny an approval step, or
 * run a failed run again from a failed step. Each sends the `state_rev` the
 * page showed; a 409 means the run moved on, and the run is read again
 * either way.
 */
export function useWorkflowRunAction(runId: number) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ stateRev, action }: { stateRev: number; action: WorkflowRunAction }) => {
      const { path, body } = runActionRequest(runId, stateRev, action);
      return detailRequest<WorkflowRunDetail>(path, { method: 'POST', body });
    },
    onSuccess: (run, { action }) => {
      qc.setQueryData(KEYS.run(runId), run);
      if (action.kind === 'approve' || action.kind === 'deny') {
        // The next step may itself queue a job that needs approval.
        void qc.invalidateQueries({ queryKey: ['job-approvals'] });
      }
    },
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: ['jobs'] });
      // Keep the decision busy until the list reflects this answer or a competing one.
      return qc.invalidateQueries({ queryKey: KEYS.runs });
    },
  });
}
