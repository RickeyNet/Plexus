import { ApiError } from '@/api/client';
import {
  scanJobPollIsFinal,
  type ComplianceScanJob,
  type MerakiBulkScanProgress,
  type MerakiBulkScanResult,
} from '@/api/compliance';
import type { CalloutTone } from '@/components/Callout';
import type { Tone } from '@/lib/severity';

/** Height cap of the scan result / status tables; their header row stays in view while they scroll. */
export const RESULTS_TABLE_MAX_HEIGHT = 600;

/** Percent of hosts done, or null while the total is not known yet. */
export function scanPercent(done: number | null | undefined, total: number | null | undefined): number | null {
  if (!total || total <= 0) return null;
  return Math.round(((done ?? 0) / total) * 100);
}

/** Outcome line of a settled host scan job, and the banner tone for it. */
export function hostScanOutcome(job: Pick<ComplianceScanJob, 'status' | 'result' | 'error'>): {
  tone: CalloutTone;
  message: string;
} {
  if (job.status === 'failed') {
    return { tone: 'danger', message: `Scan failed: ${job.error || 'unknown error'}` };
  }
  const r = job.result;
  const note = job.status === 'partial' && job.error ? ` ${job.error}` : '';
  if (!r) return { tone: job.status === 'partial' ? 'warning' : 'success', message: `Scan finished.${note}` };
  if (r.hosts_scanned === 0) return { tone: 'warning', message: `No hosts were scanned.${note}` };
  if (r.violations > 0) {
    return {
      tone: 'warning',
      message: `${r.hosts_scanned} host(s) scanned, ${r.violations} non-compliant, ${r.errors} error(s).${note}`,
    };
  }
  if (r.errors > 0) {
    return { tone: 'danger', message: `${r.hosts_scanned} host(s) scanned, ${r.errors} error(s).${note}` };
  }
  return {
    tone: job.status === 'partial' ? 'warning' : 'success',
    message: `${r.hosts_scanned} host(s) scanned - all compliant.${note}`,
  };
}

/** PASS / FAIL / UNREADABLE of one finding and its tone. */
export function findingOutcome(f: { passed: boolean | null; unreadable?: boolean }): {
  label: 'PASS' | 'FAIL' | 'UNREADABLE';
  tone: Tone;
} {
  if (f.unreadable) return { label: 'UNREADABLE', tone: 'warning' };
  return f.passed ? { label: 'PASS', tone: 'success' } : { label: 'FAIL', tone: 'danger' };
}

/**
 * What to tell the user when polling a scan job failed before the job was
 * seen to settle. `final`: the poll has stopped (the job record is gone or
 * the request is refused); otherwise the server could not be reached and the
 * poll goes on, the scan being unaffected.
 */
export function scanPollProblem(error: unknown): { final: boolean; message: string } {
  if (!scanJobPollIsFinal(error)) {
    return {
      final: false,
      message: 'Lost contact with the server. The scan keeps running there; checking again…',
    };
  }
  if (error instanceof ApiError && error.status === 404) {
    return {
      final: true,
      message: 'The scan job is no longer available (it may have expired). Check Scan Results for its outcome.',
    };
  }
  return {
    final: true,
    message: `Could not read the scan job (${(error as Error).message}). Check Scan Results for its outcome.`,
  };
}

function plural(n: number, word: string): string {
  return `${n} ${word}${n === 1 ? '' : 's'}`;
}

/** Headline and muted detail of a running bulk Meraki scan job. */
export function merakiBulkScanRunning(p: Partial<MerakiBulkScanProgress> | null | undefined): {
  headline: string;
  detail: string;
} {
  const total = p?.assignments_total ?? 0;
  const headline = total > 0 ? `Scanning ${p?.assignments_done ?? 0} of ${total} assignments…` : 'Starting scan…';
  const parts: string[] = [];
  const running = (p?.running_orgs ?? []).filter(Boolean);
  if (running.length) parts.push(`Collecting ${running.join(', ')}`);
  // Moves during a long collection, when no assignment has finished yet.
  if (p?.calls_total) parts.push(`${p.calls_done ?? 0} of ${p.calls_total} API calls`);
  if (p?.orgs_total) parts.push(`${p.orgs_done ?? 0} of ${plural(p.orgs_total, 'organization')} done`);
  let soFar = `${p?.non_compliant ?? 0} non-compliant, ${p?.errors ?? 0} unreadable`;
  if (p?.failed) soFar += `, ${p.failed} failed`;
  parts.push(`${soFar} so far`);
  return { headline, detail: parts.join(' · ') };
}

/**
 * Summary line of a settled bulk Meraki scan job and the banner tone for it:
 * danger when any assignment failed or the job failed, warning on findings,
 * danger on unreadable targets without findings (as the single-scan banner),
 * warning on collection warnings, success otherwise.
 */
export function merakiBulkScanOutcome(job: {
  status: string;
  error: string | null;
  result: MerakiBulkScanResult | null;
}): { tone: CalloutTone; message: string } {
  const r = job.result;
  if (!r) {
    if (job.status === 'failed') return { tone: 'danger', message: `Scan failed: ${job.error || 'unknown error'}` };
    return { tone: job.status === 'partial' ? 'warning' : 'success', message: 'Scan finished.' };
  }
  const parts = [
    `${r.assignments_scanned} of ${plural(r.assignments_total, 'assignment')} scanned`,
    `${plural(r.targets, 'target')} checked`,
    `${r.non_compliant} non-compliant`,
    `${r.errors} unreadable`,
  ];
  if (r.assignments_failed > 0) parts.push(`${r.assignments_failed} failed`);
  if (r.skipped.length > 0) parts.push(`${r.skipped.length} skipped`);
  if (r.collection_warnings > 0) parts.push(plural(r.collection_warnings, 'collection warning'));
  let message = `${parts.join(', ')}.`;
  if (job.status === 'failed') message = `Scan failed: ${job.error || 'unknown error'}. ${message}`;
  const tone: CalloutTone =
    job.status === 'failed' || r.assignments_failed > 0
      ? 'danger'
      : r.non_compliant > 0
        ? 'warning'
        : r.errors > 0
          ? 'danger'
          : r.collection_warnings > 0
            ? 'warning'
            : 'success';
  return { tone, message };
}
