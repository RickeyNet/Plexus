/**
 * Jobs API - playbooks, jobs, templates, credentials, secret variables.
 *
 * Mirrors legacy api.js. Job output streaming is handled inline by the
 * Jobs page via a WebSocket on /ws/jobs/<id>; only REST is exposed here.
 */
import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import type { DialogApi } from '@/components/DialogProvider-context';
import type { ExternalReferenceBody, ReferencedRow } from '@/lib/secretsProviders';
import type { Tone } from '@/lib/severity';

import { apiRequest } from './client';
import { detailRequest } from './customData';
import type { GitOwnership } from './gitSources';

// ── Types ──────────────────────────────────────────────────────────────────

export type PlaybookType = 'python' | 'ansible';

/** A typed run-dialog input (netcontrol/job_inputs.py). */
export type JobInputType =
  | 'string'
  | 'text'
  | 'integer'
  | 'boolean'
  | 'choice'
  | 'multichoice'
  | 'list'
  | 'ip'
  | 'cidr'
  | 'host'
  | 'group'
  | 'secret';

export interface JobInputField {
  name: string;
  type: JobInputType;
  label: string;
  help?: string;
  required?: boolean;
  default?: string | number | boolean | string[] | null;
  choices?: string[];
  /** Integer value, string/text length, or multichoice/list item count. */
  min?: number;
  max?: number;
  /** String and text only; must match the whole value. */
  regex?: string;
}

export interface JobPermissionRule {
  roles: string[];
  /** Access group ids. */
  groups: number[];
}

/** Who may run the job, and who may commit (run it live). Empty rule = anyone with `jobs`. */
export interface JobPermissions {
  run: JobPermissionRule;
  commit: JobPermissionRule;
}

export interface Playbook extends GitOwnership {
  ansible_environment_id?: number | null;
  id: number;
  name: string;
  filename: string;
  description?: string | null;
  tags?: string[] | string | null;
  content?: string;
  type?: PlaybookType;
  parameters_schema?: JobInputField[];
  /** The effective typed input schema (stored on the task, else declared in code). */
  input_schema?: JobInputField[];
  input_schema_source?: 'stored' | 'code' | 'none';
  /** False: the task cannot preview, so it only runs with commit. */
  supports_dry_run?: boolean;
  permissions?: JobPermissions;
  /** Whether the signed-in user may run / commit this task. */
  can_run?: boolean;
  can_commit?: boolean;
  /** Jobs from this task wait in `pending_approval` until approved. */
  approval_required?: boolean;
  created_at?: string | null;
  updated_at?: string | null;
}

export interface PlaybookCreate {
  ansible_environment_id?: number;
  name: string;
  filename: string;
  description?: string;
  tags?: string[];
  content: string;
  type?: PlaybookType;
  input_schema?: JobInputField[];
  /** Admin only. */
  permissions?: JobPermissions;
  /** Admin only to change. */
  approval_required?: boolean;
}

export interface PlaybookUpdate {
  ansible_environment_id?: number;
  name?: string;
  filename?: string;
  description?: string;
  tags?: string[];
  content?: string;
  type?: PlaybookType;
  input_schema?: JobInputField[];
  /** Admin only. */
  permissions?: JobPermissions;
  /** Admin only to change. */
  approval_required?: boolean;
}

export type JobStatus =
  | 'pending_approval'
  | 'queued'
  | 'running'
  | 'success'
  /** Some devices finished and some failed. */
  | 'partial'
  | 'failed'
  | 'cancelled'
  | 'denied'
  | string;

/** `not_required` for a task without approval; else the decision so far. */
export type JobApprovalStatus = 'not_required' | 'pending' | 'approved' | 'denied';

