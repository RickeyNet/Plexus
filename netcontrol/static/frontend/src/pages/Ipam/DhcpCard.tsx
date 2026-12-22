import { type ReactNode, useState } from 'react';

import { DataTable } from '@/components/DataTable';
import { StatusBadge } from '@/components/Badge';
import { BusyButton } from '@/components/BusyButton';
import { useDialogs } from '@/components/DialogProvider-context';
import { KebabMenu, MenuItem, MenuSeparator } from '@/components/Menu';
import { usePendingKeys } from '@/lib/usePendingKeys';
import { useIsAdmin } from '@/api/auth';
import {
  type DhcpServer,
  useDeleteDhcpServer,
  useDhcpCorrelation,
  useDhcpExhaustion,
  useSyncDhcpServer,
} from '@/api/ipam';
import { formatBackendDateTime } from '@/lib/datetime';

import { DhcpRangeConflicts } from './DhcpRangeConflicts';
import { DhcpServerDialog } from './DhcpServerDialog';
import { DhcpSyncSchedule } from './DhcpSyncSchedule';
import { isCollectionFed, providerLabel } from './helpers';

interface DhcpCardProps {
  servers: DhcpServer[];
  serversError: ReactNode;
  exhaustionError: ReactNode;
  correlationError: ReactNode;
  exhaustion: NonNullable<ReturnType<typeof useDhcpExhaustion>['data']>;
  correlation: NonNullable<ReturnType<typeof useDhcpCorrelation>['data']>;
  onAdd: () => void;
  onEdit: (s: DhcpServer) => void;
}

