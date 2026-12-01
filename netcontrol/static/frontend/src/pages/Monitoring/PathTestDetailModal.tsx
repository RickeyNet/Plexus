import { useId, useMemo, useState } from 'react';

import { usePathTestRuns, type PathTest } from '@/api/serviceMonitoring';
import { Badge, StatusBadge } from '@/components/Badge';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { Modal } from '@/components/Modal';
import { QueryError } from '@/components/QueryError';
import { clickableProps } from '@/lib/clickable';
import { formatBackendDateTime } from '@/lib/datetime';

import { PathHopsTable } from './PathHopsTable';
import { baselineRun, changedHopTtls } from './pathTests';
import { formatMs, HOUR_WINDOWS } from './serviceMonitoring';
import { PeriodSelect, StatusCell } from './ServiceMonitoringParts';

const PERIODS = HOUR_WINDOWS.map((w) => ({ value: w.hours, label: w.label }));

/** One path test: the hops of the newest run (or a chosen one) and the run history. */
export function PathTestDetailModal({ test, onClose }: { test: PathTest; onClose: () => void }) {
  const fid = useId();
  const [hours, setHours] = useState(24);
  const [changesOnly, setChangesOnly] = useState(false);
  const [runId, setRunId] = useState<number | null>(null);
  const query = usePathTestRuns(test.id, hours, changesOnly);
  const runs = useMemo(() => query.data?.runs ?? [], [query.data]);

  const index = runId == null ? -1 : runs.findIndex((r) => r.id === runId);
  const run = index >= 0 ? runs[index] : null;
  const baseline = run?.changed ? baselineRun(runs, index) : null;
  const changed = useMemo(
    () => (run && baseline ? changedHopTtls(run.hops, baseline.hops) : undefined),
    [run, baseline],
  );

  return (
    <Modal isOpen onClose={onClose} title={`Path test: ${test.name}`} size="large">
      <div className="stack">
        <div style={{ display: 'flex', gap: 'var(--space-5)', flexWrap: 'wrap', alignItems: 'center', fontSize: '0.9em' }}>
          <StatusCell status={test.status} since={test.status_since} />
          <div><span className="text-muted">Target:</span> <code>{test.target}</code></div>
          <div><span className="text-muted">Protocol:</span> {test.protocol === 'udp' ? `UDP ${test.port ?? ''}` : 'ICMP'}</div>
          <div><span className="text-muted">Max hops:</span> {test.max_hops}</div>
          {test.last_error && <div style={{ color: 'var(--danger)' }}>{test.last_error}</div>}
        </div>

        <div className="card card-sm">
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '0.5rem', marginBottom: '0.5rem' }}>
            <div style={{ fontWeight: 600 }}>
              {run ? `Run of ${formatBackendDateTime(run.started_at)}` : `Newest run${test.last_run_at ? ` (${formatBackendDateTime(test.last_run_at)})` : ''}`}
            </div>
            {run && <button className="btn btn-sm btn-secondary" onClick={() => setRunId(null)}>Show newest run</button>}
          </div>
          {run?.changed && (
            <p className="text-muted" style={{ fontSize: '0.85em', marginTop: 0 }}>
              {baseline
                ? `This run confirmed a new path. Marked hops differ from the path of ${formatBackendDateTime(baseline.started_at)}.`
                : 'This run confirmed a new path. The earlier path is not in the listed runs; choose a longer period to compare.'}
            </p>
          )}
          <PathHopsTable hops={run ? run.hops : test.hops ?? []} changed={changed} />
        </div>

        <div className="card card-sm">
          <div className="toolbar" style={{ justifyContent: 'space-between', flexWrap: 'wrap' }}>
            <div style={{ fontWeight: 600 }}>Run history</div>
            <div style={{ display: 'flex', gap: '0.75rem', alignItems: 'center', flexWrap: 'wrap' }}>
              <label style={{ display: 'flex', alignItems: 'center', gap: '0.4rem', fontSize: '0.9em' }}>
                <input type="checkbox" checked={changesOnly} onChange={(e) => { setChangesOnly(e.target.checked); setRunId(null); }} />
                Changes only
              </label>
              <PeriodSelect id={`${fid}-period`} value={hours} options={PERIODS} onChange={(h) => { setHours(h); setRunId(null); }} />
            </div>
          </div>
          {query.error && !query.data ? (
            <QueryError what="path test runs" query={query} />
          ) : query.isPending ? (
            <LoadingState />
          ) : runs.length === 0 ? (
            <EmptyState compact message={changesOnly ? 'No path changes in this period.' : 'No runs in this period.'} />
          ) : (
            <table className="data-table" aria-label="Runs">
              <thead>
                <tr><th>Started</th><th>Status</th><th>Hops</th><th>Round trip</th><th>Path</th></tr>
              </thead>
              <tbody>
                {runs.map((r) => (
                  <tr
                    key={r.id}
                    className={`row-clickable${r.id === runId ? ' row-selected' : ''}`}
                    aria-selected={r.id === runId}
                    {...clickableProps(() => setRunId(r.id), { role: null })}
                  >
                    <td>{formatBackendDateTime(r.started_at)}</td>
                    <td><StatusBadge status={r.status} size="sm" /></td>
                    <td>{r.hop_count ?? '-'}</td>
                    <td>{formatMs(r.rtt_ms)}</td>
                    <td>{r.changed ? <Badge tone="warning" size="sm">Path changed</Badge> : <span className="text-muted">-</span>}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      </div>
    </Modal>
  );
}
