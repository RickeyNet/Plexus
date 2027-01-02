/**
 * Saved jobs API: a job launch kept under a name and launched again in one
 * step (`/api/saved-jobs`, feature `jobs`; `jobs.write` for sharing choices
 * and writes). A saved job holds no credential: every launch uses one of the
 * launcher's own.
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import type { AccessGroupName } from '@/lib/accessGroups';

import { detailRequest } from './customData';
import type { JobInputField, JobLaunchResult, RemotePlan, RunFrom } from './jobs';

// ── Types ──────────────────────────────────────────────────────────────────

export type SavedJobVisibility = 'private' | 'groups' | 'everyone';

/** The fields a launcher may change. Everything else is fixed by the saved job. */
export interface SavedJobPrompt {
  targets: boolean;
  template: boolean;
  priority: boolean;
  /** Names of the task inputs that are asked for at launch. */
  inputs: string[];
}

/** One of an inventory group, a host list or a dynamic group; ad-hoc addresses may be added to any. */
export interface SavedJobTargets {
  inventory_group_id?: number | null;
  host_ids?: number[] | null;
  dynamic_group_id?: number | null;
  ad_hoc_ips?: string[] | null;
}

/** What stops a saved job from being launched as stored; an edit clears it. */
export interface SavedJobProblem {
  /** `playbook_id`, `template_id`, `targets` or the name of a task input. */
  field: string;
  message: string;
}

export interface SavedJob {
  run_from?: RunFrom;
  supports_sites?: boolean;
  ansible_environment_id?: number | null;
  id: number;
  name: string;
  description: string;
  owner_name: string;
  visibility: SavedJobVisibility;
  playbook_id: number | null;
  playbook_name: string;
  inventory_group_id: number | null;
  dynamic_group_id: number | null;
  /** The name of the stored inventory group or dynamic group. */
  target_name: string;
  host_ids: number[] | null;
  ad_hoc_ips: string[] | null;
  template_id: number | null;
  template_name: string;
  /** The stored inputs as a launch sends them: a host or group as its id, a secret as its name. */
  parameters: Record<string, unknown> | null;
  priority: number;
  /** The mode a launch uses unless the launcher picks the other one. */
  commit: boolean;
  prompt: SavedJobPrompt | null;
  /** Goes up by one on every saved change; sent back with an edit or a launch. */
  version: number;
  created_at?: string | null;
  updated_at?: string | null;
  updated_by?: string | null;
  last_launched_at?: string | null;
  /** Whether the signed-in user is its owner or an admin. */
  can_edit: boolean;
  problems: SavedJobProblem[];
  /** The signed-in user's own remembered credential, never another user's. */
  my_credential: { id: number; name: string } | null;
  /** Only for someone who may edit it. */
  access_group_ids?: number[];
}

/** One saved job with its task's input schema, for the form and the launch dialog. */
export interface SavedJobDetail extends SavedJob {
  input_schema: JobInputField[];
}

export interface SavedJobFields extends SavedJobTargets {
  run_from?: RunFrom;
  ansible_environment_id?: number | null;
  name: string;
  description?: string;
  playbook_id?: number | null;
  template_id?: number | null;
  inputs?: Record<string, unknown>;
  priority?: number;
  commit?: boolean;
  prompt?: SavedJobPrompt;
  visibility?: SavedJobVisibility;
  access_group_ids?: number[];
}

export interface SavedJobCreateBody extends SavedJobFields {
  /** A job to copy: every field the request does not send is the job's. */
  from_job_id?: number;
  /** The creator's own credential, remembered for their launches. */
  credential_id?: number;
}

export interface SavedJobUpdateBody extends SavedJobFields {
  version: number;
}

export interface SavedJobLaunchBody {
  run_from?: RunFrom;
  confirmation?: string;
  inspected?: boolean;
  version: number;
  commit?: boolean;
  credential_id?: number;
  remember_credential?: boolean;
  /** Only when the saved job leaves the targets open. */
  targets?: SavedJobTargets;
  /** Only when it leaves the instruction set open; `null` is none. */
  template_id?: number | null;
  /** Only when it leaves the priority open. */
  priority?: number;
  /** Only the inputs it leaves open; `null` clears a stored value. */
  inputs?: Record<string, unknown>;
}

export interface SavedJobLaunchResult extends JobLaunchResult {
  saved_job_id: number;
}

// ── Hooks ──────────────────────────────────────────────────────────────────

const KEYS = {
  all: ['saved-jobs'] as const,
  sharingGroups: ['saved-jobs', 'sharing-groups'] as const,
  detail: (id: number | null) => ['saved-jobs', id] as const,
};

/** Only the ids and names a Jobs editor can choose when sharing a saved job. */
export function useSavedJobSharingGroups() {
  return useQuery({
    queryKey: KEYS.sharingGroups,
    queryFn: ({ signal }) => detailRequest<AccessGroupName[]>('/saved-jobs/sharing-groups', { signal }),
    staleTime: 0,
    gcTime: 0,
  });
}

/** The saved jobs the signed-in user may see and use. */
export function useSavedJobs(enabled = true) {
  return useQuery<SavedJob[]>({
    queryKey: KEYS.all,
    queryFn: ({ signal }) => detailRequest<SavedJob[]>('/saved-jobs', { signal }),
    enabled,
  });
}

export function useSavedJob(id: number | null) {
  return useQuery<SavedJobDetail>({
    queryKey: KEYS.detail(id),
    queryFn: ({ signal }) => detailRequest<SavedJobDetail>(`/saved-jobs/${id}`, { signal }),
    enabled: id != null,
    // A form or a launch dialog must start from the saved job as it is now.
    staleTime: 0,
    gcTime: 0,
  });
}

/** Create from fields, or from a job (`from_job_id`). A 422 names the bad fields. */
export function useCreateSavedJob() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: SavedJobCreateBody) =>
      detailRequest<{ id: number; version: number }>('/saved-jobs', { method: 'POST', body }),
    onSuccess: () => qc.invalidateQueries({ queryKey: KEYS.all }),
  });
}

/** Edit (owner or admin). A 409 means someone changed it since `version` was read. */
export function useUpdateSavedJob() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, body }: { id: number; body: SavedJobUpdateBody }) =>
      detailRequest<{ id: number; version: number }>(`/saved-jobs/${id}`, { method: 'PUT', body }),
    onSettled: () => qc.invalidateQueries({ queryKey: KEYS.all }),
  });
}

export function useDeleteSavedJob() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: number) => detailRequest<{ ok: boolean }>(`/saved-jobs/${id}`, { method: 'DELETE' }),
    onSettled: () => qc.invalidateQueries({ queryKey: KEYS.all }),
  });
}

/**
 * Launch as the signed-in user. A 422 names a missing credential or a bad
 * field, a 409 a saved job that changed or lost something it points to, a
 * 404 one that was deleted or is no longer shared.
 */
export function previewSavedJob(id: number, body: SavedJobLaunchBody) {
  return detailRequest<{ plan: RemotePlan; confirmation: string }>(`/saved-jobs/${id}/preview`, { method: 'POST', body });
}

export function useLaunchSavedJob() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, body }: { id: number; body: SavedJobLaunchBody }) =>
      detailRequest<SavedJobLaunchResult>(`/saved-jobs/${id}/launch`, { method: 'POST', body }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['jobs'] });
      qc.invalidateQueries({ queryKey: ['job-queue'] });
    },
    // Also after a refusal: the list then shows what changed or went away.
    onSettled: () => qc.invalidateQueries({ queryKey: KEYS.all }),
  });
}