export interface Job {
  host_ids?: string | null;
  ad_hoc_ips?: string | null;
  assigned_pollers?: boolean;
  credential_id?: number;
  template_id?: number;
  remote_plan?: string | null;
  cancelled_at?: string | null;
  attempts?: { host_id: number; state: string; issued_at?: number | null }[];
  ansible_environment_id?: number | null;
  ansible_environment_name?: string | null;
  ansible_environment_version?: number | null;
  id: number;
  playbook_id?: number;
  playbook_name?: string;
  group_name?: string;
  /** The dynamic group the job targets (its hosts are resolved when it starts). */
  dynamic_group_id?: number | null;
  dynamic_group_name?: string | null;
  status: JobStatus;
  dry_run?: boolean;
  priority?: number;
  depends_on?: string | null;
  started_at?: string | null;
  queued_at?: string | null;
  completed_at?: string | null;
  launched_by?: string | null;
  /** The validated inputs as JSON text; secret inputs are `{{secret.NAME}}` references. */
  parameters?: string | null;
  approval_status?: JobApprovalStatus | null;
  /** Who approved or denied the job, when, and why. */
  approved_by?: string | null;
  approved_at?: string | null;
  approval_comment?: string | null;
  finished_at?: string | null;
  /** Devices the job finished on and failed on (set when it ends). */
  hosts_ok?: number | null;
  hosts_failed?: number | null;
  /** The saved job it was launched from; null once that saved job is deleted. */
  saved_job_id?: number | null;
}

export type RunFrom = 'auto' | 'central' | 'assigned';

export interface JobLaunchBody {
  run_from?: RunFrom;
  playbook_id: number;
  ansible_environment_id?: number;
  inventory_group_id?: number;
  credential_id?: number;
  template_id?: number;
  /** True runs live; omitted or false is a dry run. */
  commit?: boolean;
  /** Legacy; `commit` wins when both are sent. */
  dry_run?: boolean;
  host_ids?: number[];
  /** A dynamic group: its hosts are resolved when the job starts (instead of `host_ids`). */
  dynamic_group_id?: number;
  priority?: number;
  depends_on?: number[];
  ad_hoc_ips?: string[];
  /** Values for the task's typed inputs. A bad value answers 422 with `detail.fields`. */
  inputs?: Record<string, unknown>;
  /** Legacy name for `inputs`. */
  parameters?: Record<string, unknown>;
}

export interface JobLaunchResult {
  job_id: number;
  /** `pending_approval` when the task needs approval, else `queued`. */
  status?: JobStatus;
}

export interface JobDecisionResult {
  ok: boolean;
  job_id: number;
  status: JobStatus;
  approval_status: JobApprovalStatus;
}

export interface JobEvent {
  id?: number;
  job_id?: number;
  level: string;
  message: string;
  host?: string | null;
  timestamp: string;
}

export interface JobQueueChip {
  id: number;
  playbook_name?: string;
  status: JobStatus;
  priority?: number;
}

export interface JobQueueData {
  running: number;
  queued: number;
  max_concurrent: number;
  jobs: JobQueueChip[];
}

export interface ConfigTemplate extends GitOwnership {
  id: number;
  name: string;
  description?: string;
  content: string;
  // Empty = generic body (applied to any vendor).  A Netmiko
  // device_type string (e.g. "paloalto_panos") makes this a
  // vendor-specific variant of the same name; at job run time the
  // body matching each host's platform is resolved automatically.
  device_type?: string;
  created_at?: string | null;
  updated_at?: string | null;
}

export interface TemplatePayload {
  name: string;
  content: string;
  description?: string;
  device_type?: string;
}

/** `ext_*`: the external secrets provider reference, when the value is not
 *  stored in Plexus (docs/secrets-providers.md). */
export interface Credential extends ReferencedRow {
  id: number;
  name: string;
  username: string;
  created_at?: string | null;
}

export interface SecretVariable extends ReferencedRow {
  id: number;
  name: string;
  description?: string | null;
  created_by?: string | null;
  created_at?: string | null;
  /** Whose jobs may have the secret resolved; empty rule = every user who may run the job. */
  usable_by?: JobPermissionRule;
}

export interface CredentialPayload {
  name: string;
  username: string;
  password?: string;
  secret?: string;
  external?: ExternalReferenceBody;
}

export interface SecretVariablePayload {
  name: string;
  value?: string;
  description?: string;
  external?: ExternalReferenceBody;
  usable_by?: JobPermissionRule;
}

// ── Playbooks ──────────────────────────────────────────────────────────────

export function usePlaybooks() {
  return useQuery<Playbook[]>({
    queryKey: ['playbooks'],
    queryFn: ({ signal }) => apiRequest<Playbook[]>('/playbooks', { signal }),
  });
}

export function usePlaybook(id: number | null) {
  return useQuery<Playbook>({
    queryKey: ['playbook', id],
    queryFn: ({ signal }) => apiRequest<Playbook>(`/playbooks/${id}`, { signal }),
    enabled: id != null,
  });
}

