import { useId, useState } from 'react';

import {
  useDesignCheckExceptions,
  useDesignCheckHistory,
  useDesignCheckResults,
  useEndDesignException,
  useGrantDesignException,
  type DesignCheck,
  type DesignCheckResult,
  type DesignEnd,
  type DesignException,
  type DesignHop,
} from '@/api/designChecks';
import { Badge } from '@/components/Badge';
import { BusyButton } from '@/components/BusyButton';
import { Callout } from '@/components/Callout';
import { DataTable } from '@/components/DataTable';
import { DeviceLink } from '@/components/DeviceLink';
import { useDialogs } from '@/components/DialogProvider-context';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { Modal } from '@/components/Modal';
import { QueryError } from '@/components/QueryError';
import { SegmentedControl } from '@/components/SegmentedControl';
import { TracePathLink } from '@/components/TracePathLink';
import { formatBackendDate, formatBackendDateTime, formatRelativeTime } from '@/lib/datetime';
import { deviceMapPath } from '@/lib/mapPath';
import { usePendingKeys } from '@/lib/usePendingKeys';

import {
  DESIGN_RESULTS,
  EXCEPTION_MAX_DAYS,
  NOT_EVALUATED_NOTE,
  canExcept,
  dateAhead,
  designKind,
  deviceNames,
  endValueLines,
  exceptionEnd,
  kindLabel,
  shownCounts,
  subjectTitle,
} from './designChecks';

type View = 'results' | 'history' | 'exceptions';

const VIEWS: readonly { key: View; label: string }[] = [
  { key: 'results', label: 'Results' },
  { key: 'history', label: 'History' },
  { key: 'exceptions', label: 'Exceptions' },
];

const SMALL = { fontSize: '0.8em' } as const;

/** One device of a result: what was read there and when, or why not, with links to the device and the map. */
function EndColumn({ end }: { end: DesignEnd }) {
  const lines = endValueLines(end.value);
  return (
    <div style={{ flex: '1 1 14rem', minWidth: 0, border: '1px solid var(--border)', borderRadius: 'var(--radius-md, 6px)', padding: 'var(--space-2)' }}>
      <div>
        <strong><DeviceLink hostId={end.host_id > 0 ? end.host_id : null} name={end.device || `Device ${end.host_id}`} /></strong>
        {end.port && <span className="text-muted"> {end.port}</span>}
      </div>
      {lines.length > 0 ? (
        <ul style={{ margin: '0.25rem 0', paddingLeft: '1.1rem', overflowWrap: 'anywhere' }}>
          {lines.map((line) => <li key={line}>{line}</li>)}
        </ul>
      ) : (
        !end.reason && <div className="text-muted" style={{ margin: '0.25rem 0' }}>No value</div>
      )}
      {end.reason && <div style={{ margin: '0.25rem 0', color: 'var(--warning)' }}>Not read: {end.reason}</div>}
      <div className="text-muted" style={SMALL}>
        {end.read_at ? <span title={formatBackendDateTime(end.read_at)}>Read {formatRelativeTime(end.read_at)}</span> : 'No reading'}
        {end.host_id > 0 && (
          <>
            {' · '}
            <TracePathLink to={deviceMapPath(end.host_id, true)}>Show on map</TracePathLink>
          </>
        )}
      </div>
    </div>
  );
}

/** The devices a traffic check's path crosses, in order, with what decided where it stopped. */
function PathLine({ label, hops }: { label: string; hops: DesignHop[] }) {
  if (hops.length === 0) return null;
  return (
    <div style={SMALL}>
      <span className="text-muted">{label}: </span>
      {hops.map((hop, i) => (
        <span key={`${i}-${hop.device}`}>
          {i > 0 && ' → '}
          <DeviceLink hostId={hop.host_id > 0 ? hop.host_id : null} name={hop.device || 'Unknown device'} />
          {hop.decided && <span className="text-muted"> ({hop.decided})</span>}
        </span>
      ))}
    </div>
  );
}

