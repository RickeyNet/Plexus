import { useAuthStatus } from '@/api/auth';
import { useForgetIpsecPeer, useIpsecPeers } from '@/api/ipsecPeers';
import { BusyButton } from '@/components/BusyButton';
import { DataTable } from '@/components/DataTable';
import { useDialogs } from '@/components/DialogProvider-context';
import { QueryError } from '@/components/QueryError';
import { canWriteFeature } from '@/lib/tabGating';
import { usePendingKeys } from '@/lib/usePendingKeys';
import { useCanWriteHost } from '@/pages/Configuration/scopeGating';

import { canStopTracking, peerBadge, peerDetail, peerRates, peerSource, stopTracking, visiblePeers } from './ipsecPeers';

const TITLE = <h3 style={{ margin: '0 0 0.5rem', fontSize: '1rem' }}>IPsec peers</h3>;

/**
 * The IPsec peers the Cisco tunnel read tracks on the host (seen up, or in
 * its configuration backup) with their state at the last poll, and "Stop
 * tracking" for a peer removed on purpose. Nothing for a host the read does
 * not apply to, or with no peer.
 */
export function IpsecPeersSection({ hostId }: { hostId: number }) {
  const query = useIpsecPeers(hostId);
  const forget = useForgetIpsecPeer();
  const pending = usePendingKeys<string>();
  const { confirm, alert } = useDialogs();
  const canWriteHost = useCanWriteHost();
  const canWrite = canWriteFeature('monitoring', useAuthStatus().data) && canWriteHost(hostId);

  if (query.isError && !query.data) {
    return (
      <section className="card-inset" style={{ minWidth: 0 }} aria-label="IPsec peers">
        {TITLE}
        <QueryError what="IPsec peers" query={query} />
      </section>
    );
  }
  const peers = visiblePeers(query.data);
  if (peers.length === 0) return null;

  return (
    <section className="card-inset" style={{ minWidth: 0 }} aria-label="IPsec peers">
      {TITLE}
      <DataTable compact aria-label="IPsec peers of this device" maxHeight={280}>
        <thead>
          <tr>
            <th>Peer</th>
            <th>Configured</th>
            <th>Status</th>
            <th>Tunnels</th>
            <th>Traffic</th>
            {canWrite && <th aria-label="Actions" />}
          </tr>
        </thead>
        <tbody>
          {peers.map((p) => {
            const badge = peerBadge(p);
            const detail = peerDetail(p);
            return (
              <tr key={p.peer}>
                <td>
                  <code>{p.peer}</code>
                </td>
                <td>{peerSource(p)}</td>
                <td>
                  <span className={`badge ${badge.tone}`.trim()}>{badge.label}</span>
                  {detail && (
                    <div className="text-muted" style={{ fontSize: '0.85em' }}>
                      {detail}
                    </div>
                  )}
                </td>
                <td>{p.tunnels ?? '-'}</td>
                <td>{peerRates(p)}</td>
                {canWrite && (
                  <td>
                    {canStopTracking(p, canWrite) && (
                      <BusyButton
                        className="btn btn-sm btn-secondary"
                        busy={pending.isPending(p.peer)}
                        busyLabel="Stopping…"
                        disabled={pending.anyPending}
                        aria-label={`Stop tracking IPsec peer ${p.peer}`}
                        onClick={() =>
                          void pending.run(p.peer, () =>
                            stopTracking(p.peer, {
                              confirm,
                              alert,
                              remove: () => forget.mutateAsync({ hostId, peer: p.peer }),
                            }),
                          )
                        }
                      >
                        Stop tracking
                      </BusyButton>
                    )}
                  </td>
                )}
              </tr>
            );
          })}
        </tbody>
      </DataTable>
    </section>
  );
}