export function DhcpCard({
  servers,
  serversError,
  exhaustionError,
  correlationError,
  exhaustion,
  correlation,
  onAdd,
  onEdit,
}: DhcpCardProps) {
  const { confirm, alert } = useDialogs();
  const isAdmin = useIsAdmin();
  const sync = useSyncDhcpServer();
  const remove = useDeleteDhcpServer();
  const syncing = usePendingKeys<number>();
  const [openId, setOpenId] = useState<number | null>(null);
  // Looked up each render, so the dialog shows the latest sync and closes if the server goes.
  const openServer = servers.find((s) => s.id === openId);

  const handleSync = (id: number) =>
    syncing.run(id, async () => {
      try {
        await sync.mutateAsync(id);
      } catch (e) {
        void alert({
          message: `DHCP sync failed: ${(e as Error).message}`,
          variant: 'error',
        });
      }
    });

  const handleDelete = async (id: number, name: string) => {
    if (
      !(await confirm({
        title: 'Delete DHCP server',
        message: `Delete DHCP server "${name}" and all cached scope/lease data?`,
        confirmLabel: 'Delete',
      }))
    )
      return;
    remove.mutate(id, {
      onError: (e) => {
        void alert({ message: (e as Error).message, variant: 'error' });
      },
    });
  };

  const exhaustedRows = [...exhaustion.exhausted, ...exhaustion.near_exhaustion];
  const unknown = correlation.unknown ?? [];

  return (
    <div className="card">
      <div
        style={{
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center',
          gap: '0.75rem',
          marginBottom: '0.75rem',
          flexWrap: 'wrap',
        }}
      >
        <div>
          <h3 style={{ margin: 0 }}>DHCP Servers</h3>
          <div
            className="text-muted"
            style={{ fontSize: '0.85em', marginTop: '0.2rem' }}
          >
            Pull scope utilization and active leases from Kea, Windows DHCP, or
            Infoblox. OPNsense firewalls, Cato accounts, and the remote access
            VPNs of Appgate, Cisco FMC, Palo Alto Panorama and Meraki sources
            add the addresses in use with every collection of their Map source.
          </div>
        </div>
        {isAdmin && (
          <button type="button" className="btn btn-secondary btn-sm" onClick={onAdd}>
            + Add DHCP Server
          </button>
        )}
      </div>

      <DhcpSyncSchedule />

      <div style={{ marginBottom: '0.75rem' }}>
        {serversError ? (
          serversError
        ) : servers.length === 0 ? (
          <div className="text-muted" style={{ fontSize: '0.9em' }}>
            No DHCP servers configured.{' '}
            {isAdmin ? 'Add one' : 'An admin can add one'} to begin pulling scope
            utilization and lease data.
          </div>
        ) : (
          <DataTable>
            <thead>
              <tr>
                <th>Provider</th>
                <th>Name</th>
                <th>Status</th>
                <th>Scopes</th>
                <th>Leases</th>
                <th>Last Sync</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              {servers.map((s) => (
                <tr key={s.id}>
                  <td>{providerLabel(s.provider)}</td>
                  <td>
                    <button type="button" className="btn-link" onClick={() => setOpenId(s.id)}>
                      {s.name}
                    </button>
                    {!s.enabled && (
                      <span
                        className="badge badge-warning"
                        style={{ marginLeft: '0.4rem' }}
                      >
                        disabled
                      </span>
                    )}
                  </td>
                  <td>
                    <StatusBadge status={s.last_sync_status || 'never'} />
                    {s.last_sync_message && (
                      <div className="text-muted" style={{ fontSize: '0.8em' }}>
                        {s.last_sync_message}
                      </div>
                    )}
                  </td>
                  <td>{s.scope_count ?? 0}</td>
                  <td>{s.lease_count ?? 0}</td>
                  <td>{formatBackendDateTime(s.last_sync_at, 'Never')}</td>
                  <td style={{ textAlign: 'right', whiteSpace: 'nowrap' }}>
                    {isCollectionFed(s.provider) ? (
                      <span className="text-muted" style={{ fontSize: '0.85em' }}>
                        Updated by its Map source
                      </span>
                    ) : isAdmin ? (
                      <BusyButton
                        className="btn btn-secondary btn-sm"
                        onClick={() => void handleSync(s.id)}
                        busy={syncing.isPending(s.id)}
                      >
                        Sync
                      </BusyButton>
                    ) : null}
                    {isAdmin && (
                      <span style={{ marginLeft: '0.3rem' }}>
                        <KebabMenu label={`Actions for ${s.name}`}>
                          <MenuItem onSelect={() => onEdit(s)}>Edit</MenuItem>
                          <MenuSeparator />
                          <MenuItem danger onSelect={() => handleDelete(s.id, s.name)}>
                            Delete
                          </MenuItem>
                        </KebabMenu>
                      </span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </DataTable>
        )}
      </div>

      {exhaustionError && <div style={{ marginBottom: '0.75rem' }}>{exhaustionError}</div>}
      {exhaustedRows.length > 0 && (
        <div style={{ marginBottom: '0.75rem' }}>
          <div style={{ fontWeight: 600, marginBottom: '0.4rem' }}>
            Scope Utilization Alerts
          </div>
          <DataTable>
            <thead>
              <tr>
                <th>Subnet</th>
                <th>Name</th>
                <th>Used</th>
                <th>Utilization</th>
              </tr>
            </thead>
            <tbody>
              {exhaustedRows.map((s) => (
                <tr key={`${s.subnet}-${s.name ?? ''}`}>
                  <td>{s.subnet}</td>
                  <td>{s.name || ''}</td>
                  <td>
                    {s.used_addresses}/{s.total_addresses}
                  </td>
                  <td>
                    <span
                      style={{
                        color: s.exhausted
                          ? 'var(--danger)'
                          : 'var(--warning)',
                        fontWeight: 600,
                      }}
                    >
                      {s.utilization_pct}%
                    </span>{' '}
                    {s.exhausted ? (
                      <span
                        className="badge badge-danger"
                        style={{ marginLeft: '0.4rem' }}
                      >
                        EXHAUSTED
                      </span>
                    ) : (
                      <span
                        className="badge badge-warning"
                        style={{ marginLeft: '0.4rem' }}
                      >
                        near
                      </span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </DataTable>
        </div>
      )}

      <DhcpRangeConflicts />

      <div>
        <div style={{ fontWeight: 600, marginBottom: '0.4rem' }}>
          Lease Correlation
        </div>
        {correlationError || (
          <div
            className="text-muted"
            style={{ fontSize: '0.88em', marginBottom: '0.5rem' }}
          >
            {correlation.totals.known} known / {correlation.totals.unknown}{' '}
            unknown leases against devices and IPAM.
          </div>
        )}
        {correlationError ? null : unknown.length === 0 ? (
          <div className="text-muted" style={{ fontSize: '0.85em' }}>
            All leases match a device or an IPAM allocation.
          </div>
        ) : (
          <>
            <DataTable>
              <thead>
                <tr>
                  <th>Address</th>
                  <th>MAC</th>
                  <th>Hostname</th>
                  <th>Scope</th>
                  <th></th>
                </tr>
              </thead>
              <tbody>
                {unknown.slice(0, 25).map((lease, i) => (
                  <tr key={`${lease.address}-${i}`}>
                    <td>{lease.address}</td>
                    <td>{lease.mac_address || ''}</td>
                    <td>{lease.hostname || ''}</td>
                    <td>{lease.scope_subnet || ''}</td>
                    <td>
                      <span className="badge badge-warning">unknown</span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </DataTable>
            {correlation.totals.unknown > 25 && (
              <div
                className="text-muted"
                style={{ fontSize: '0.8em', marginTop: '0.4rem' }}
              >
                …and {correlation.totals.unknown - 25} more.
              </div>
            )}
          </>
        )}
      </div>

      {openServer && (
        <DhcpServerDialog key={openServer.id} server={openServer} onClose={() => setOpenId(null)} />
      )}
    </div>
  );
}