/** Accept one failure until a date: the reason and the end are both required. */
function GrantException({ checkId, result, onDone }: { checkId: number; result: DesignCheckResult; onDone: () => void }) {
  const id = useId();
  const grant = useGrantDesignException(checkId);
  const [reason, setReason] = useState('');
  const [ends, setEnds] = useState(() => dateAhead(30));
  const [error, setError] = useState('');

  function submit() {
    setError('');
    if (!reason.trim()) return setError('Say why this failure is accepted.');
    if (!ends) return setError('Choose the date the exception ends.');
    grant.mutate(
      { subject_key: result.subject_key, difference_key: result.difference_key, reason: reason.trim(), ends_at: exceptionEnd(ends) },
      { onSuccess: onDone, onError: (err) => setError(err.message) },
    );
  }

  return (
    <div role="group" aria-label={`Accept this failure of ${subjectTitle(result)}`} style={{ marginTop: 'var(--space-2)' }}>
      {error && <Callout tone="danger">{error}</Callout>}
      <div style={{ display: 'flex', gap: '0.5rem', flexWrap: 'wrap', alignItems: 'flex-end' }}>
        <div className="form-group" style={{ flex: '3 1 14rem', margin: 0 }}>
          <label className="form-label" htmlFor={`${id}-reason`}>Why it is accepted</label>
          <input id={`${id}-reason`} className="form-input" value={reason} onChange={(e) => setReason(e.target.value)} maxLength={500} />
        </div>
        <div className="form-group" style={{ flex: '1 1 9rem', margin: 0 }}>
          <label className="form-label" htmlFor={`${id}-ends`}>Until</label>
          <input
            id={`${id}-ends`}
            className="form-input"
            type="date"
            value={ends}
            min={dateAhead(1)}
            max={dateAhead(EXCEPTION_MAX_DAYS - 1)}
            onChange={(e) => setEnds(e.target.value)}
          />
        </div>
        <BusyButton className="btn btn-primary" busy={grant.isPending} busyLabel="Saving…" onClick={submit}>Accept failure</BusyButton>
        <button type="button" className="btn btn-secondary" onClick={onDone}>Cancel</button>
      </div>
      <div className="text-muted" style={{ ...SMALL, marginTop: '0.25rem' }}>
        Only this difference is accepted; a wider one alerts. The result reads Excepted from the next run.
      </div>
    </div>
  );
}

function ResultBlock({ check, result, exception, canWrite }: {
  check: DesignCheck;
  result: DesignCheckResult;
  /** The exception that covers this result now. */
  exception: DesignException | undefined;
  canWrite: boolean;
}) {
  const [granting, setGranting] = useState(false);
  const status = DESIGN_RESULTS[result.result];
  return (
    <li style={{ padding: 'var(--space-3) 0', borderTop: '1px solid var(--border)' }}>
      <div style={{ display: 'flex', gap: '0.5rem', flexWrap: 'wrap', alignItems: 'baseline' }}>
        <Badge tone={status.tone}>{status.label}</Badge>
        {result.to_confirm && <Badge tone="warning">To be confirmed</Badge>}
        <strong style={{ overflowWrap: 'anywhere' }}>{subjectTitle(result)}</strong>
        <span className="text-muted" style={SMALL} title={formatBackendDateTime(result.status_since)}>
          since {formatRelativeTime(result.status_since)}
        </span>
      </div>
      {result.summary && <div style={{ margin: '0.25rem 0', overflowWrap: 'anywhere' }}>{result.summary}</div>}
      {result.absent_since && (
        <div className="text-muted" style={SMALL}>
          No run finds it since {formatBackendDateTime(result.absent_since)}; it is forgotten after 7 days.
        </div>
      )}
      {result.differing_since && result.result !== 'pass' && (
        <div className="text-muted" style={SMALL}>Differs since {formatBackendDateTime(result.differing_since)}</div>
      )}
      {result.ends.length > 0 && (
        <div style={{ display: 'flex', gap: 'var(--space-2)', flexWrap: 'wrap', marginTop: 'var(--space-2)' }}>
          {result.ends.map((end, i) => <EndColumn key={`${end.host_id}-${end.port ?? i}`} end={end} />)}
        </div>
      )}
      <PathLine label="Path" hops={result.path} />
      <PathLine label="Replies" hops={result.reply_path} />
      {exception && (
        <div className="text-muted" style={{ ...SMALL, marginTop: '0.25rem' }}>
          Accepted by {exception.granted_by || 'someone'} until {formatBackendDate(exception.ends_at)}: {exception.reason}
        </div>
      )}
      {canWrite && canExcept(result) && !exception && (
        granting
          ? <GrantException checkId={check.id} result={result} onDone={() => setGranting(false)} />
          : (
            <button type="button" className="btn btn-sm btn-secondary" style={{ marginTop: 'var(--space-2)' }} onClick={() => setGranting(true)}>
              Accept this failure…
            </button>
          )
      )}
    </li>
  );
}