export function useCreatePlaybook() {
  const qc = useQueryClient();
  return useMutation({
    // detailRequest: a bad input schema answers 422 with per-field messages.
    mutationFn: (body: PlaybookCreate) =>
      detailRequest<Playbook>('/playbooks', { method: 'POST', body }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['playbooks'] }),
  });
}

export function useUpdatePlaybook() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, data }: { id: number; data: PlaybookUpdate }) =>
      detailRequest<Playbook>(`/playbooks/${id}`, { method: 'PUT', body: data }),
    onSuccess: (_d, vars) => {
      qc.invalidateQueries({ queryKey: ['playbooks'] });
      qc.invalidateQueries({ queryKey: ['playbook', vars.id] });
    },
  });
}

export function useDeletePlaybook() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: number) =>
      apiRequest<{ ok: boolean }>(`/playbooks/${id}`, { method: 'DELETE' }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['playbooks'] }),
  });
}

// ── Jobs ───────────────────────────────────────────────────────────────────

/** The most jobs GET /api/jobs returns in one call (the route's `limit` ceiling). */
export const JOB_LIST_MAX = 200;

export function useJobs(limit = 100) {
  return useQuery<Job[]>({
    queryKey: ['jobs', limit],
    queryFn: ({ signal }) => apiRequest<Job[]>(`/jobs?limit=${limit}`, { signal }),
    refetchInterval: 30_000,
    // Keep the list on screen while a larger page loads.
    placeholderData: keepPreviousData,
  });
}

export function useJob(id: number | null) {
  return useQuery<Job>({
    queryKey: ['job', id],
    queryFn: ({ signal }) => apiRequest<Job>(`/jobs/${id}`, { signal }),
    enabled: id != null,
  });
}

export function useJobEvents(id: number | null) {
  return useQuery<JobEvent[]>({
    queryKey: ['job-events', id],
    queryFn: ({ signal }) => apiRequest<JobEvent[]>(`/jobs/${id}/events`, { signal }),
    enabled: id != null,
  });
}

export function useJobQueue() {
  return useQuery<JobQueueData>({
    queryKey: ['job-queue'],
    queryFn: ({ signal }) => apiRequest<JobQueueData>('/jobs/queue', { signal }),
    refetchInterval: 15_000,
  });
}

export interface RemotePlan {
  run_from?: RunFrom;
  commit?: boolean;
  task: string;
  template: string | null;
  environment?: { id: number; name: string; version: number };
  credential: string;
  targets: { id: number; hostname: string; ip_address: string; port: number | null; site: string; unknown_job?: number }[];
}

export function describeRemotePlan(plan: RemotePlan) {
  const selection = plan.environment
    ? `Ansible environment: ${plan.environment.name} · version ${plan.environment.version}`
    : plan.template;
  return `${plan.task}${selection ? ` · ${selection}` : ''} · Sign in with ${plan.credential}\n` +
    plan.targets.map((h) => `${h.site}: ` + (h.id == null ? h.ip_address :
      `#${h.id} ${h.hostname} (${h.ip_address}${h.port == null ? '' : `, port ${h.port}`})`) +
      (h.unknown_job ? ` — outcome unknown for job #${h.unknown_job}` : '')).join('\n');
}

export function previewRemoteJob(body: JobLaunchBody) {
  return detailRequest<{ confirmation: string; plan: RemotePlan }>('/jobs/remote/preview', { method: 'POST', body });
}

export async function reviewRemoteJob(body: JobLaunchBody, confirm: DialogApi['confirm'], uncertain = false) {
  return confirmJobDestinations(await previewRemoteJob(body), body.commit ?? body.dry_run === false, confirm, uncertain);
}

export async function confirmJobDestinations(
  { plan, confirmation }: { plan: RemotePlan; confirmation: string }, commit: boolean,
  confirm: DialogApi['confirm'], uncertain = false,
) {
  const inspected = uncertain || plan.targets.some((h) => h.unknown_job);
  if (inspected && !await confirm({
    title: 'Check the devices before retrying',
    message: `A previous job may already have made changes. Have you inspected the affected devices?\n${describeRemotePlan(plan)}`,
    confirmLabel: 'I checked the devices',
  })) return null;
  const ok = await confirm({
    title: commit ? 'Commit changes on these devices?' : 'Dry run on these devices?',
    message: `Each site below receives your SSH login, even in a dry run.\n${describeRemotePlan(plan)}`,
    confirmLabel: commit ? 'Send login and commit' : 'Send login and dry run',
  });
  return ok ? { confirmation, inspected } : null;
}

