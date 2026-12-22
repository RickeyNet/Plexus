import { useId, useMemo, useState, type ReactNode } from 'react';
import { Link } from 'react-router';

import { usePathTestRuns, type PathTest } from '@/api/serviceMonitoring';
import { Badge, StatusBadge } from '@/components/Badge';
import { DefinitionList } from '@/components/DefinitionList';
import { DeviceLink } from '@/components/DeviceLink';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { Modal } from '@/components/Modal';
import { QueryError } from '@/components/QueryError';
import { TracePathLink } from '@/components/TracePathLink';
import { clickableProps } from '@/lib/clickable';
import { formatBackendDateTime } from '@/lib/datetime';
import { pathTestTrace, runMapPath, tracePath } from '@/lib/tracePath';

import { PathHopsTable } from './PathHopsTable';
import { baselineRun, changedHopTtls, hopText, lastAnsweringHop, pathTestReasonLine } from './pathTests';
import { formatMs, HOUR_WINDOWS, subjectAlertsLink } from './serviceMonitoring';
import { DetailNotFound, PeriodSelect, StatusCell } from './ServiceMonitoringParts';

const PERIODS = HOUR_WINDOWS.map((w) => ({ value: w.hours, label: w.label }));

/**
 * The detail of the path test the URL names (`?path_test=<id>`,
 * `lib/serviceMonitoringPaths.ts`) among the listed `tests`, or nothing.
 * `ready`: the list has loaded, so an id it lacks is a test that is gone.
 */
export function PathTestDetailFromUrl({
  id,
  tests,
  ready,
  onClose,
}: {
  id: number | null;
  tests: readonly PathTest[];
  ready: boolean;
  onClose: () => void;
}) {
  if (id == null || !ready) return null;
  const test = tests.find((t) => t.id === id);
  if (!test) return <DetailNotFound what="path test" onClose={onClose} />;
  return <PathTestDetailModal key={test.id} test={test} onClose={onClose} />;
}

/**
 * One path test: its state, why it is flagged (the error, the farthest hop
 * that answered), its inventory device and its alerts, the hops of the
 * newest run (or a chosen one) and the run history.
 */
export function PathTestDetailModal({ test, onClose }: { test: PathTest; onClose: () => void }) {
  const fid = useId();
  const [hours, setHours] = useState(24);
  const [changesOnly, setChangesOnly] = useState(false);
  const [runId, setRunId] = useState<number | null>(null);
  const query = usePathTestRuns(test.id, hours, changesOnly);
  const why = pathTestReasonLine(test);
  const stopHop = lastAnsweringHop(test.hops ?? []);
  const { trace, from } = pathTestTrace(test);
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
          <TracePathLink
            to={tracePath(trace)}
            className="btn btn-sm btn-secondary"
            title={
              from
                ? `Trace through the routes, policies and NAT Plexus collected, from ${from}, the first hop in the inventory, to the target`
                : 'Trace through the routes, policies and NAT Plexus collected, from where the test runs to the target'
            }
          >
            Trace path
          </TracePathLink>
        </div>

        <DefinitionList
          label="Path test"
          rows={[
            ['Why', why || 'Nothing flagged.'],
            ...(stopHop && test.status === 'unreached'
              ? ([[
                  'Last hop that answered',
                  <span key="hop">
                    {hopText(stopHop)}
                    {stopHop.host_id != null && <> · <DeviceLink hostId={stopHop.host_id} name={stopHop.hostname} /></>}
                  </span>,
                ]] as [string, ReactNode][])
              : []),
            ['Device', test.host_id != null ? <DeviceLink key="d" hostId={test.host_id} name={test.hostname} /> : 'None (not on an inventory device)'],
            ['Alerts', <Link key="a" to={subjectAlertsLink('path_test', test.id, test.name)}>{`Alerts of path test ${test.name}`}</Link>],
          ]}
        />

        <div className="card card-sm">
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '0.5rem', marginBottom: '0.5rem' }}>
            <div style={{ fontWeight: 600 }}>
              {run ? `Run of ${formatBackendDateTime(run.started_at)}` : `Newest run${test.last_run_at ? ` (${formatBackendDateTime(test.last_run_at)})` : ''}`}
            </div>
            <div style={{ display: 'flex', gap: '0.5rem', flexWrap: 'wrap' }}>
              {(run ? run.hops : test.hops ?? []).length > 0 && (
                <TracePathLink to={runMapPath(test.id, run?.id)} className="btn btn-sm btn-secondary" title="Draw the hops of this run on the Topology map">
                  Show on map
                </TracePathLink>
              )}
              {run && <button className="btn btn-sm btn-secondary" onClick={() => setRunId(null)}>Show newest run</button>}
            </div>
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