function HistoryView({ checkId, names }: { checkId: number; names: Map<number, string> }) {
  const query = useDesignCheckHistory(checkId);
  if (query.error && !query.data) return <QueryError what="the history" query={query} />;
  if (!query.data) return <LoadingState />;
  const { devices, history } = query.data;
  const devicesOf = (ids: number[]) => ids.filter((id) => id > 0).map((id, i) => (
    <span key={id}>
      {i > 0 && ', '}
      <DeviceLink hostId={id} name={names.get(id) ?? devices.find((d) => d.host_id === id)?.device ?? `Device ${id}`} />
    </span>
  ));
  return (
    <div className="stack">
      {devices.length > 0 && (
        <div>
          <h3 style={{ margin: '0 0 var(--space-2)' }}>Devices that differ now</h3>
          <ul style={{ margin: 0, paddingLeft: '1.1rem' }}>
            {devices.map((d) => (
              <li key={d.host_id}>
                <DeviceLink hostId={d.host_id} name={d.device || `Device ${d.host_id}`} /> since {formatBackendDateTime(d.since)}
                {d.not_read && <span className="text-muted"> (not read now)</span>}
              </li>
            ))}
          </ul>
        </div>
      )}
      {history.length === 0 ? (
        <EmptyState message="No history yet" description="A row is written each time a result changes. Ended rows are kept as long as the monitoring history." />
      ) : (
        <DataTable aria-label="History of results">
          <thead>
            <tr>
              <th>Result</th>
              <th>Devices</th>
              <th>What was found</th>
              <th>From</th>
              <th>Until</th>
            </tr>
          </thead>
          <tbody>
            {history.map((row) => (
              <tr key={`${row.subject_key}-${row.began_at}`}>
                <td><Badge tone={DESIGN_RESULTS[row.result].tone}>{DESIGN_RESULTS[row.result].label}</Badge></td>
                <td>{row.host_ids.some((id) => id > 0) ? devicesOf(row.host_ids) : row.subject_key}</td>
                <td style={{ overflowWrap: 'anywhere' }}>{row.summary}</td>
                <td style={{ whiteSpace: 'nowrap' }}>{formatBackendDateTime(row.began_at)}</td>
                <td style={{ whiteSpace: 'nowrap' }}>{row.ended_at ? formatBackendDateTime(row.ended_at) : 'Now'}</td>
              </tr>
            ))}
          </tbody>
        </DataTable>
      )}
    </div>
  );
}

function ExceptionsView({ checkId, exceptions, canWrite }: {
  checkId: number;
  exceptions: ReturnType<typeof useDesignCheckExceptions>;
  canWrite: boolean;
}) {
  const end = useEndDesignException(checkId);
  const ending = usePendingKeys<number>();
  const { confirm, alert } = useDialogs();
  if (exceptions.error && !exceptions.data) return <QueryError what="the exceptions" query={exceptions} />;
  if (!exceptions.data) return <LoadingState />;
  if (exceptions.data.length === 0) {
    return <EmptyState message="No exceptions" description="A failure is accepted from its result, with a reason and an end date. Ended exceptions are kept for a year." />;
  }

  async function endNow(exception: DesignException) {
    const ok = await confirm({
      title: 'End exception',
      message: 'End this exception now? If the difference is still there, the next run fails and alerts.',
      confirmLabel: 'End exception',
    });
    if (!ok) return;
    await ending.run(exception.id, async () => {
      try {
        await end.mutateAsync(exception.id);
      } catch (e) {
        void alert({ message: (e as Error).message, variant: 'error' });
      }
    });
  }

  return (
    <DataTable aria-label="Exceptions">
      <thead>
        <tr>
          <th>State</th>
          <th>Subject and difference</th>
          <th>Reason</th>
          <th>Granted</th>
          <th>Ends</th>
          {canWrite && <th aria-label="Actions" />}
        </tr>
      </thead>
      <tbody>
        {exceptions.data.map((e) => (
          <tr key={e.id}>
            <td>
              {e.holds
                ? <Badge tone={e.ends_soon ? 'warning' : 'info'}>{e.ends_soon ? 'Ends soon' : 'Holds'}</Badge>
                : <Badge tone="neutral">Ended</Badge>}
            </td>
            <td style={{ overflowWrap: 'anywhere' }}>
              {e.subject_key}
              <div className="text-muted" style={SMALL}>{e.difference_key}</div>
            </td>
            <td style={{ overflowWrap: 'anywhere' }}>{e.reason}</td>
            <td>
              {e.granted_by}
              <div className="text-muted" style={SMALL}>{formatBackendDate(e.granted_at)}</div>
            </td>
            <td style={{ whiteSpace: 'nowrap' }}>
              {formatBackendDate(e.holds ? e.ends_at : e.ended_at)}
              {!e.holds && e.ended_by && <div className="text-muted" style={SMALL}>by {e.ended_by}</div>}
            </td>
            {canWrite && (
              <td>
                {e.holds && (
                  <BusyButton className="btn btn-sm btn-secondary" busy={ending.isPending(e.id)} onClick={() => void endNow(e)}>
                    End
                  </BusyButton>
                )}
              </td>
            )}
          </tr>
        ))}
      </tbody>
    </DataTable>
  );
}

