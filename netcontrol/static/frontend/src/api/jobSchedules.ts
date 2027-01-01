/**
 * Job schedules API: a saved job or a workflow run once or on a calendar,
 * as the person who made the schedule (`/api/job-schedules`, feature `jobs`; `jobs.write`
 * for everything but reading). Only its creator edits or resumes one; an
 * admin may read, pause and delete it.
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { detailRequest } from './customData';

// ── Types ──────────────────────────────────────────────────────────────────

export type ScheduleRuleKind = 'once' | 'hourly' | 'daily' | 'weekly' | 'monthly' | 'cron';

/** `kind` and the keys that kind takes. The times are local clock times in the schedule's zone. */
export interface ScheduleRule {
  kind: ScheduleRuleKind;
  /** `once`: YYYY-MM-DD. */
  date?: string;
  /** `once`, `daily`, `weekly`, `monthly`: HH:MM. */
  time?: string;
  /** `hourly`: 0 to 59. */
  minute?: number;
  /** `weekly`: 0 (Sunday) to 6 (Saturday). */
  weekdays?: number[];
  /** `monthly`: 1 to 31. */
  day?: number;
  /** `cron`: five fields. */
  expression?: string;
}

/** One start: the local clock time in the schedule's zone, its offset and the instant. */
export interface ScheduleStart {
  local: string;
  offset: string;
  utc: string;
  /** Set when the clock shows that time twice that day. */
  note?: string;
}

export interface SchedulePreview {
  time_zone: string;
  rule: ScheduleRule;
  next_runs: ScheduleStart[];
  /** Local times the clock jumps over, which do not run. */
  skipped: { local: string; reason: string }[];
}

export type ScheduleState = 'enabled' | 'paused' | 'archived';
export type ScheduleRunOutcome = 'started' | 'missed' | 'skipped' | 'refused';

/** The latest start of a schedule that came due, and what became of it. */
export interface ScheduleLastRun {
  due_utc: string;
  local: string;
  offset: string;
  outcome: ScheduleRunOutcome;
  /** A fixed code; `message` says it in words. */
  reason: string;
  message: string;
  /** The status of its job (for a workflow's schedule, the state of the whole run) now; '' when there is none. */
  job_status: string;
}

export interface JobSchedule {
  id: number;
  name: string;
  /** The person it runs as. */
  creator_name: string;
  saved_job_id: number | null;
  saved_job_name: string;
  /** The saved job's version the creator reviewed. */
  saved_job_version: number;
  /** What it starts; left out by an older server, which only knew saved jobs. */
  target_kind?: 'saved_job' | 'workflow';
  /** For a workflow's schedule; null once the workflow was deleted. */
  workflow_id?: number | null;
  workflow_name?: string;
  /** The workflow's version the creator reviewed. */
  workflow_version?: number;
  /** Whether its saved job, or a step of its workflow, commits changes to devices. */
  commit: boolean;
  time_zone: string;
  rule: ScheduleRule;
  state: ScheduleState;
  /** Why it is paused: a fixed code. */
  reason: string;
  /** Goes up by one on every saved change; sent back with an edit or a resume. */
  revision: number;
  next_due_utc: string | null;
  last_consumed_utc?: string | null;
  /** Empty unless enabled. */
  next_runs: ScheduleStart[];
  skipped: { local: string; reason: string }[];
  /** Its saved job was changed after the schedule was reviewed. */
  needs_review: boolean;
  problems: { field: string; message: string }[];
  /** Whether the signed-in user made it (and it is not deleted). */
  can_edit: boolean;
  /** Only for its creator. */
  credential: { id: number; name: string } | null;
  notify_channel_ids: string[];
  notify_on_success: boolean;
  /** In the list and for one schedule; not in the answer to a change. */
  last_run?: ScheduleLastRun | null;
  updated_at?: string | null;
  updated_by?: string | null;
}

/** One start that came due: a job, or the reason there is none. */
export interface JobScheduleRun {
  id: number;
  due_utc: string;
  local: string;
  offset: string;
  decided_at: string;
  /** Earlier starts that passed unseen and were given up with this one. */
  missed_from_utc: string | null;
  missed_to_utc: string | null;
  deadline_utc: string | null;
  outcome: ScheduleRunOutcome;
  reason: string;
  message: string;
  /** Null when no job was made, or the signed-in user may not see it. */
  job_id: number | null;
  /** The run a workflow's schedule started; null likewise. */
  workflow_run_id?: number | null;
  job_status: string;
  closed_at: string | null;
}

export interface ScheduleChannel {
  id: string;
  name: string;
  type: string;
  enabled: boolean;
}

