import { type ReactNode, useMemo, useState } from 'react';

import { DataTable } from '@/components/DataTable';
import { StatusBadge } from '@/components/Badge';
import { BusyButton } from '@/components/BusyButton';
import { useDialogs } from '@/components/DialogProvider-context';
import { useRowSelection } from '@/lib/rowSelection';
import { usePendingKeys } from '@/lib/usePendingKeys';
import { useIsAdmin } from '@/api/auth';
import {
  type IpamSource,
  type ReconcileDiff,
  useReconcileDiffs,
  useReconcileRuns,
  useResolveDiff,
  useResolveDiffs,
} from '@/api/ipam';
import { formatBackendDateTime } from '@/lib/datetime';

import { driftBadgeClass, driftLabel } from './helpers';

type DiffResolution = 'accept_plexus' | 'accept_ipam' | 'ignored';

const DIFF_RESOLUTIONS: DiffResolution[] = ['accept_plexus', 'accept_ipam', 'ignored'];

const DRIFT_TYPES = [
  'missing_in_ipam',
  'missing_in_plexus',
  'hostname_mismatch',
  'status_mismatch',
];

interface ReconcileCardProps {
  runs: ReturnType<typeof useReconcileRuns>['data'] extends infer T
    ? T extends { runs: infer R }
      ? R
      : never
    : never;
  diffs: ReturnType<typeof useReconcileDiffs>['data'] extends infer T
    ? T extends { diffs: infer R }
      ? R
      : never
    : never;
  sources: IpamSource[];
  runsError: ReactNode;
  diffsError: ReactNode;
}

