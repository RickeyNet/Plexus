import { useId, useState } from 'react';
import { Link } from 'react-router';

import { useAuthStatus } from '@/api/auth';
import {
  useAcceptSavedPath,
  useDeleteSavedPath,
  useRunSavedPath,
  useSavedPathComparison,
  useSavedPathRun,
  useSavedPathRuns,
  useSavedPaths,
  type SavedPath,
} from '@/api/savedPaths';
import { Badge } from '@/components/Badge';
import { BusyButton } from '@/components/BusyButton';
import { Callout } from '@/components/Callout';
import { DataTable } from '@/components/DataTable';
import { DefinitionList } from '@/components/DefinitionList';
import { DeleteButton } from '@/components/DeleteButton';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { Modal } from '@/components/Modal';
import { QueryError } from '@/components/QueryError';
import { useConfirmDelete } from '@/components/useConfirmDelete';
import { clickableProps } from '@/lib/clickable';
import { formatBackendDateTime, formatInterval, localInputToIso, toLocalInputValue } from '@/lib/datetime';
import { canWriteFeature } from '@/lib/tabGating';
import { tracePath } from '@/lib/tracePath';
import { subjectAlertsPath } from '@/pages/Monitoring/helpers';

import { TraceResult } from './PathTracePanel';
import { SavedPathFormModal } from './SavedPathFormModal';
import { defaultComparison, flowText, runLabel, runVerdict, runWhen, SAVED_PATH_STATUS, savedPathLinkState, savedPathTrace } from './savedPaths';
import { TraceComparison } from './TraceComparison';

function Status({ path }: { path: SavedPath }) {
  const { label, tone } = SAVED_PATH_STATUS[path.status];
  return <Badge tone={tone} size="sm">{label}</Badge>;
}

function Verdict({ verdict }: { verdict: SavedPath['verdict'] }) {
  const { label, color } = runVerdict(verdict);
  return <span style={{ color }}>{label}</span>;
}

function scheduleText(path: SavedPath): string {
  if (!path.scheduled) return 'By hand only';
  return `Every ${formatInterval(path.interval_seconds)}, ${path.alert_on_change ? 'alerts on a change' : 'no alert'}`;
}

/**
 * The saved paths of Path Mode: the list, or the one `selectedId` names
 * (`?saved_path=<id>`) with its runs, a run as of a past date and two runs
 * compared.
 */
export function SavedPathsModal({
  selectedId,
  onSelect,
  onOpenMap,
  onClose,
}: {
  selectedId: number | null;
  /** Null goes back to the list. */
  onSelect: (id: number | null) => void;
  /** A link to the trace on the map was followed: its URL closes the detail. */
  onOpenMap: () => void;
  onClose: () => void;
}) {
  const canWrite = canWriteFeature('topology', useAuthStatus().data);
  const query = useSavedPaths();
  const paths = query.data?.saved_paths ?? [];
  const selected = selectedId == null ? undefined : paths.find((p) => p.id === selectedId);

  let body;
  if (query.error && !query.data) {
    body = <QueryError what="saved paths" query={query} />;
  } else if (query.isPending) {
    body = <LoadingState />;
  } else if (selected) {
    body = <SavedPathDetail key={selected.id} path={selected} canWrite={canWrite} onBack={() => onSelect(null)} onOpenMap={onOpenMap} />;
  } else if (selectedId != null) {
    body = (
      <>
        <EmptyState compact message="This saved path does not exist, or you cannot see it." />
        <button type="button" className="btn btn-sm btn-secondary" onClick={() => onSelect(null)}>All saved paths</button>
      </>
    );
  } else if (query.data?.available === false) {
    body = <EmptyState compact message="Saved paths are traced over the whole map, so a user limited to selected inventory groups has none." />;
  } else if (paths.length === 0) {
    body = (
      <EmptyState
        compact
        message="No saved paths"
        description={canWrite ? 'Trace a path between two subnets or addresses, then press Save path under it.' : undefined}
      />
    );
  } else {
    body = (
      <DataTable aria-label="Saved paths">
        <thead>
          <tr><th>Name</th><th>Status</th><th>Verdict</th><th>Schedule</th><th>Last run</th><th>Last change</th></tr>
        </thead>
        <tbody>
          {paths.map((p) => (
            <tr key={p.id} className="row-clickable" {...clickableProps(() => onSelect(p.id), { role: null })}>
              <td>
                <strong>{p.name}</strong>
                <div className="text-muted" style={{ fontSize: '0.8em' }}>{flowText(p)}</div>
              </td>
              <td><Status path={p} /></td>
              <td><Verdict verdict={p.verdict} /></td>
              <td>{scheduleText(p)}</td>
              <td>{formatBackendDateTime(p.last_run_at, 'Never')}</td>
              <td>{formatBackendDateTime(p.last_changed_at, 'Never')}</td>
            </tr>
          ))}
        </tbody>
      </DataTable>
    );
  }
  return (
    <Modal isOpen onClose={onClose} title={selected ? `Saved path: ${selected.name}` : 'Saved paths'} size="large">
      {body}
    </Modal>
  );
}

