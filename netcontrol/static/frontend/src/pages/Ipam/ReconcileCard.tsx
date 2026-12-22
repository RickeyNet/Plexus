import { type ReactNode } from 'react';

import { DataTable } from '@/components/DataTable';
import { StatusBadge } from '@/components/Badge';
import { BusyButton } from '@/components/BusyButton';
import { useDialogs } from '@/components/DialogProvider-context';
import { usePendingKeys } from '@/lib/usePendingKeys';
import {
  type IpamSource,
  type ReconcileDiff,
  useReconcileDiffs,
  useReconcileRuns,
  useResolveDiff,
} from '@/api/ipam';
import { formatBackendDateTime } from '@/lib/datetime';

import { driftBadgeClass, driftLabel } from './helpers';

type DiffResolution = 'accept_plexus' | 'accept_ipam' | 'ignored';

const DIFF_RESOLUTIONS: DiffResolution[] = ['accept_plexus', 'accept_ipam', 'ignored'];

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

  const handleResolve = (diffId: number, resolution: DiffResolution) =>
    resolving.run(`${diffId}:${resolution}`, async () => {
      try {
        await resolve.mutateAsync({ diffId, resolution });
      } catch (e) {
        void alert({
          message: `Failed to resolve drift: ${(e as Error).message}`,
          variant: 'error',
        });
      }
    });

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
            Open Drifts ({diffs.length})
          </div>
          <DataTable compact>
            <thead>
              <tr>
                <th>Address</th>
                <th>Drift</th>
                <th>Source</th>
                <th>Plexus</th>
                <th>IPAM</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              {diffs.map((diff) => {
                const src = sourceById.get(diff.source_id);
                const plexusHost = diff.plexus_state?.hostname || '';
                const ipamHost = diff.ipam_state?.dns_name || '';
                const ipamStatus = diff.ipam_state?.status || '';
                const pushAvailable =
                  src?.push_enabled && diff.drift_type !== 'missing_in_plexus';
                const isResolving = (r: DiffResolution) => resolving.isPending(`${diff.id}:${r}`);
                const rowBusy = DIFF_RESOLUTIONS.some(isResolving);
                return (
                  <tr key={diff.id}>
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
