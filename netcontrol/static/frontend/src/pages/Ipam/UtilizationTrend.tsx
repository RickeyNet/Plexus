// The subnet drill-down's Utilization trend: the percent used of each
// snapshot of the subnet in its VRF over time, and (admins) Take snapshot.
import { useMemo } from 'react';

import { useIsAdmin } from '@/api/auth';
import { useIpamSnapshotConfig, useIpamUtilization, useTakeUtilizationSnapshot } from '@/api/ipam';
import { BusyButton } from '@/components/BusyButton';
import { useDialogs } from '@/components/DialogProvider-context';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { formatBackendDateTime } from '@/lib/datetime';
import { TimeSeriesChart } from '@/lib/echart';

import { fillAlertText, forecastText, snapshotScheduleText, snapshotSummary, utilizationPoints } from './addressHistory';

interface Props {
  subnet: string;
  /** The subnet's VRF ('' none). */
  vrf: string;
}

export function UtilizationTrend({ subnet, vrf }: Props) {
  const isAdmin = useIsAdmin();
  const query = useIpamUtilization(subnet, vrf);
  const schedule = snapshotScheduleText(useIpamSnapshotConfig().data?.config);
  const take = useTakeUtilizationSnapshot();
  const { alert } = useDialogs();
  const data = query.data;
  const snapshots = useMemo(() => data?.snapshots ?? [], [data]);
  const points = useMemo(() => utilizationPoints(snapshots), [snapshots]);
  const series = useMemo(() => [{ name: 'In use', data: points, color: 'var(--primary)' }], [points]);
  const latest = snapshots[0];

  const snapshotButton = isAdmin && (
    <BusyButton
      className="btn btn-secondary btn-sm"
      busy={take.isPending}
      busyLabel="Taking snapshot…"
      title="Record this subnet's use now"
      onClick={() =>
        take.mutate(
          { subnet, vrf },
          {
            onError: (e) =>
              void alert({ message: `The snapshot was not taken: ${(e as Error).message} Try again.`, variant: 'error' }),
          },
        )
      }
    >
      Take snapshot
    </BusyButton>
  );

  let body;
  if (query.isError && !data) {
    body = <QueryError what="utilization snapshots" query={query} />;
  } else if (query.isPending) {
    body = <LoadingState text="Loading utilization snapshots…" />;
  } else if (!latest) {
    body = (
      <EmptyState
        compact
        message="No snapshots yet."
        description={
          'A snapshot records the subnet’s use at one moment; the trend draws them over time.' +
          (schedule ? ` ${schedule}` : '') +
          (isAdmin ? ' Take one now to start the trend.' : '')
        }
        action={snapshotButton || undefined}
      />
    );
  } else {
    body = (
      <div className="stack stack-sm">
        {points.length >= 2 ? (
          <TimeSeriesChart series={series} downloadName={`Subnet use ${subnet}${vrf ? ` ${vrf}` : ''}`} unit="%" yMin={0} yMax={100} height={180} />
        ) : (
          <div className="text-muted" style={{ fontSize: '0.9em' }}>
            One snapshot so far; the chart appears from the second.
          </div>
        )}
        <div style={{ fontSize: '0.9em', lineHeight: 1.45 }}>
          <span className="text-muted">Latest, {formatBackendDateTime(latest.captured_at)}: </span>
          {snapshotSummary(latest)}
        </div>
        <div className="text-muted" style={{ fontSize: '0.9em' }}>
          {forecastText(data?.forecast)}
          {schedule ? ` ${schedule}` : ''}
        </div>
      </div>
    );
  }

  return (
    <div>
      <div
        style={{
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center',
          gap: '0.5rem',
          marginBottom: '0.45rem',
        }}
      >
        <div style={{ fontWeight: 600 }}>Utilization trend</div>
        {data?.alert && (
          <span className={`badge ${data.alert.level === 'critical' ? 'badge-danger' : 'badge-warning'}`}>
            {fillAlertText(data.alert)}
          </span>
        )}
        {latest && snapshotButton}
      </div>
      {body}
    </div>
  );
}