/**
 * The results of a design check, what needs a look first: each names its
 * devices and shows what was read on each side by side, with the age of
 * every reading and links to the device page and the map. Also the history
 * of the results and the exceptions. `canWrite`: the user may accept a
 * failure and end an exception.
 */
export function DesignCheckResultsModal({ check, canWrite, onClose }: { check: DesignCheck; canWrite: boolean; onClose: () => void }) {
  const [view, setView] = useState<View>('results');
  const query = useDesignCheckResults(check.id);
  const exceptions = useDesignCheckExceptions(check.id);
  const results = query.data?.results;
  const holding = (exceptions.data ?? []).filter((e) => e.holds);
  const covering = (r: DesignCheckResult) => holding.find((e) => e.subject_key === r.subject_key && (r.result === 'excepted' || e.difference_key === r.difference_key));
  const counts = shownCounts(query.data?.counts);

  return (
    <Modal
      isOpen
      onClose={onClose}
      size="large"
      title={`Results: ${check.name}`}
      footer={<button type="button" className="btn btn-secondary" onClick={onClose}>Close</button>}
    >
      <p className="text-muted" style={{ marginTop: 0 }}>
        {kindLabel(check.kind)}. {designKind(check.kind)?.asks}{' '}
        {query.data?.last_run_at ? `Last run ${formatRelativeTime(query.data.last_run_at)}.` : 'Not run yet.'}
      </p>
      <div className="toolbar" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: '0.5rem' }}>
        <SegmentedControl options={VIEWS} value={view} onChange={setView} size="sm" aria-label="What to show" />
        <span style={{ display: 'inline-flex', gap: '0.3rem', flexWrap: 'wrap' }}>
          {counts.map(([result, n]) => <Badge key={result} tone={DESIGN_RESULTS[result].tone}>{n} {DESIGN_RESULTS[result].label.toLowerCase()}</Badge>)}
        </span>
      </div>

      {view === 'results' && (
        <>
          {query.error && !results ? <QueryError what="the results" query={query} /> : query.isPending && <LoadingState />}
          {query.data && !query.data.evaluated && <Callout tone="warning">{NOT_EVALUATED_NOTE}</Callout>}
          {results && (results.length === 0 ? (
            <EmptyState
              message="No results"
              description="They appear after the first run. A run with nothing to compare among the devices chosen stores none. A result that names a device you may not read is not listed."
            />
          ) : (
            <ul style={{ listStyle: 'none', margin: 0, padding: 0 }} aria-label={`Results of ${check.name}`}>
              {results.map((r) => <ResultBlock key={r.subject_key} check={check} result={r} exception={covering(r)} canWrite={canWrite} />)}
            </ul>
          ))}
        </>
      )}
      {view === 'history' && <HistoryView checkId={check.id} names={deviceNames(results ?? [])} />}
      {view === 'exceptions' && <ExceptionsView checkId={check.id} exceptions={exceptions} canWrite={canWrite} />}
    </Modal>
  );
}
