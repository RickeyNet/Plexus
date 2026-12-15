import { useMemo, useState } from 'react';
import { useSearchParams } from 'react-router';

import { useAuthStatus } from '@/api/auth';
import { STATE_CAPTURE_PAGE, useStateCaptures } from '@/api/stateCaptures';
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
import { runCounts, runTarget } from '@/pages/Jobs/commandRuns';

import { NewCaptureModal } from './NewCaptureModal';
import { captureTitle } from './stateCaptures';
import { StateCaptureCompare, StateCaptureView } from './StateCaptureView';

/** The most captures GET /api/state-captures returns in one call. */
const CAPTURE_LIST_MAX = 200;

/**
 * State Captures: the captures, one of them (`?capture=<id>`) or two side by
 * side (`?capture=<earlier>&compare=<later>`).
 */
export function StateCapturesTab() {
  const [params, setParams] = useSearchParams();
  const captureId = parseDetailId(params.get('capture'));
  const compareId = parseDetailId(params.get('compare'));
  const back = () => setParams({});

  if (captureId != null && compareId != null) {
    return <StateCaptureCompare key={`${captureId}-${compareId}`} beforeId={captureId} afterId={compareId} onBack={back} />;
  }
  if (captureId != null) return <StateCaptureView key={captureId} captureId={captureId} onBack={back} />;
  return (
    <CaptureList
      onOpen={(id) => setParams({ capture: String(id) })}
      onCompare={(earlier, later) => setParams({ capture: String(earlier), compare: String(later) })}
    />
  );
}

function CaptureList({
  onOpen,
  onCompare,
}: {
  onOpen: (id: number) => void;
  onCompare: (earlier: number, later: number) => void;
}) {
  const { data: auth } = useAuthStatus();
  const [limit, setLimit] = useState(STATE_CAPTURE_PAGE);
  const query = useStateCaptures(limit);
  const [showNew, setShowNew] = useState(false);
  const captures = query.data;
  const ids = useMemo(() => (captures ?? []).map((c) => c.id), [captures]);
  const selection = useRowSelection(ids);
  // Ids grow with time: the lower one is the earlier capture.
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
          Compare Captures
        </button>
        <span className="text-muted" aria-live="polite" style={{ fontSize: '0.85rem' }}>
          {isPair ? '' : 'Select two captures to compare them'}
        </span>
        <span className="toolbar-spacer" />
        {canWriteFeature('deployments', auth) && (
          <button type="button" className="btn btn-primary" onClick={() => setShowNew(true)}>+ Capture State</button>
        )}
      </div>

      {query.isError && !captures ? (
        <QueryError what="state captures" query={query} />
      ) : !captures ? (
        <LoadingState />
      ) : captures.length === 0 ? (
        <EmptyState
          message="No state has been captured yet"
          description="A deployment captures the state of its devices before and after the change. Capture it here for a change made by hand."
        />
      ) : (
        <DataTable>
          <thead>
            <tr>
              <th><span className="sr-only">Select</span></th>
              <th>Capture</th>
              <th>Devices</th>
              <th>Started</th>
              <th>Status</th>
              <th><span className="sr-only">Actions</span></th>
            </tr>
          </thead>
          <tbody>
            {captures.map((capture) => (
              <tr key={capture.id}>
                <td>
                  <input
                    type="checkbox"
                    aria-label={`Select ${captureTitle(capture)}`}
                    checked={selection.selected.has(capture.id)}
                    onChange={(e) => selection.toggle(capture.id, e.target.checked)}
                  />
                </td>
                <td>{captureTitle(capture)}</td>
                <td>{runTarget(capture)}</td>
                <td>
                  {formatBackendDateTime(capture.created_at)}
                  <div className="text-muted" style={{ fontSize: '0.85rem' }}>by {capture.created_by}</div>
                </td>
                <td>
                  <StatusBadge status={capture.status} size="sm" />
                  <div className="text-muted" style={{ fontSize: '0.85rem' }}>{runCounts(capture)}</div>
                </td>
                <td style={{ textAlign: 'right' }}>
                  <button
                    type="button"
                    className="btn btn-sm btn-secondary"
                    style={{ whiteSpace: 'nowrap' }}
                    onClick={() => onOpen(capture.id)}
                  >
                    View Capture
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </DataTable>
      )}

      {captures && captures.length >= limit && limit < CAPTURE_LIST_MAX && (
        <div>
          <BusyButton
            className="btn btn-sm btn-secondary"
            busy={query.isPlaceholderData}
            onClick={() => setLimit((l) => Math.min(l + STATE_CAPTURE_PAGE, CAPTURE_LIST_MAX))}
          >
            Load older captures
          </BusyButton>
        </div>
      )}

      {showNew && <NewCaptureModal onClose={() => setShowNew(false)} onStarted={onOpen} />}
    </div>
  );
}
