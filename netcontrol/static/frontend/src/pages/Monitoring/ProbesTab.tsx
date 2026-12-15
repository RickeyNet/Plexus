import { useMemo, useState } from 'react';

import { useAuthStatus } from '@/api/auth';
import { useDeleteProbe, useProbes, useRunProbe, type Probe } from '@/api/serviceMonitoring';
import { BusyButton } from '@/components/BusyButton';
import { DataTable } from '@/components/DataTable';
import { DeleteButton } from '@/components/DeleteButton';
import { DeviceLink } from '@/components/DeviceLink';
import { useDialogs } from '@/components/DialogProvider-context';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { useConfirmDelete } from '@/components/useConfirmDelete';
import { clickableProps } from '@/lib/clickable';
import { formatBackendDate, formatBackendDateTime, formatInterval } from '@/lib/datetime';
import { parseDetailId, PROBE_PARAM } from '@/lib/serviceMonitoringPaths';
import { useDetailParam } from '@/lib/useLinkedParam';
import { usePendingKeys } from '@/lib/usePendingKeys';

import { INACTIVE_OPACITY } from './helpers';
import { AppVersionLine } from './ProbeAppFacts';
import { ProbeFormModal } from './ProbeFormModal';
import { ProbeDetailFromUrl } from './ProbeResultsModal';
import { certExpiryState, probeReasonLine, probeTargetText, probeTypeLabel } from './probes';
import { formatLossPct, formatMs, sortByStatus } from './serviceMonitoring';
import { AdminManagedNote, ReasonLine, RowActions, StatusCell } from './ServiceMonitoringParts';

function CertCell({ probe }: { probe: Probe }) {
  const state = certExpiryState(probe);
  if (!state) return <span className="text-muted">-</span>;
  const color = state === 'expired' ? 'var(--danger)' : state === 'soon' ? 'var(--warning)' : undefined;
  return (
    <span
      style={{ color, fontWeight: state === 'ok' ? undefined : 600 }}
      title={`Certificate expires ${formatBackendDateTime(probe.cert_expires_at)}`}
    >
      {formatBackendDate(probe.cert_expires_at)}
      {state === 'expired' && ' (expired)'}
      {state === 'soon' && ' (soon)'}
    </span>
  );
}

export function ProbesTab() {
  // The server sends traffic to the targets of probes, so creating,
  // changing, deleting, testing and running one is admin only.
  const isAdmin = useAuthStatus().data?.role === 'admin';
  const { alert } = useDialogs();
  const confirmDelete = useConfirmDelete();
  const query = useProbes();
  const del = useDeleteProbe();
  const run = useRunProbe();
  const running = usePendingKeys<number>();
  const deleting = usePendingKeys<number>();
  // A probe's detail is `?probe=<id>`, so it has a URL and Back closes it.
  const detail = useDetailParam(PROBE_PARAM, parseDetailId);
  const [editing, setEditing] = useState<Probe | null>(null);
  const [creating, setCreating] = useState(false);

  const probes = useMemo(() => sortByStatus(query.data?.probes ?? []), [query.data]);

  function handleRun(p: Probe) {
    return running.run(p.id, async () => {
      try {
        await run.mutateAsync(p.id);
      } catch (e) {
        void alert({ message: (e as Error).message, variant: 'error' });
      }
    });
  }

  function handleDelete(p: Probe) {
    return deleting.run(p.id, () => confirmDelete('probe', p.name, () => del.mutateAsync(p.id)));
  }

  return (
    <div className="stack stack-sm">
      <div className="toolbar" style={{ justifyContent: 'space-between', flexWrap: 'wrap' }}>
        <p className="text-muted" style={{ margin: 0, fontSize: '0.85em', flex: '1 1 20rem' }}>
          A probe checks a web page (HTTP), a TCP port, a DNS answer, ping (ICMP) or an application&apos;s own API
          (Home Assistant, Jellyfin) from the Plexus server on a schedule, and raises an alert after the set number
          of failed checks in a row.
        </p>
        {isAdmin && <button className="btn btn-primary" onClick={() => setCreating(true)}>+ Add probe</button>}
      </div>
      {!isAdmin && <AdminManagedNote />}

      {query.error && !query.data ? (
        <QueryError what="probes" query={query} />
      ) : query.isPending ? (
        <LoadingState />
      ) : probes.length === 0 ? (
        <EmptyState message="No probes defined" description={isAdmin ? 'Add a probe to check a URL, port, DNS name or address.' : undefined} />
      ) : (
        <DataTable aria-label="Probes">
          <thead>
            <tr>
              <th>Name</th>
              <th>Type</th>
              <th>Target</th>
              <th>Host</th>
              <th>Status</th>
              <th>Latency</th>
              <th>Last detail</th>
              <th>Certificate</th>
              <th>Interval</th>
              <th>Enabled</th>
              {isAdmin && <th aria-label="Actions" />}
            </tr>
          </thead>
          <tbody>
            {probes.map((p) => (
              <tr key={p.id} className="row-clickable" {...clickableProps(() => detail.open(p.id), { role: null })}>
                <td style={{ opacity: p.enabled ? 1 : INACTIVE_OPACITY }}><strong>{p.name}</strong></td>
                <td>{probeTypeLabel(p.probe_type, p.options?.app)}</td>
                <td style={{ wordBreak: 'break-all' }}>
                  <code>{probeTargetText(p)}</code>
                  {p.poller_id != null && <div className="text-muted" style={{ fontSize: '0.8em' }}>From {p.poller_name ?? 'a remote poller'}</div>}
                </td>
                <td onClick={(e) => e.stopPropagation()}>{p.host_id != null ? <DeviceLink hostId={p.host_id} name={p.hostname} /> : '-'}</td>
                <td>
                  <StatusCell status={p.status} since={p.status_since} />
                  <ReasonLine text={probeReasonLine(p)} />
                </td>
                <td>
                  {formatMs(p.last_latency_ms)}
                  {p.probe_type === 'icmp' && p.last_packet_loss_pct != null && (
                    <span className="text-muted" style={{ marginLeft: '0.3rem' }}>({formatLossPct(p.last_packet_loss_pct)} loss)</span>
                  )}
                </td>
                <td style={{ maxWidth: '18rem' }}>
                  <span className="text-muted">{p.last_detail || '-'}</span>
                  {p.probe_type === 'app' && <AppVersionLine app={p.app} />}
                </td>
                <td><CertCell probe={p} /></td>
                <td>{formatInterval(p.interval_seconds)}</td>
                <td>{p.enabled ? 'Yes' : 'No'}</td>
                {isAdmin && (
                  <RowActions>
                    {p.poller_id == null && (
                      <BusyButton className="btn btn-sm btn-secondary" busy={running.isPending(p.id)} busyLabel="Running…" onClick={() => void handleRun(p)}>
                        Run now
                      </BusyButton>
                    )}
                    <button className="btn btn-sm btn-secondary" onClick={() => setEditing(p)}>Edit</button>
                    <DeleteButton busy={deleting.isPending(p.id)} aria-label={`Delete probe ${p.name}`} onClick={() => void handleDelete(p)} />
                  </RowActions>
                )}
              </tr>
            ))}
          </tbody>
        </DataTable>
      )}

      <ProbeDetailFromUrl id={detail.value} probes={probes} ready={query.data != null} onClose={detail.close} />
      {(creating || editing) && (
        <ProbeFormModal
          key={editing?.id ?? 'new'}
          probe={editing}
          onClose={() => { setEditing(null); setCreating(false); }}
        />
      )}
    </div>
  );
}