export function useLaunchJob() {
  const qc = useQueryClient();
  return useMutation({
    // detailRequest: invalid inputs answer 422 with per-field messages.
    mutationFn: ({ confirmation, inspected, ...body }: JobLaunchBody & { confirmation?: string; inspected?: boolean }) =>
      confirmation
        ? detailRequest<JobLaunchResult>('/jobs/remote/launch', { method: 'POST', body: { launch: body, confirmation, inspected } })
        : detailRequest<JobLaunchResult>('/jobs/launch', { method: 'POST', body }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['jobs'] });
      qc.invalidateQueries({ queryKey: ['job-queue'] });
    },
  });
}

export function useCancelJob() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: number) =>
      apiRequest<{ ok: boolean }>(`/jobs/${id}/cancel`, { method: 'POST' }),
    // Invalidate the single-job queries too, not just the lists: an open
    // JobOutputModal reads ['job', id] and would otherwise keep showing the
    // job as running (with the Cancel button still live) after it's cancelled.
    onSuccess: (_data, id) => {
      qc.invalidateQueries({ queryKey: ['jobs'] });
      qc.invalidateQueries({ queryKey: ['job-queue'] });
      qc.invalidateQueries({ queryKey: ['job', id] });
      qc.invalidateQueries({ queryKey: ['job-events', id] });
    },
  });
}

export function useRetryJob() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: number) =>
      apiRequest<JobLaunchResult>(`/jobs/${id}/retry`, { method: 'POST' }),
    onSuccess: (_data, id) => {
      qc.invalidateQueries({ queryKey: ['jobs'] });
      qc.invalidateQueries({ queryKey: ['job-queue'] });
      qc.invalidateQueries({ queryKey: ['job', id] });
      qc.invalidateQueries({ queryKey: ['job-events', id] });
    },
  });
}

export function useRerunJobLive() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: number) =>
      apiRequest<JobLaunchResult>(`/jobs/${id}/rerun`, { method: 'POST' }),
    onSuccess: (_data, id) => {
      qc.invalidateQueries({ queryKey: ['jobs'] });
      qc.invalidateQueries({ queryKey: ['job-queue'] });
      qc.invalidateQueries({ queryKey: ['job', id] });
      qc.invalidateQueries({ queryKey: ['job-events', id] });
    },
  });
}

// ── Approvals ──────────────────────────────────────────────────────────────

/** Jobs awaiting approval the caller may decide (needs `jobs.approve`; never their own). */
export function useJobApprovals(enabled = true) {
  return useQuery<Job[]>({
    queryKey: ['job-approvals'],
    queryFn: ({ signal }) => apiRequest<Job[]>('/jobs/approvals', { signal }),
    refetchInterval: 30_000,
    enabled,
  });
}

function useJobDecision(action: 'approve' | 'deny') {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, comment }: { id: number; comment?: string }) =>
      apiRequest<JobDecisionResult>(`/jobs/${id}/${action}`, {
        method: 'POST',
        body: { comment: comment ?? '' },
      }),
    onSuccess: (_data, vars) => {
      qc.invalidateQueries({ queryKey: ['job-approvals'] });
      qc.invalidateQueries({ queryKey: ['jobs'] });
      qc.invalidateQueries({ queryKey: ['job-queue'] });
      qc.invalidateQueries({ queryKey: ['job', vars.id] });
      qc.invalidateQueries({ queryKey: ['job-events', vars.id] });
    },
  });
}

/** Approve a job awaiting approval: it is queued and runs as usual. */
export function useApproveJob() {
  return useJobDecision('approve');
}

/** Deny a job awaiting approval: it ends in `denied` and never runs. */
export function useDenyJob() {
  return useJobDecision('deny');
}

// ── Templates ──────────────────────────────────────────────────────────────

export function useTemplates() {
  return useQuery<ConfigTemplate[]>({
    queryKey: ['config-templates'],
    queryFn: ({ signal }) => apiRequest<ConfigTemplate[]>('/templates', { signal }),
  });
}

export function useTemplate(id: number | null) {
  return useQuery<ConfigTemplate>({
    queryKey: ['config-template', id],
    queryFn: ({ signal }) => apiRequest<ConfigTemplate>(`/templates/${id}`, { signal }),
    enabled: id != null,
  });
}

