/** Job schedules: the values the form holds, how a rule is sent, and how a rule, a state and a run read. */
import type {
  JobSchedule,
  JobScheduleRun,
  ScheduleLastRun,
  ScheduleRule,
  ScheduleRuleKind,
  ScheduleStart,
} from '@/api/jobSchedules';
import type { SavedJob } from '@/api/savedJobs';
import { statusLabel, statusTone, type Tone } from '@/lib/severity';

import { openFieldCount } from './savedJobs';

export const SCHEDULE_PATH = '/job-schedules';

/** The page of one schedule. */
export function schedulePath(id: number): string {
  return `${SCHEDULE_PATH}/${id}`;
}

/** The schedule a path names (`/job-schedules/12`), else null. */
export function scheduleIdFromPath(pathname: string): number | null {
  const match = /^\/job-schedules\/(\d+)\/?$/i.exec(pathname);
  return match ? Number(match[1]) : null;
}

/** Whether the schedule starts a workflow and not a saved job. */
export function startsWorkflow(schedule: JobSchedule): boolean {
  return schedule.target_kind === 'workflow';
}

/** What a schedule starts, in words: its saved job or its workflow, or that it was deleted. */
export function scheduleTargetText(schedule: JobSchedule): string {
  if (startsWorkflow(schedule)) {
    return schedule.workflow_id == null ? 'Workflow deleted' : `Workflow ${schedule.workflow_name ?? ''}`.trim();
  }
  return schedule.saved_job_name || 'Saved job deleted';
}

/** Where a job opens: Assignments, with its window. */
export function jobPath(jobId: number): string {
  return `/jobs?job=${jobId}`;
}

/** The job a `?job=` link names, else null. */
export function jobIdFromSearch(search: string): number | null {
  const id = Number(new URLSearchParams(search).get('job'));
  return Number.isInteger(id) && id > 0 ? id : null;
}

// ── The rule ───────────────────────────────────────────────────────────────

export const RULE_KIND_LABELS: Record<ScheduleRuleKind, string> = {
  once: 'Once',
  hourly: 'Every hour',
  daily: 'Every day',
  weekly: 'Every week',
  monthly: 'Every month',
  cron: 'Cron expression',
};

export const RULE_KINDS = Object.keys(RULE_KIND_LABELS) as ScheduleRuleKind[];

/** Sunday first, as the server numbers them (0 to 6). */
export const WEEKDAYS = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'];

/** What the form holds; every kind keeps its own fields while another is chosen. */
export interface RuleState {
  kind: ScheduleRuleKind;
  date: string;
  time: string;
  minute: string;
  weekdays: Set<number>;
  day: string;
  expression: string;
}

export function ruleStateOf(rule?: ScheduleRule | null): RuleState {
  return {
    kind: rule?.kind ?? 'daily',
    date: rule?.date ?? '',
    time: rule?.time ?? '09:00',
    minute: rule?.minute != null ? String(rule.minute) : '0',
    weekdays: new Set(rule?.weekdays ?? []),
    day: rule?.day != null ? String(rule.day) : '1',
    expression: rule?.expression ?? '',
  };
}

/** The rule as it is sent: only the keys its kind takes (any other is refused). */
export function rulePayload(state: RuleState): ScheduleRule {
  switch (state.kind) {
    case 'once':
      return { kind: 'once', date: state.date, time: state.time };
    case 'hourly':
      return { kind: 'hourly', minute: Number(state.minute) };
    case 'daily':
      return { kind: 'daily', time: state.time };
    case 'weekly':
      return { kind: 'weekly', weekdays: Array.from(state.weekdays).sort((a, b) => a - b), time: state.time };
    case 'monthly':
      return { kind: 'monthly', day: Number(state.day), time: state.time };
    default:
      return { kind: 'cron', expression: state.expression.trim() };
  }
}

const TIME_RE = /^([01]\d|2[0-3]):[0-5]\d$/;

function wholeIn(text: string, low: number, high: number): boolean {
  const n = Number(text);
  return text.trim() !== '' && Number.isInteger(n) && n >= low && n <= high;
}

/** One message per rule key the server would refuse; empty when the rule can be sent. */
export function ruleErrors(state: RuleState): Record<string, string> {
  const errors: Record<string, string> = {};
  const timed = state.kind !== 'hourly' && state.kind !== 'cron';
  if (timed && !TIME_RE.test(state.time)) errors.time = 'Enter a time, as HH:MM';
  if (state.kind === 'once' && !/^\d{4}-\d{2}-\d{2}$/.test(state.date)) errors.date = 'Choose a date';
  if (state.kind === 'hourly' && !wholeIn(state.minute, 0, 59)) errors.minute = 'Enter the minute of the hour, from 0 to 59';
  if (state.kind === 'weekly' && state.weekdays.size === 0) errors.weekdays = 'Tick at least one weekday';
  if (state.kind === 'monthly' && !wholeIn(state.day, 1, 31)) errors.day = 'Enter the day of the month, from 1 to 31';
  if (state.kind === 'cron' && !state.expression.trim()) errors.expression = 'Enter a cron expression of five fields';
  return errors;
}

