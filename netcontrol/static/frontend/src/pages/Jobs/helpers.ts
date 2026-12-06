import type { InventoryGroupFull } from '@/api/inventory';
import { JOB_PRIORITY_LABELS, JOB_PRIORITY_TONES, type Job, type JobQueueData } from '@/api/jobs';
import { toDate } from '@/lib/datetime';
import { type Tone } from '@/lib/severity';

export function priorityLabel(p?: number): string {
  if (p == null) return 'Normal';
  return JOB_PRIORITY_LABELS[p] ?? 'Normal';
}

export function priorityTone(p?: number): Tone {
  if (p == null) return 'neutral';
  return JOB_PRIORITY_TONES[p] ?? 'neutral';
}

/** Statuses of a job that has not finished: awaiting approval, queued or running. */
const UNFINISHED_JOB_STATUSES = new Set(['pending_approval', 'queued', 'running']);
/**
 * Statuses a job can be retried from (a denied one asks for approval again;
 * a partial one runs on all its devices again).
 */
const RETRYABLE_JOB_STATUSES = new Set(['failed', 'partial', 'cancelled', 'denied']);

/** Whether a job can still be cancelled (it has not finished). */
export function isJobCancellable(status?: string | null): boolean {
  return UNFINISHED_JOB_STATUSES.has(status ?? '');
}

/** Whether a job has finished (success, partial, failure, cancelled or denied). */
export function isJobFinished(status?: string | null): boolean {
  return Boolean(status) && !UNFINISHED_JOB_STATUSES.has(status ?? '');
}

export function isJobRetryable(status?: string | null): boolean {
  return RETRYABLE_JOB_STATUSES.has(status ?? '');
}

/**
 * A finished job's device counts for its list row, when a device failed:
 * `3 finished, 1 failed`. Empty otherwise: the status says the rest.
 */
export function jobDeviceCounts(job: Pick<Job, 'hosts_ok' | 'hosts_failed'>): string {
  const failed = job.hosts_failed ?? 0;
  return failed > 0 ? `${job.hosts_ok ?? 0} finished, ${failed} failed` : '';
}

/** What a job targets, for its list row: its dynamic group, else its inventory group. */
export function jobTargetLabel(job: Pick<Job, 'dynamic_group_name' | 'group_name'>): string {
  return job.dynamic_group_name ? `Dynamic group: ${job.dynamic_group_name}` : `Group: ${job.group_name || 'Unknown'}`;
}

/** One log line streamed on `/ws/jobs/{id}`. */
export interface JobStreamLine {
  level?: string;
  message: string;
  host?: string;
  timestamp?: string;
}

/** What a `/ws/jobs/{id}` frame (as parseSocketMessage returns it) means to the job window. */
export type JobStreamFrame =
  | { kind: 'line'; line: JobStreamLine }
  | { kind: 'status'; status: string }
  | { kind: 'complete'; status: string }
  | { kind: 'ignore' };

/**
 * Sorts one job socket frame. Only a frame without a `type` is a log line;
 * `job_status` carries the job's current status, `job_complete` its final
 * one, and `ping` or any other typed frame is dropped, so a keep-alive or a
 * newer frame type never prints a blank line.
 */
export function classifyJobFrame(msg: Record<string, unknown>): JobStreamFrame {
  const str = (v: unknown) => (typeof v === 'string' ? v : undefined);
  if (msg.type === undefined) {
    return {
      kind: 'line',
      line: {
        level: str(msg.level) || 'info',
        message: str(msg.message) ?? '',
        host: str(msg.host),
        timestamp: str(msg.timestamp),
      },
    };
  }
  if (msg.type === 'job_complete') return { kind: 'complete', status: str(msg.status) || 'completed' };
  if (msg.type === 'job_status') {
    const status = str(msg.status);
    return status ? { kind: 'status', status } : { kind: 'ignore' };
  }
  return { kind: 'ignore' };
}

/** How far an unfinished job has got; a finished one is past all of them. */
const JOB_STAGE: Record<string, number> = { pending_approval: 0, queued: 1, running: 2 };

/**
 * The job window's status: the final one from `job_complete`, else whichever
 * of the socket's last `job_status` and the fetched job is further along, so a
 * stale value from either side never moves the badge backwards.
 */
export function jobWindowStatus(
  completeStatus: string | null,
  streamStatus: string | null,
  fetchedStatus: string | null | undefined,
): string {
  if (completeStatus) return completeStatus;
  if (!streamStatus) return fetchedStatus || '';
  if (!fetchedStatus) return streamStatus;
  const stage = (s: string) => JOB_STAGE[s] ?? 3;
  return stage(streamStatus) > stage(fetchedStatus) ? streamStatus : fetchedStatus;
}