export function useCreateTemplate() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: TemplatePayload) =>
      apiRequest<ConfigTemplate>('/templates', { method: 'POST', body }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['config-templates'] }),
  });
}

export function useUpdateTemplate() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, data }: { id: number; data: TemplatePayload }) =>
      apiRequest<ConfigTemplate>(`/templates/${id}`, { method: 'PUT', body: data }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['config-templates'] }),
  });
}

export function useDeleteTemplate() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: number) =>
      apiRequest<{ ok: boolean }>(`/templates/${id}`, { method: 'DELETE' }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['config-templates'] }),
  });
}

// ── Credentials ────────────────────────────────────────────────────────────

export function useJobCredentials() {
  return useQuery<Credential[]>({
    queryKey: ['credentials'],
    queryFn: ({ signal }) => apiRequest<Credential[]>('/credentials', { signal }),
  });
}

export function useCreateCredential() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: CredentialPayload) => apiRequest<Credential>('/credentials', { method: 'POST', body }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['credentials'] }),
  });
}

export function useUpdateCredential() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, data }: { id: number; data: Partial<CredentialPayload> }) =>
      apiRequest<Credential>(`/credentials/${id}`, { method: 'PUT', body: data }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['credentials'] }),
  });
}

export function useDeleteCredential() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: number) =>
      apiRequest<{ ok: boolean }>(`/credentials/${id}`, { method: 'DELETE' }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['credentials'] }),
  });
}

/**
 * What deleting a credential does to a record that uses it: `blocks` the
 * delete (a job that is not finished), the record is `deleted` with it, kept
 * but `cleared` of it, or kept pointing at it so it `breaks`.
 */
export type CredentialUsageEffect = 'blocks' | 'deleted' | 'cleared' | 'breaks';

/** One kind of record that uses a credential (`GET /credentials/{id}/usage`). */
export interface CredentialUsage {
  kind: string;
  label: string;
  /** Exact number of records of this kind. */
  count: number;
  effect: CredentialUsageEffect;
  /** Up to ten records the caller may read, by name. */
  items: { id: number; name: string }[];
  /** Listed records outside the caller's access: counted, not named. */
  hidden: number;
}

/** Where a credential is used; `service` for a service credential (admins). */
export function useCredentialUsage(id: number | null, service = false) {
  return useQuery<CredentialUsage[]>({
    queryKey: ['credential-usage', service ? 'service' : 'user', id],
    queryFn: ({ signal }) =>
      apiRequest<CredentialUsage[]>(`/credentials/${service ? 'service/' : ''}${id}/usage`, { signal }),
    enabled: id != null,
    // Asked again each time the delete dialog opens: usage changes as jobs run.
    gcTime: 0,
  });
}

// ── Secret Variables ───────────────────────────────────────────────────────

/** `enabled` false skips the request (the list is admin only). */
export function useSecretVariables(enabled = true) {
  return useQuery<SecretVariable[]>({
    queryKey: ['secret-variables'],
    queryFn: ({ signal }) => apiRequest<SecretVariable[]>('/secret-variables', { signal }),
    enabled,
  });
}

export function useCreateSecretVariable() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: SecretVariablePayload) =>
      apiRequest<SecretVariable>('/secret-variables', { method: 'POST', body }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['secret-variables'] }),
  });
}

export function useUpdateSecretVariable() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, data }: { id: number; data: Omit<Partial<SecretVariablePayload>, 'name'> }) =>
      apiRequest<SecretVariable>(`/secret-variables/${id}`, { method: 'PUT', body: data }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['secret-variables'] }),
  });
}

export function useDeleteSecretVariable() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: number) =>
      apiRequest<{ ok: boolean }>(`/secret-variables/${id}`, { method: 'DELETE' }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['secret-variables'] }),
  });
}

// ── Constants ──────────────────────────────────────────────────────────────

export const JOB_PRIORITY_LABELS: Record<number, string> = {
  0: 'Low',
  1: 'Below Normal',
  2: 'Normal',
  3: 'High',
  4: 'Critical',
};

export const JOB_PRIORITY_TONES: Record<number, Tone> = {
  0: 'neutral',
  1: 'neutral',
  2: 'primary',
  3: 'warning',
  4: 'danger',
};