export function ReconcileCard({ runs, diffs, sources, runsError, diffsError }: ReconcileCardProps) {
  const { confirm, alert } = useDialogs();
  const resolve = useResolveDiff();
  const resolving = usePendingKeys<string>();
  const sourceById = new Map(sources.map((s) => [s.id, s]));
  const recentRuns = runs.slice(0, 5);
  const resolveMany = useResolveDiffs();
  // Closing a drift is for admins (the routes refuse anyone else): others only read the list.
  const isAdmin = useIsAdmin();
  const [driftType, setDriftType] = useState('');
  const shown = useMemo(
    () => (driftType ? diffs.filter((d) => d.drift_type === driftType) : diffs),
    [diffs, driftType],
  );
  const shownIds = useMemo(() => shown.map((d) => d.id), [shown]);
  const selection = useRowSelection(shownIds);
  const picked = selection.selected.size;

  const handleResolve = (diffId: number, resolution: DiffResolution) =>
    resolving.run(`${diffId}:${resolution}`, async () => {
      try {
        const outcome = await resolve.mutateAsync({ diffId, resolution });
        // A push that went out although someone else closed the drift meanwhile.
        if (outcome?.notice) void alert({ message: outcome.notice });
      } catch (e) {
        void alert({
          message: `Failed to resolve drift: ${(e as Error).message}`,
          variant: 'error',
        });
      }
    });

  const handleResolveSelected = async (resolution: 'accept_ipam' | 'ignored') => {
    // Taken before the dialog, so what is sent is what the dialog counts.
    const chosen = shown.filter((d) => selection.selected.has(d.id));
    const noun = chosen.length === 1 ? 'drift' : 'drifts';
    const ignore = resolution === 'ignored';
    if (
      !(await confirm({
        title: ignore ? 'Ignore drifts' : 'Accept IPAM',
        message: ignore
          ? `Ignore ${chosen.length} ${noun}? They are closed with no action.`
          : `Accept the IPAM record for ${chosen.length} ${noun}? ` +
            'They are closed; inventory hosts are not changed.',
        confirmLabel: `${ignore ? 'Ignore' : 'Accept'} ${chosen.length} ${noun}`,
        confirmVariant: 'primary',
      }))
    )
      return;
    try {
      const outcome = await resolveMany.mutateAsync({
        diffIds: chosen.map((d) => d.id),
        resolution,
      });
      selection.deselect(outcome.results.filter((r) => r.ok).map((r) => r.diff_id));
      if (outcome.failed > 0) {
        const addressById = new Map(chosen.map((d) => [d.id, d.address]));
        const failures = outcome.results.filter((r) => !r.ok);
        const lines = failures
          .slice(0, 5)
          .map((r) => `${addressById.get(r.diff_id) ?? r.diff_id}: ${r.error}`);
        if (failures.length > lines.length) lines.push(`and ${failures.length - lines.length} more`);
        void alert({
          message:
            `Resolved ${outcome.resolved} of ${chosen.length} ${noun}. ` +
            `Not resolved: ${lines.join('; ')}`,
          variant: 'error',
        });
      }
    } catch (e) {
      void alert({
        message: `Failed to resolve drifts: ${(e as Error).message}`,
        variant: 'error',
      });
    }
  };

  const handlePush = async (diff: ReconcileDiff, sourceName: string) => {
    const hostname = diff.plexus_state?.hostname || '';
    const overwrites = diff.drift_type !== 'missing_in_ipam';
    if (
      !(await confirm({
        title: 'Push to IPAM',
        message:
          `Push the Plexus record for ${diff.address}${hostname ? ` (hostname "${hostname}")` : ''} ` +
          `to the external IPAM source "${sourceName}"?` +
          (overwrites
            ? ' This overwrites the DNS name that source holds for this address.'
            : ' This creates the allocation in that source.'),
        confirmLabel: 'Push',
        confirmVariant: overwrites ? 'danger' : 'primary',
      }))
    )
      return;
    await handleResolve(diff.id, 'accept_plexus');
  };

  return (
    <div className="card">
      <div style={{ marginBottom: '0.75rem' }}>
        <h3 style={{ margin: 0 }}>Reconciliation</h3>
        <div
          className="text-muted"
          style={{ fontSize: '0.85em', marginTop: '0.2rem' }}
        >
          Detects drift between Plexus inventory and external IPAM allocations.
        </div>
      </div>

      <div style={{ marginBottom: '0.75rem' }}>
        {runsError ? (
          runsError
        ) : recentRuns.length === 0 ? (
          <div className="text-muted" style={{ fontSize: '0.85em' }}>
            No reconciliation runs yet. Click "Reconcile" on a source to start.
          </div>
        ) : (
          <>
            <div
              style={{
                fontWeight: 600,
                marginBottom: '0.4rem',
                fontSize: '0.9em',
              }}
            >
              Recent Runs
            </div>
            <DataTable compact>
              <thead>
                <tr>
                  <th>Source</th>
                  <th>Started</th>
                  <th>Status</th>
                  <th>Drifts</th>
                  <th>Resolved</th>
                </tr>
              </thead>
              <tbody>
                {recentRuns.map((run) => {
                  const src = sourceById.get(run.source_id);
                  return (
                    <tr key={run.id}>
                      <td>{src ? src.name : `Source #${run.source_id}`}</td>
                      <td>
                        {formatBackendDateTime(run.started_at, 'Never')}
                        {run.triggered_by === 'schedule' && (
                          <span className="badge badge-secondary" style={{ marginLeft: '0.4rem' }}>
                            Scheduled
                          </span>
                        )}
                      </td>
                      <td>
                        <StatusBadge status={run.status} />
                      </td>
                      <td>{run.diff_count ?? 0}</td>
                      <td>{run.resolved_count ?? 0}</td>
                    </tr>
                  );
                })}
              </tbody>
            </DataTable>
          </>
        )}
      </div>

      {diffsError ? (
        diffsError
      ) : diffs.length === 0 ? (
        <div className="text-muted" style={{ fontSize: '0.85em' }}>
          No open drifts.
        </div>
      ) : (
        <>
          <div
            style={{
              fontWeight: 600,
              marginBottom: '0.4rem',
              fontSize: '0.9em',
            }}
          >
            Open Drifts ({driftType ? `${shown.length} of ${diffs.length}` : diffs.length})
          </div>
          <div
            style={{
              display: 'flex',
              flexWrap: 'wrap',
              alignItems: 'center',
              gap: '0.5rem',
              marginBottom: '0.5rem',
            }}
          >
            <select
              className="form-select"
              style={{ width: 'auto' }}
              aria-label="Filter by drift type"
              value={driftType}
              onChange={(e) => setDriftType(e.target.value)}
            >
              <option value="">All drift types</option>
              {DRIFT_TYPES.map((type) => (
                <option key={type} value={type}>
                  {driftLabel(type)}
                </option>
              ))}
            </select>
            {isAdmin && (
              <>
                <BusyButton
                  className="btn btn-secondary btn-sm"
                  busy={resolveMany.isPending && resolveMany.variables?.resolution === 'accept_ipam'}
                  disabled={picked === 0 || resolveMany.isPending}
                  onClick={() => void handleResolveSelected('accept_ipam')}
                >
                  Accept IPAM for selected ({picked})
                </BusyButton>
                <BusyButton
                  className="btn btn-secondary btn-sm"
                  busy={resolveMany.isPending && resolveMany.variables?.resolution === 'ignored'}
                  disabled={picked === 0 || resolveMany.isPending}
                  onClick={() => void handleResolveSelected('ignored')}
                >
                  Ignore selected ({picked})
                </BusyButton>
              </>
            )}
          </div>
          {shown.length === 0 && (
            <div className="text-muted" style={{ fontSize: '0.85em' }}>
              No open drifts of this type.
            </div>
          )}
          <DataTable compact>
            <thead>
              <tr>
                {isAdmin && (
                  <th>
                    <input
                      type="checkbox"
                      aria-label="Select all listed drifts"
                      checked={selection.header === 'all'}
                      ref={(el) => {
                        if (el) el.indeterminate = selection.header === 'some';
                      }}
                      disabled={shown.length === 0 || resolveMany.isPending}
                      onChange={(e) => selection.toggleAll(e.target.checked)}
                    />
                  </th>
                )}
                <th>Address</th>
                <th>Drift</th>
                <th>Source</th>
                <th>Plexus</th>
                <th>IPAM</th>
                {isAdmin && <th></th>}
              </tr>
            </thead>
            <tbody>
              {shown.map((diff) => {
                const src = sourceById.get(diff.source_id);
                const plexusHost = diff.plexus_state?.hostname || '';
                const ipamHost = diff.ipam_state?.dns_name || '';
                const ipamStatus = diff.ipam_state?.status || '';
                const pushAvailable =
                  src?.push_enabled && diff.drift_type !== 'missing_in_plexus';
                const isResolving = (r: DiffResolution) => resolving.isPending(`${diff.id}:${r}`);
                const rowBusy =
                  DIFF_RESOLUTIONS.some(isResolving) ||
                  (resolveMany.isPending && selection.selected.has(diff.id));
                return (
                  <tr key={diff.id}>
                    {isAdmin && (
                      <td>
                        <input
                          type="checkbox"
                          aria-label={`Select ${driftLabel(diff.drift_type)} for ${diff.address}`}
                          checked={selection.selected.has(diff.id)}
                          disabled={resolveMany.isPending}
                          onChange={(e) => selection.toggle(diff.id, e.target.checked)}
                        />
                      </td>
                    )}
                    <td>
                      <code>{diff.address}</code>
                    </td>
                    <td>
                      <span
                        className={`badge ${driftBadgeClass(diff.drift_type)}`}
                      >
                        {driftLabel(diff.drift_type)}
                      </span>
                    </td>
                    <td>{src ? src.name : `Source #${diff.source_id}`}</td>
                    <td>{plexusHost || '-'}</td>
                    <td>
                      {ipamHost || '-'}
                      {ipamStatus && (
                        <span className="text-muted"> ({ipamStatus})</span>
                      )}
                    </td>
                    {isAdmin && (
                    <td>
                      <div className="table-actions">
                        {pushAvailable && src && (
                          <BusyButton
                            className="btn btn-secondary btn-sm"
                            busy={isResolving('accept_plexus')}
                            disabled={rowBusy}
                            onClick={() => void handlePush(diff, src.name)}
                          >
                            Push to IPAM
                          </BusyButton>
                        )}
                        <BusyButton
                          className="btn btn-secondary btn-sm"
                          busy={isResolving('accept_ipam')}
                          disabled={rowBusy}
                          onClick={() => void handleResolve(diff.id, 'accept_ipam')}
                        >
                          Accept IPAM
                        </BusyButton>
                        <BusyButton
                          className="btn btn-secondary btn-sm"
                          busy={isResolving('ignored')}
                          disabled={rowBusy}
                          onClick={() => void handleResolve(diff.id, 'ignored')}
                        >
                          Ignore
                        </BusyButton>
                      </div>
                    </td>
                    )}
                  </tr>
                );
              })}
            </tbody>
          </DataTable>
        </>
      )}
    </div>
  );
}