function SavedPathDetail({
  path,
  canWrite,
  onBack,
  onOpenMap,
}: {
  path: SavedPath;
  canWrite: boolean;
  onBack: () => void;
  onOpenMap: () => void;
}) {
  const run = useRunSavedPath();
  const accept = useAcceptSavedPath();
  const del = useDeleteSavedPath();
  const confirmDelete = useConfirmDelete();
  const [editing, setEditing] = useState(false);
  const [openRun, setOpenRun] = useState<number | null>(null);
  const failed = run.error ?? accept.error;
  const runningNow = run.isPending && !run.variables.asOf;

  async function handleDelete() {
    if (await confirmDelete('saved path', path.name, () => del.mutateAsync(path.id), 'Its runs are deleted too.')) onBack();
  }

  return (
    <div className="stack">
      <div className="toolbar" style={{ flexWrap: 'wrap', marginBottom: 0 }}>
        <button type="button" className="btn btn-sm btn-secondary" onClick={onBack}>All saved paths</button>
        <Link
          to={tracePath(savedPathTrace(path))}
          state={savedPathLinkState(path)}
          className="btn btn-sm btn-secondary"
          title="Trace it on the map over today's data"
          onClick={onOpenMap}
        >
          Open on map
        </Link>
        {canWrite && (
          <>
            <BusyButton className="btn btn-sm btn-secondary" busy={runningNow} busyLabel="Running…" disabled={run.isPending} onClick={() => run.mutate({ id: path.id })}>
              Run now
            </BusyButton>
            <button type="button" className="btn btn-sm btn-secondary" onClick={() => setEditing(true)}>Edit</button>
            <DeleteButton busy={del.isPending} aria-label={`Delete saved path ${path.name}`} onClick={() => void handleDelete()} />
          </>
        )}
      </div>
      {failed && <Callout tone="danger">{failed.message}</Callout>}
      {path.status === 'error' && <Callout tone="danger" title="The last run gave no result">{path.last_error}</Callout>}
      {path.status === 'changed' && (
        <Callout tone="warning" title="The path is not as expected">
          The newest run differs from the expected one in its verdict or hops.
          {canWrite && (
            <div style={{ marginTop: '0.5rem' }}>
              <BusyButton className="btn btn-sm btn-primary" busy={accept.isPending} busyLabel="Accepting…" onClick={() => accept.mutate(path.id)}>
                Accept as expected
              </BusyButton>
            </div>
          )}
        </Callout>
      )}

      <DefinitionList
        label="Saved path"
        rows={[
          ['Trace', flowText(path)],
          ['Status', <Status key="s" path={path} />],
          ['Verdict', <span key="v"><Verdict verdict={path.verdict} />{path.summary ? `: ${path.summary}` : ''}</span>],
          ['Schedule', scheduleText(path)],
          ['Last run', formatBackendDateTime(path.last_run_at, 'Never')],
          ['Last change', formatBackendDateTime(path.last_changed_at, 'Never')],
          ['Alerts', <Link key="a" to={subjectAlertsPath('saved_path', path.id, path.name)}>{`Alerts of saved path ${path.name}`}</Link>],
        ]}
      />
      <CompareRuns path={path} />
      <div className="card card-sm">
        <div style={{ fontWeight: 600, marginBottom: '0.5rem' }}>Runs</div>
        {canWrite && (
          <PastRunForm
            busy={run.isPending && !runningNow}
            disabled={run.isPending}
            onRun={(asOf) => run.mutate({ id: path.id, asOf }, { onSuccess: (r) => setOpenRun(r.run_id) })}
          />
        )}
        <RunList path={path} openRun={openRun} onOpen={setOpenRun} />
        {openRun != null && <RunHops path={path} runId={openRun} />}
      </div>
      {editing && <SavedPathFormModal path={path} onClose={() => setEditing(false)} />}
    </div>
  );
}

