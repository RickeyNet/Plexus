import { useState } from 'react';

import {
  isMerakiBulkScanJob,
  isMerakiBulkScanResult,
  MerakiBulkScanProgress,
  MerakiBulkScanResult,
  MerakiScanJob,
  useMerakiScanJob,
} from '@/api/compliance';
import { Badge, StatusBadge } from '@/components/Badge';
import { DataTable } from '@/components/DataTable';

import { ScanBanner, ScanPollProblemBanner } from './ScanBanner';
import { merakiBulkScanOutcome, merakiBulkScanRunning, RESULTS_TABLE_MAX_HEIGHT } from './scanHelpers';

/** Above this many rows the per-assignment breakdown starts collapsed. */
const BREAKDOWN_OPEN_MAX = 5;

/**
 * Live view of one Meraki compliance scan job, single (one assignment) or
 * bulk (several assignments): progress while it runs, the outcome once it
 * settles. The parent owns the job id and clears it on dismiss; polling
 * stops by itself when the job reaches a terminal status.
 */
export function MerakiScanProgress({
  jobId,
  onDismiss,
  onShowResults,
}: {
  jobId: string;
  onDismiss: () => void;
  onShowResults?: (scanId: string) => void;
}) {
  const job = useMerakiScanJob(jobId);

  const data = job.data;
  // An outcome already read stays on screen whatever a later poll does.
  if (job.isError && (!data || data.status === 'running')) {
    return <ScanPollProblemBanner error={job.error} onDismiss={onDismiss} />;
  }
  if (data && isMerakiBulkScanJob(data)) {
    return <BulkScanProgress job={data} onDismiss={onDismiss} onShowResults={onShowResults} />;
  }
  if (!data || data.status === 'running') {
    return (
      <ScanBanner tone="info">
        <span className="backup-spinner" style={{ marginRight: '0.5rem' }} />
        Scanning {String(data?.progress?.org_name ?? 'organization')}…{' '}
        <span style={{ color: 'var(--text-muted)' }}>{describeProgress(data)}</span>
      </ScanBanner>
    );
  }
  if (data.status === 'failed') {
    return (
      <ScanBanner tone="danger" onDismiss={onDismiss}>
        Scan failed: {data.error || 'unknown error'}
      </ScanBanner>
    );
  }
  const r = isMerakiBulkScanResult(data.result) ? null : data.result;
  const tone = r && r.non_compliant > 0 ? 'warning' : r && r.errors > 0 ? 'danger' : 'success';
  return (
    <ScanBanner tone={tone} onDismiss={onDismiss}>
      <strong>{r?.org_name}</strong> · {r?.profile_name}: {r?.targets} target(s) checked,{' '}
      {r?.non_compliant} non-compliant, {r?.errors} unreadable
      {r && r.collection_warnings > 0 ? `, ${r.collection_warnings} collection warning(s)` : ''}.
      {r && onShowResults && (
        <button
          type="button"
          className="btn btn-sm btn-secondary"
          style={{ marginLeft: '0.75rem' }}
          onClick={() => onShowResults(r.scan_id)}
        >
          Show results
        </button>
      )}
    </ScanBanner>
  );
}

function describeProgress(job: MerakiScanJob | undefined): string {
  const p = job?.progress || {};
  const phase = String(p.phase ?? 'starting');
  const done = typeof p.calls_done === 'number' ? p.calls_done : null;
  const total = typeof p.calls_total === 'number' ? p.calls_total : null;
  if (done != null && total != null && total > 0) return `${phase} (${done}/${total} API calls)`;
  return phase;
}

/** A bulk scan job: assignments done of total while it runs, a summary and per-assignment rows once settled. */
function BulkScanProgress({
  job,
  onDismiss,
  onShowResults,
}: {
  job: MerakiScanJob;
  onDismiss: () => void;
  onShowResults?: (scanId: string) => void;
}) {
  if (job.status === 'running') {
    const { headline, detail } = merakiBulkScanRunning(job.progress as Partial<MerakiBulkScanProgress>);
    return (
      <ScanBanner tone="info">
        <div>
          <span className="backup-spinner" style={{ marginRight: '0.5rem' }} />
          {headline}
        </div>
        <div style={{ fontSize: '0.85em', color: 'var(--text-muted)' }}>{detail}</div>
      </ScanBanner>
    );
  }
  const result = isMerakiBulkScanResult(job.result) ? job.result : null;
  const { tone, message } = merakiBulkScanOutcome({ status: job.status, error: job.error, result });
  return (
    <ScanBanner tone={tone} onDismiss={onDismiss}>
      <div>{message}</div>
      {result && <BulkBreakdown result={result} onShowResults={onShowResults} />}
    </ScanBanner>
  );
}

/** Per-assignment rows of a settled bulk scan, skipped ones last; collapsed when long. */
function BulkBreakdown({
  result,
  onShowResults,
}: {
  result: MerakiBulkScanResult;
  onShowResults?: (scanId: string) => void;
}) {
  const count = result.results.length + result.skipped.length;
  const [open, setOpen] = useState(count <= BREAKDOWN_OPEN_MAX);
  if (count === 0) return null;
  return (
    <div style={{ marginTop: '0.5rem' }}>
      {count > BREAKDOWN_OPEN_MAX && (
        <button
          type="button"
          className="btn btn-sm btn-ghost"
          aria-expanded={open}
          onClick={() => setOpen(!open)}
        >
          {open ? 'Hide details' : `Show details (${count})`}
        </button>
      )}
      {open && (
        <DataTable compact stickyHeader maxHeight={RESULTS_TABLE_MAX_HEIGHT} aria-label="Bulk scan by assignment">
          <thead>
            <tr>
              <th>Organization</th>
              <th>Profile</th>
              <th>Status</th>
              <th>Message</th>
              {onShowResults && <th aria-label="Actions" />}
            </tr>
          </thead>
          <tbody>
            {result.results.map((row) => (
              <tr key={`r${row.assignment_id}`}>
                <td>{row.org_name || '?'}</td>
                <td>{row.profile_name || '?'}</td>
                <td>
                  <StatusBadge status={row.status} kind="compliance" size="sm" />
                </td>
                <td>{row.message}</td>
                {onShowResults && (
                  <td style={{ whiteSpace: 'nowrap', textAlign: 'right' }}>
                    {row.scan_id && (
                      <button
                        type="button"
                        className="btn btn-sm btn-secondary"
                        onClick={() => onShowResults(row.scan_id as string)}
                      >
                        Show results
                      </button>
                    )}
                  </td>
                )}
              </tr>
            ))}
            {result.skipped.map((row) => (
              <tr key={`s${row.assignment_id}`}>
                <td>{row.org_name || '?'}</td>
                <td>{row.profile_name || '?'}</td>
                <td>
                  <Badge size="sm">skipped</Badge>
                </td>
                <td>{row.reason}</td>
                {onShowResults && <td />}
              </tr>
            ))}
          </tbody>
        </DataTable>
      )}
    </div>
  );
}