export interface ScheduleFieldsBody {
  name: string;
  /** The version reviewed: of the saved job, or of the workflow for a workflow's schedule. */
  saved_job_version?: number;
  workflow_version?: number;
  credential_id: number;
  time_zone: string;
  rule: ScheduleRule;
  /** Needed when the saved job commits changes. */
  confirm_commit?: boolean;
  notify_channel_ids?: string[];
  notify_on_success?: boolean;
}

export interface ScheduleCreateBody extends ScheduleFieldsBody {
  /** Exactly one of the two. */
  saved_job_id?: number;
  workflow_id?: number;
}

export interface ScheduleUpdateBody extends ScheduleFieldsBody {
  revision: number;
}

export interface ScheduleResumeBody {
  revision: number;
  saved_job_version?: number;
  workflow_version?: number;
  confirm_commit?: boolean;
}

// ── Hooks ──────────────────────────────────────────────────────────────────

const KEYS = {
  all: ['job-schedules'] as const,
  detail: (id: number | null) => ['job-schedules', 'one', id] as const,
  runs: (id: number | null) => ['job-schedules', 'runs', id] as const,
  channels: ['job-schedules', 'channels'] as const,
};

// A start comes due without anyone here acting: keep the next run and the
// last result current while the page is open.
const REFRESH_MS = 30_000;

/** The signed-in user's schedules; for an admin, everyone's. */
export function useJobSchedules() {
  return useQuery<JobSchedule[]>({
    queryKey: KEYS.all,
    queryFn: ({ signal }) => detailRequest<JobSchedule[]>('/job-schedules', { signal }),
    refetchInterval: REFRESH_MS,
  });
}

export function useJobSchedule(id: number | null) {
  return useQuery<JobSchedule>({
    queryKey: KEYS.detail(id),
    queryFn: ({ signal }) => detailRequest<JobSchedule>(`/job-schedules/${id}`, { signal }),
    enabled: id != null,
    refetchInterval: REFRESH_MS,
  });
}

/** Its history, latest start first: the starts without a job too. */
export function useJobScheduleRuns(id: number | null) {
  return useQuery<JobScheduleRun[]>({
    queryKey: KEYS.runs(id),
    queryFn: ({ signal }) => detailRequest<JobScheduleRun[]>(`/job-schedules/${id}/runs`, { signal }),
    enabled: id != null,
    refetchInterval: REFRESH_MS,
  });
}

/** The notification channels a schedule may name: id, name and type only. */
export function useScheduleChannels(enabled = true) {
  return useQuery<ScheduleChannel[]>({
    queryKey: KEYS.channels,
    queryFn: ({ signal }) => detailRequest<ScheduleChannel[]>('/job-schedules/notification-channels', { signal }),
    enabled,
  });
}

/** When a rule would run. Stores nothing; a 422 names the bad fields. */
export function usePreviewJobSchedule() {
  return useMutation({
    mutationFn: (body: { time_zone: string; rule: ScheduleRule }) =>
      detailRequest<SchedulePreview>('/job-schedules/preview', { method: 'POST', body }),
  });
}

/** Schedule a saved job. A 422 names the bad fields, a 409 a saved job that changed. */
export function useCreateJobSchedule() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: ScheduleCreateBody) => detailRequest<JobSchedule>('/job-schedules', { method: 'POST', body }),
    onSuccess: () => qc.invalidateQueries({ queryKey: KEYS.all }),
  });
}

/** Edit (its creator). A 409 means it changed since `revision` was read. */
export function useUpdateJobSchedule() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, body }: { id: number; body: ScheduleUpdateBody }) =>
      detailRequest<JobSchedule>(`/job-schedules/${id}`, { method: 'PUT', body }),
    // Also after a refusal: the list then shows what changed.
    onSettled: () => qc.invalidateQueries({ queryKey: KEYS.all }),
  });
}

/** Pause (its creator or an admin). */
export function usePauseJobSchedule() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: number) => detailRequest<JobSchedule>(`/job-schedules/${id}/pause`, { method: 'POST' }),
    onSettled: () => qc.invalidateQueries({ queryKey: KEYS.all }),
  });
}

/** Resume (its creator), after the same checks as saving it. */
export function useResumeJobSchedule() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, body }: { id: number; body: ScheduleResumeBody }) =>
      detailRequest<JobSchedule>(`/job-schedules/${id}/resume`, { method: 'POST', body }),
    onSettled: () => qc.invalidateQueries({ queryKey: KEYS.all }),
  });
}

/** Delete (its creator or an admin). Jobs it already started are untouched. */
export function useDeleteJobSchedule() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: number) => detailRequest<{ ok: boolean }>(`/job-schedules/${id}`, { method: 'DELETE' }),
    onSettled: () => qc.invalidateQueries({ queryKey: KEYS.all }),
  });
}