/** Two runs to choose, side by side; the expected and the newest one to start with. */
function CompareRuns({ path }: { path: SavedPath }) {
  const fid = useId();
  const query = useSavedPathRuns(path.id);
  const [picked, setPicked] = useState<{ before?: number; after?: number }>({});
  const runs = query.data?.runs ?? [];
  const preset = defaultComparison(runs, path);
  const chosen = { before: picked.before ?? preset?.before ?? null, after: picked.after ?? preset?.after ?? null };
  const comparison = useSavedPathComparison(path.id, chosen.before, chosen.after);

  let result;
  if (chosen.before === chosen.after) result = <p className="text-muted" style={{ marginBottom: 0 }}>Choose two different runs.</p>;
  else if (comparison.error) result = <QueryError what="comparison" query={comparison} />;
  else if (comparison.data) result = <TraceComparison comparison={comparison.data.comparison} />;
  else result = <LoadingState />;

  return (
    <div className="card card-sm">
      <div style={{ fontWeight: 600 }}>Compare two runs</div>
      {runs.length < 2 ? (
        <p className="text-muted" style={{ marginBottom: 0 }}>
          {query.isPending
            ? 'Loading runs…'
            : 'There is one result so far: a run that says the same is counted on it. Run the path as of a past date to compare today with then.'}
        </p>
      ) : (
        <>
          <div style={{ display: 'flex', gap: '0.75rem', flexWrap: 'wrap', margin: '0.5rem 0' }}>
            {(['before', 'after'] as const).map((side) => (
              <div key={side} style={{ flex: '1 1 16rem' }}>
                <label className="form-label" htmlFor={`${fid}-${side}`}>{side === 'before' ? 'Before' : 'After'}</label>
                <select
                  id={`${fid}-${side}`}
                  className="form-select"
                  value={chosen[side] ?? ''}
                  onChange={(e) => setPicked((p) => ({ ...p, [side]: Number(e.target.value) }))}
                >
                  {runs.map((r) => <option key={r.id} value={r.id}>{runLabel(r, path)}</option>)}
                </select>
              </div>
            ))}
          </div>
          {result}
        </>
      )}
    </div>
  );
}

function PastRunForm({ busy, disabled, onRun }: { busy: boolean; disabled: boolean; onRun: (asOf: string) => void }) {
  const id = useId();
  const [asOf, setAsOf] = useState('');
  return (
    <form
      className="toolbar"
      style={{ flexWrap: 'wrap' }}
      onSubmit={(e) => {
        e.preventDefault();
        const moment = localInputToIso(asOf);
        if (moment) onRun(moment);
      }}
    >
      <label htmlFor={id}>As of</label>
      <input
        id={id}
        type="datetime-local"
        className="form-input form-input-sm"
        max={toLocalInputValue(new Date())}
        value={asOf}
        onChange={(e) => setAsOf(e.target.value)}
        style={{ width: 'auto' }}
      />
      <BusyButton type="submit" className="btn btn-sm btn-secondary" busy={busy} busyLabel="Running…" disabled={!asOf || disabled}>
        Run as of this date
      </BusyButton>
      <span className="text-muted" style={{ fontSize: '0.85em' }}>Uses the route tables and configuration backups kept from then.</span>
    </form>
  );
}

function RunList({ path, openRun, onOpen }: { path: SavedPath; openRun: number | null; onOpen: (id: number | null) => void }) {
  const query = useSavedPathRuns(path.id);
  if (query.error && !query.data) return <QueryError what="runs" query={query} />;
  if (query.isPending) return <LoadingState />;
  const runs = query.data?.runs ?? [];
  if (runs.length === 0) return <EmptyState compact message="No runs yet." />;
  return (
    <DataTable aria-label="Runs" compact>
      <thead>
        <tr><th>Run</th><th>Verdict</th><th>Same result until</th><th>Times</th><th>Change</th></tr>
      </thead>
      <tbody>
        {runs.map((r) => (
          <tr
            key={r.id}
            className={`row-clickable${r.id === openRun ? ' row-selected' : ''}`}
            aria-selected={r.id === openRun}
            {...clickableProps(() => onOpen(r.id === openRun ? null : r.id), { role: null })}
          >
            <td>{runWhen(r)} {r.id === path.expected_run_id && <Badge size="sm" tone="success">Expected</Badge>}</td>
            <td><Verdict verdict={r.verdict} /></td>
            <td>{r.as_of ? '-' : formatBackendDateTime(r.last_seen_at)}</td>
            <td>{r.run_count}</td>
            <td>{r.changed ? <Badge size="sm" tone="warning">Path changed</Badge> : <span className="text-muted">-</span>}</td>
          </tr>
        ))}
      </tbody>
    </DataTable>
  );
}

/** The hops of one run, as the Path card lists them. */
function RunHops({ path, runId }: { path: SavedPath; runId: number }) {
  const query = useSavedPathRun(path.id, runId);
  if (query.error) return <QueryError what="run" query={query} />;
  if (!query.data) return <LoadingState />;
  const { result, summary } = query.data;
  return (
    <div style={{ marginTop: '0.75rem', fontSize: '0.9em' }}>
      <div><strong>{runLabel(query.data, path)}</strong>: {summary}</div>
      {result.applies && (
        <TraceResult
          result={result}
          query={{ source: path.source, destination: path.destination_app || path.destination, protocol: path.protocol }}
        />
      )}
    </div>
  );
}
