import { useMemo, useState } from 'react';
import { useSearchParams } from 'react-router';

import { useAuthStatus } from '@/api/auth';
import { COMMAND_RUN_PAGE, useCommandCatalog, useCommandRuns } from '@/api/commandRuns';
import { StatusBadge } from '@/components/Badge';
import { BusyButton } from '@/components/BusyButton';
import { DataTable } from '@/components/DataTable';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { formatBackendDateTime } from '@/lib/datetime';
import { useRowSelection } from '@/lib/rowSelection';
import { parseDetailId } from '@/lib/serviceMonitoringPaths';
import { canWriteFeature } from '@/lib/tabGating';

import { CommandRunCompare } from './CommandRunCompare';
import { runCommands, runCounts, runTarget, runTitle } from './commandRuns';
import { CommandRunView } from './CommandRunView';
import { RunCommandsModal } from './RunCommandsModal';

/** The most runs GET /api/command-runs returns in one call. */
const RUN_LIST_MAX = 200;

/**
 * Show Commands: the runs, one run's output (`?run=<id>`) or two runs side
 * by side (`?run=<earlier>&compare=<later>`).
 */
export function CommandsTab() {
  const [params, setParams] = useSearchParams();
  const runId = parseDetailId(params.get('run'));
  const compareId = parseDetailId(params.get('compare'));
  const back = () => setParams({});

  if (runId != null && compareId != null) {
    return <CommandRunCompare key={`${runId}-${compareId}`} baseId={runId} otherId={compareId} onBack={back} />;
  }
  if (runId != null) return <CommandRunView key={runId} runId={runId} onBack={back} />;
  return (
    <RunList
      onOpen={(id) => setParams({ run: String(id) })}
      onCompare={(earlier, later) => setParams({ run: String(earlier), compare: String(later) })}
    />
  );
}

function RunList({ onOpen, onCompare }: {
  onOpen: (id: number) => void;
  onCompare: (earlier: number, later: number) => void;
}) {
  const { data: auth } = useAuthStatus();
  const [limit, setLimit] = useState(COMMAND_RUN_PAGE);
  const runsQuery = useCommandRuns(limit);
  const catalog = useCommandCatalog().data;
  const [showRun, setShowRun] = useState(false);
  const runs = runsQuery.data;
  const ids = useMemo(() => (runs ?? []).map((r) => r.id), [runs]);
  const selection = useRowSelection(ids);
  // Ids grow with time: the lower one is the earlier run.
  const [earlier, later, ...more] = [...selection.selected].sort((a, b) => a - b);
  const isPair = earlier !== undefined && later !== undefined && more.length === 0;

  return (
    <div className="stack">
      <div className="toolbar">
        <button
          type="button"
          className="btn btn-secondary"
          disabled={!isPair}
          onClick={() => { if (isPair) onCompare(earlier, later); }}
        >
          Compare Runs
        </button>
        <span className="text-muted" aria-live="polite" style={{ fontSize: '0.85rem' }}>
          {isPair ? '' : 'Select two runs to compare them'}
        </span>
        <span className="toolbar-spacer" />
        {canWriteFeature('jobs', auth) && (
          <button type="button" className="btn btn-primary" onClick={() => setShowRun(true)}>+ Run Commands</button>
        )}
      </div>

      {runsQuery.isError && !runs ? (
        <QueryError what="command runs" query={runsQuery} />
      ) : !runs ? (
        <LoadingState />
      ) : runs.length === 0 ? (
        <EmptyState
          message="No commands have been run yet"
          description="A run reads show commands from the devices you choose and keeps the output of each."
        />
      ) : (
        <DataTable>
          <thead>
            <tr>
              <th><span className="sr-only">Select</span></th>
              <th>Run</th>
              <th>Devices</th>
              <th>Commands</th>
              <th>Started</th>
              <th>Status</th>
              <th><span className="sr-only">Actions</span></th>
            </tr>
          </thead>
          <tbody>
            {runs.map((run) => (
              <tr key={run.id}>
                <td>
                  <input
                    type="checkbox"
                    aria-label={`Select ${runTitle(run)}`}
                    checked={selection.selected.has(run.id)}
                    onChange={(e) => selection.toggle(run.id, e.target.checked)}
                  />
                </td>
                <td>{runTitle(run)}</td>
                <td>{runTarget(run)}</td>
                <td>{runCommands(run, catalog)}</td>
                <td>
                  {formatBackendDateTime(run.created_at)}
                  <div className="text-muted" style={{ fontSize: '0.85rem' }}>by {run.created_by}</div>
                </td>
                <td>
                  <StatusBadge status={run.status} size="sm" />
                  <div className="text-muted" style={{ fontSize: '0.85rem' }}>{runCounts(run)}</div>
                </td>
                <td style={{ textAlign: 'right' }}>
                  <button type="button" className="btn btn-sm btn-secondary" style={{ whiteSpace: 'nowrap' }} onClick={() => onOpen(run.id)}>View Run</button>
                </td>
              </tr>
            ))}
          </tbody>
        </DataTable>
      )}

      {runs && runs.length >= limit && limit < RUN_LIST_MAX && (
        <div>
          <BusyButton
            className="btn btn-sm btn-secondary"
            busy={runsQuery.isPlaceholderData}
            onClick={() => setLimit((l) => Math.min(l + COMMAND_RUN_PAGE, RUN_LIST_MAX))}
          >
            Load older runs
          </BusyButton>
        </div>
      )}

      {showRun && <RunCommandsModal onClose={() => setShowRun(false)} onStarted={onOpen} />}
    </div>
  );
}
