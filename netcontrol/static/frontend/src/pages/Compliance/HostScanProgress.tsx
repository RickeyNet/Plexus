import { useState } from 'react';

import {
  isAssignmentBulkScanJob,
  useComplianceScanJob,
  type AssignmentBulkScanJob,
  type AssignmentBulkScanResult,
} from '@/api/compliance';
import { Badge, StatusBadge } from '@/components/Badge';
import { DataTable } from '@/components/DataTable';
import { ProgressBar } from '@/components/ProgressBar';

import { ScanBanner, ScanPollProblemBanner } from './ScanBanner';
import {
  assignmentBulkRowMessage,
  assignmentBulkScanOutcome,
  assignmentBulkScanRunning,
  hostScanOutcome,
  RESULTS_TABLE_MAX_HEIGHT,
  scanPercent,
} from './scanHelpers';

/** Above this many rows the per-assignment breakdown starts collapsed. */
const BREAKDOWN_OPEN_MAX = 5;

/**
 * Live view of one host compliance scan job (bulk scan, assignment Scan Now
 * or a grouped scan of several assignments): progress while it runs, the
 * outcome once it settles (per assignment for a grouped scan). The
 * scan runs server-side, so unmounting this does not stop it; polling stops by
 * itself on a terminal status.
 */
export function HostScanProgress({
  jobId,
  onDismiss,
  onShowResults,
}: {
  jobId: string;
  onDismiss: () => void;
  onShowResults?: () => void;
}) {
  const job = useComplianceScanJob(jobId);

  const data = job.data;
  // An outcome already read stays on screen whatever a later poll does.
  if (job.isError && (!data || data.status === 'running')) {
    return <ScanPollProblemBanner error={job.error} onDismiss={onDismiss} />;
  }
  if (data && isAssignmentBulkScanJob(data)) {
    return <AssignmentBulkScanView job={data} onDismiss={onDismiss} onShowResults={onShowResults} />;
  }
  if (!data || data.status === 'running') {
    const p = data?.progress;
    const total = p?.hosts_total ?? 0;
    const done = p?.hosts_done ?? 0;
    return (
      <ScanBanner tone="info">
        <div>
          <span className="backup-spinner" style={{ marginRight: '0.5rem' }} />
          {total > 0 ? `Scanning ${done} of ${total} hosts…` : 'Starting scan…'}
          {p?.profile_name && <span style={{ color: 'var(--text-muted)' }}> · {p.profile_name}</span>}
        </div>
        <ProgressBar
          value={scanPercent(done, total)}
          label="Compliance scan progress"
          style={{ margin: '0.4rem 0' }}
        />
        <div style={{ fontSize: '0.85em', color: 'var(--text-muted)' }}>
          {p?.violations ?? 0} non-compliant, {p?.errors ?? 0} error(s) so far
        </div>
      </ScanBanner>
    );
  }
  const { tone, message } = hostScanOutcome(data);
  return (
    <ScanBanner tone={tone} onDismiss={onDismiss}>
      {data.progress?.profile_name && <strong>{data.progress.profile_name}: </strong>}
      {message}
      {onShowResults && data.status !== 'failed' && (
        <button
          type="button"
          className="btn btn-sm btn-secondary"
          style={{ marginLeft: '0.75rem' }}
          onClick={onShowResults}
        >
          Show results
        </button>
      )}
    </ScanBanner>
  );
}

/** A grouped assignment scan: assignments and hosts done while it runs, a summary and per-assignment rows once settled. */
function AssignmentBulkScanView({
  job,
  onDismiss,
  onShowResults,
}: {
  job: AssignmentBulkScanJob;
  onDismiss: () => void;
  onShowResults?: () => void;
}) {
  if (job.status === 'running') {
    const p = job.progress;
    const { headline, detail } = assignmentBulkScanRunning(p);
    return (
      <ScanBanner tone="info">
        <div>
          <span className="backup-spinner" style={{ marginRight: '0.5rem' }} />
          {headline}
        </div>
        <ProgressBar
          value={scanPercent(p?.hosts_done, p?.hosts_total)}
          label="Compliance scan progress"
          style={{ margin: '0.4rem 0' }}
        />
        <div style={{ fontSize: '0.85em', color: 'var(--text-muted)' }}>{detail}</div>
      </ScanBanner>
    );
  }
  const { tone, message } = assignmentBulkScanOutcome(job);
  return (
    <ScanBanner tone={tone} onDismiss={onDismiss}>
      <div>
        {message}
        {onShowResults && job.status !== 'failed' && (
          <button
            type="button"
            className="btn btn-sm btn-secondary"
            style={{ marginLeft: '0.75rem' }}
            onClick={onShowResults}
          >
            Show results
          </button>
        )}
      </div>
      {job.result && <AssignmentBreakdown result={job.result} />}
    </ScanBanner>
  );
}

/** Per-assignment rows of a settled grouped scan, skipped ones last; collapsed when long. */
function AssignmentBreakdown({ result }: { result: AssignmentBulkScanResult }) {
  const count = result.results.length + result.skipped.length;
  const [open, setOpen] = useState(count <= BREAKDOWN_OPEN_MAX);
  if (count === 0) return null;
  return (
    <div style={{ marginTop: '0.5rem' }}>
      {count > BREAKDOWN_OPEN_MAX && (
        <button type="button" className="btn btn-sm btn-ghost" aria-expanded={open} onClick={() => setOpen(!open)}>
          {open ? 'Hide details' : `Show details (${count})`}
        </button>
      )}
      {open && (
        <DataTable compact stickyHeader maxHeight={RESULTS_TABLE_MAX_HEIGHT} aria-label="Grouped scan by assignment">
          <thead>
            <tr>
              <th>Profile</th>
              <th>Group</th>
              <th>Status</th>
              <th>Message</th>
            </tr>
          </thead>
          <tbody>
            {result.results.map((row) => (
              <tr key={`r${row.assignment_id}`}>
                <td>{row.profile_name || '?'}</td>
                <td>{row.group_name || '?'}</td>
                <td>
                  <StatusBadge status={row.status} kind="compliance" size="sm" />
                </td>
                <td>{assignmentBulkRowMessage(row)}</td>
              </tr>
            ))}
            {result.skipped.map((row) => (
              <tr key={`s${row.assignment_id}`}>
                <td>{row.profile_name || '?'}</td>
                <td>{row.group_name || '?'}</td>
                <td>
                  <Badge size="sm">skipped</Badge>
                </td>
                <td>{row.reason}</td>
              </tr>
            ))}
          </tbody>
        </DataTable>
      )}
    </div>
  );
}
