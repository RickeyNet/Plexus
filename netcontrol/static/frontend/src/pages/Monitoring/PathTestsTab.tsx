import { useMemo, useState } from 'react';

import { useAuthStatus } from '@/api/auth';
import { useDeletePathTest, usePathTests, useRunPathTest, type PathTest } from '@/api/serviceMonitoring';
import { BusyButton } from '@/components/BusyButton';
import { Callout } from '@/components/Callout';
import { DataTable } from '@/components/DataTable';
import { DeleteButton } from '@/components/DeleteButton';
import { DeviceLink } from '@/components/DeviceLink';
import { useDialogs } from '@/components/DialogProvider-context';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { useConfirmDelete } from '@/components/useConfirmDelete';
import { clickableProps } from '@/lib/clickable';
import { formatBackendDateTime } from '@/lib/datetime';
import { parseDetailId, PATH_TEST_PARAM } from '@/lib/serviceMonitoringPaths';
import { useDetailParam } from '@/lib/useLinkedParam';
import { usePendingKeys } from '@/lib/usePendingKeys';

import { INACTIVE_OPACITY } from './helpers';
import { PathTestDetailFromUrl } from './PathTestDetailModal';
import { PathTestFormModal } from './PathTestFormModal';
import { pathTestReasonLine, RUN_BUSY_LABEL } from './pathTests';
import { formatMs, sortByStatus } from './serviceMonitoring';
import { AdminManagedNote, ReasonLine, RowActions, StatusCell } from './ServiceMonitoringParts';

export function PathTestsTab() {
  // The server sends traffic to a path test's target, so creating, changing,
  // deleting and running one is admin only.
  const isAdmin = useAuthStatus().data?.role === 'admin';
  const { alert } = useDialogs();
  const confirmDelete = useConfirmDelete();
  const query = usePathTests();
  const del = useDeletePathTest();
  const run = useRunPathTest();
  const running = usePendingKeys<number>();
  const deleting = usePendingKeys<number>();
  // A path test's detail is `?path_test=<id>`, so it has a URL and Back closes it.
  const detail = useDetailParam(PATH_TEST_PARAM, parseDetailId);
  const [editing, setEditing] = useState<PathTest | null>(null);
  const [creating, setCreating] = useState(false);

  const tests = useMemo(() => sortByStatus(query.data?.path_tests ?? []), [query.data]);

  function handleRun(t: PathTest) {
    return running.run(t.id, async () => {
      try {
        await run.mutateAsync(t.id);
      } catch (e) {
        void alert({ message: (e as Error).message, variant: 'error' });
      }
    });
  }

  function handleDelete(t: PathTest) {
    return deleting.run(t.id, () => confirmDelete('path test', t.name, () => del.mutateAsync(t.id)));
  }

  return (
    <div className="stack stack-sm">
      <div className="toolbar" style={{ justifyContent: 'space-between', flexWrap: 'wrap' }}>
        <p className="text-muted" style={{ margin: 0, fontSize: '0.85em', flex: '1 1 20rem' }}>
          A path test runs a traceroute from the Plexus server to a target on a schedule and keeps every run with
          its hops. It can alert when the target is not reached, when the path changes (confirmed by two runs) and
          when the round trip time stays high.
        </p>
        {isAdmin && <button className="btn btn-primary" onClick={() => setCreating(true)}>+ Add path test</button>}
      </div>
      {!isAdmin && <AdminManagedNote />}
      {query.data && !query.data.supported && (
        <Callout tone="warning" title="Path tests cannot run on this server">
          {query.data.unsupported_reason || 'The server cannot run a traceroute on its platform.'} Tests can still be
          defined; each run ends with the status error.
        </Callout>
      )}

      {query.error && !query.data ? (
        <QueryError what="path tests" query={query} />
      ) : query.isPending ? (
        <LoadingState />
      ) : tests.length === 0 ? (
        <EmptyState message="No path tests defined" description={isAdmin ? 'Add a path test to trace the route to a target on a schedule.' : undefined} />
      ) : (
        <DataTable aria-label="Path tests">
          <thead>
            <tr>
              <th>Name</th>
              <th>Target</th>
              <th>Protocol</th>
              <th>Status</th>
              <th>Hops</th>
              <th>Round trip</th>
              <th>Last run</th>
              <th>Last path change</th>
              <th>Enabled</th>
              {isAdmin && <th aria-label="Actions" />}
            </tr>
          </thead>
          <tbody>
            {tests.map((t) => (
              <tr key={t.id} className="row-clickable" {...clickableProps(() => detail.open(t.id), { role: null })}>
                <td style={{ opacity: t.enabled ? 1 : INACTIVE_OPACITY }}>
                  <strong>{t.name}</strong>
                  {t.host_id != null && (
                    <div style={{ fontSize: '0.8em' }} onClick={(e) => e.stopPropagation()}>
                      <DeviceLink hostId={t.host_id} name={t.hostname} />
                    </div>
                  )}
                </td>
                <td>
                  <code>{t.target}</code>
                  {t.poller_id != null && <div className="text-muted" style={{ fontSize: '0.8em' }}>From {t.poller_name ?? 'a remote poller'}</div>}
                </td>
                <td>{t.protocol === 'udp' ? `UDP ${t.port ?? ''}`.trim() : 'ICMP'}</td>
                <td>
                  <StatusCell status={t.status} since={t.status_since} />
                  <ReasonLine text={pathTestReasonLine(t)} />
                </td>
                <td>{t.last_hop_count ?? '-'}</td>
                <td>{formatMs(t.last_rtt_ms)}</td>
                <td>{formatBackendDateTime(t.last_run_at)}</td>
                <td>{t.last_changed_at ? formatBackendDateTime(t.last_changed_at) : 'Never'}</td>
                <td>{t.enabled ? 'Yes' : 'No'}</td>
                {isAdmin && (
                  <RowActions>
                    {t.poller_id == null && (
                      <BusyButton className="btn btn-sm btn-secondary" busy={running.isPending(t.id)} busyLabel={RUN_BUSY_LABEL} onClick={() => void handleRun(t)}>
                        Run now
                      </BusyButton>
                    )}
                    <button className="btn btn-sm btn-secondary" onClick={() => setEditing(t)}>Edit</button>
                    <DeleteButton busy={deleting.isPending(t.id)} aria-label={`Delete path test ${t.name}`} onClick={() => void handleDelete(t)} />
                  </RowActions>
                )}
              </tr>
            ))}
          </tbody>
        </DataTable>
      )}

      <PathTestDetailFromUrl id={detail.value} tests={tests} ready={query.data != null} onClose={detail.close} />
      {(creating || editing) && (
        <PathTestFormModal
          key={editing?.id ?? 'new'}
          test={editing}
          onClose={() => { setEditing(null); setCreating(false); }}
        />
      )}
    </div>
  );
}