function ordinal(n: number): string {
  const tens = n % 100;
  if (tens >= 11 && tens <= 13) return `${n}th`;
  return `${n}${['th', 'st', 'nd', 'rd'][n % 10] ?? 'th'}`;
}

/** A rule in words: "Every week on Monday and Thursday at 06:30". */
export function ruleText(rule: ScheduleRule | null | undefined): string {
  if (!rule) return 'No repeat rule';
  switch (rule.kind) {
    case 'once':
      return `Once on ${rule.date ?? '?'} at ${rule.time ?? '?'}`;
    case 'hourly':
      return `Every hour at minute ${rule.minute ?? '?'}`;
    case 'daily':
      return `Every day at ${rule.time ?? '?'}`;
    case 'weekly': {
      const days = (rule.weekdays ?? []).map((d) => WEEKDAYS[d] ?? `day ${d}`);
      const list = days.length > 1 ? `${days.slice(0, -1).join(', ')} and ${days[days.length - 1]}` : days[0] ?? '?';
      return `Every week on ${list} at ${rule.time ?? '?'}`;
    }
    case 'monthly':
      return `Every month on the ${rule.day != null ? ordinal(rule.day) : '?'} at ${rule.time ?? '?'}`;
    case 'cron':
      return `Cron ${rule.expression ?? ''}`.trim();
    default:
      return 'Unknown repeat rule';
  }
}

/** A start as the schedule's own clock shows it: "2027-03-01 09:15 (-05:00)". */
export function startText(start: Pick<ScheduleStart, 'local' | 'offset'>): string {
  const local = start.local.replace('T', ' ');
  return start.offset ? `${local} (${start.offset})` : local;
}

// ── State and results ──────────────────────────────────────────────────────

const PAUSE_REASONS: Record<string, string> = {
  paused_by_creator: 'Paused by its owner',
  paused_by_admin: 'Paused by an admin',
  once_done: 'Its one start has passed',
};

/** Why a paused schedule is paused, in words; '' when it is not paused or no reason is stored. */
export function pauseReasonText(schedule: Pick<JobSchedule, 'state' | 'reason'>): string {
  if (schedule.state !== 'paused' || !schedule.reason) return '';
  return PAUSE_REASONS[schedule.reason] ?? 'Paused: it needs its owner\u2019s attention';
}

/** True when a paused schedule was stopped by Plexus, not by a person, and its owner must review it. */
export function needsAttention(schedule: Pick<JobSchedule, 'state' | 'reason' | 'problems'>): boolean {
  if (schedule.problems.length > 0) return true;
  return schedule.state === 'paused' && !!schedule.reason && !(schedule.reason in PAUSE_REASONS);
}

export function stateBadge(schedule: Pick<JobSchedule, 'state'>): { label: string; tone: Tone } {
  if (schedule.state === 'enabled') return { label: 'On', tone: 'success' };
  if (schedule.state === 'paused') return { label: 'Paused', tone: 'warning' };
  return { label: 'Deleted', tone: 'neutral' };
}

const OUTCOME_LABELS: Record<string, string> = {
  missed: 'Missed',
  skipped: 'Skipped',
  refused: 'Could not start',
};

/**
 * What became of a start, in a word and a tone: its job's status when a job
 * was made, else that it was missed, skipped or could not start.
 */
export function runResult(run: Pick<JobScheduleRun | ScheduleLastRun, 'outcome' | 'job_status' | 'reason'>): {
  label: string;
  tone: Tone;
} {
  if (run.outcome === 'started') {
    // The job was made, then cancelled because it did not start in time.
    if (run.reason === 'start_deadline_passed') return { label: 'Could not start', tone: 'danger' };
    if (!run.job_status) return { label: 'Started', tone: 'info' };
    return { label: statusLabel(run.job_status), tone: statusTone(run.job_status) };
  }
  return {
    label: OUTCOME_LABELS[run.outcome] ?? statusLabel(run.outcome),
    tone: run.outcome === 'refused' ? 'danger' : 'warning',
  };
}

// ── Which saved job can be scheduled ───────────────────────────────────────

/** Why a saved job cannot be scheduled as it is, else null (the server checks the same). */
export function scheduleRefusal(job: Pick<SavedJob, 'prompt' | 'ad_hoc_ips' | 'problems'>): string | null {
  if (openFieldCount(job) > 0) return 'It asks for a field at launch, and nobody is there when a schedule runs';
  if ((job.ad_hoc_ips?.length ?? 0) > 0) return 'It runs on addresses outside the inventory';
  if (job.problems.length > 0) return job.problems.map((p) => p.message).join('. ');
  return null;
}