/** The label beside the badges while the job socket is open, by the job's status. */
export function jobStreamLabel(status: string): { text: string; muted: boolean } {
  if (status === 'queued') return { text: 'Waiting to start', muted: true };
  if (status === 'pending_approval') return { text: 'Waiting for approval', muted: true };
  return { text: 'Streaming', muted: false };
}

function jobRefList(ids: number[]): string {
  const refs = ids.map((id) => `#${id}`);
  if (refs.length === 1) return `job ${refs[0]}`;
  return `jobs ${refs.slice(0, -1).join(', ')} and ${refs[refs.length - 1]}`;
}

/** The job window's empty output, saying what the job is waiting for. */
export function jobWaitingMessage(
  status: string,
  queue?: Pick<JobQueueData, 'running' | 'max_concurrent'>,
  dependsOn: number[] = [],
): string {
  if (status === 'running') return 'Running. No output from the devices yet.';
  if (status === 'pending_approval') return 'Waiting for approval.';
  if (status !== 'queued') return 'No output yet…';
  const max = queue?.max_concurrent ?? 0;
  let text: string;
  if (queue && max > 0 && queue.running >= max) {
    text = max === 1
      ? 'Queued. The one job slot is in use; this job starts when it finishes.'
      : `Queued. All ${max} job slots are in use; this job starts when one finishes.`;
  } else {
    text = 'Queued. Output appears here when the job starts.';
  }
  if (dependsOn.length > 0) {
    text += ` It runs after ${jobRefList(dependsOn)} ${dependsOn.length === 1 ? 'finishes' : 'finish'}.`;
  }
  return text;
}

export function parseDeps(raw?: string | null): number[] {
  if (!raw) return [];
  try {
    const parsed = JSON.parse(raw);
    return Array.isArray(parsed) ? parsed : [];
  } catch {
    return [];
  }
}

function stampMs(s: string | null | undefined): number {
  return toDate(s)?.getTime() ?? 0;
}

export function jobSortKey(j: Job): string {
  // Kept for compatibility; new code should use jobSortValue.
  return j.started_at || j.queued_at || '';
}

export function compareJobsDesc(a: Job, b: Job): number {
  const av = stampMs(a.started_at || a.queued_at);
  const bv = stampMs(b.started_at || b.queued_at);
  if (bv !== av) return bv - av;
  return (b.id ?? 0) - (a.id ?? 0);
}

export function parseTags(tags: unknown): string[] {
  if (Array.isArray(tags)) return tags as string[];
  if (typeof tags === 'string') {
    try {
      const parsed = JSON.parse(tags);
      return Array.isArray(parsed) ? parsed : [];
    } catch {
      return [];
    }
  }
  return [];
}

/**
 * The launch picker's groups narrowed to a search. A group whose name or path
 * matches keeps all its hosts; otherwise it keeps the hosts matching on
 * hostname, address or device type, and drops out when none do.
 */
export function filterTargetGroups(groups: InventoryGroupFull[], query: string): InventoryGroupFull[] {
  const q = query.trim().toLowerCase();
  if (!q) return groups;
  const out: InventoryGroupFull[] = [];
  for (const g of groups) {
    if (g.name.toLowerCase().includes(q) || (g.path ?? '').toLowerCase().includes(q)) {
      out.push(g);
      continue;
    }
    const hosts = (g.hosts ?? []).filter((h) =>
      h.hostname.toLowerCase().includes(q) ||
      h.ip_address.toLowerCase().includes(q) ||
      (h.device_type ?? '').toLowerCase().includes(q),
    );
    if (hosts.length > 0) out.push({ ...g, hosts });
  }
  return out;
}

/** Distinct hosts across the launch picker's groups. */
export function countTargetHosts(groups: InventoryGroupFull[]): number {
  const ids = new Set<number>();
  for (const g of groups) for (const h of g.hosts ?? []) ids.add(h.id);
  return ids.size;
}

/**
 * The Delegator tab a URL path names. Each tab is its own top-level route
 * (/tasks, /instructions, ...), and the router matches those routes with a
 * trailing slash or in another letter case too, so the path is compared in
 * that form; a path no tab names gives `fallback`.
 */
export function tabFromRoutePath<K extends string>(pathname: string, tabByPath: ReadonlyMap<string, K>, fallback: K): K {
  const path = pathname.toLowerCase().replace(/(.)\/+$/, '$1');
  return tabByPath.get(path) ?? fallback;
}

export function withinDateRange(dateStr: string, range: 'all' | 'today' | '7d' | '30d'): boolean {
  if (range === 'all') return true;
  const ms = stampMs(dateStr);
  if (!ms) return false;
  const diffDays = (Date.now() - ms) / (1000 * 60 * 60 * 24);
  if (range === 'today') return diffDays < 1;
  if (range === '7d') return diffDays <= 7;
  if (range === '30d') return diffDays <= 30;
  return true;
}
