import { useState } from 'react';

import {
  DHCP_LEASE_PAGE_SIZE,
  type DhcpServer,
  useDhcpLeases,
  useDhcpScopes,
} from '@/api/ipam';
import { Callout } from '@/components/Callout';
import { DataTable } from '@/components/DataTable';
import { LoadingState } from '@/components/LoadingState';
import { Modal } from '@/components/Modal';
import { Pager } from '@/components/Pager';
import { QueryError } from '@/components/QueryError';
import { formatBackendDateTime } from '@/lib/datetime';
import { useDebouncedValue } from '@/lib/useDebouncedValue';
import { useFilterOffset } from '@/lib/useFilterOffset';

import { isCollectionFed, leaseExpiry, providerLabel } from './helpers';

/** What is inside one DHCP server: its scopes, and its leases with search and paging. */
export function DhcpServerDialog({ server, onClose }: { server: DhcpServer; onClose: () => void }) {
  // A failed sync sets last_sync_at too, and keeps what the last good one stored.
  const synced = Boolean(server.last_sync_at);
  const failed = server.last_sync_status === 'error';

  return (
    <Modal isOpen onClose={onClose} title={`DHCP server: ${server.name}`} size="large">
      {!synced ? (
        <Callout tone="info">
          This server has never synced, so Plexus has no scopes or leases for it.{' '}
          {isCollectionFed(server.provider)
            ? 'Its Map source updates it with each collection.'
            : 'An administrator can select Sync on its row.'}
        </Callout>
      ) : (
        <>
          <div className="text-muted" style={{ marginBottom: '0.75rem' }}>
            {providerLabel(server.provider)}, last sync{' '}
            {formatBackendDateTime(server.last_sync_at)}
          </div>
          {failed && (
            <Callout tone="warning">
              The last sync failed
              {server.last_sync_message ? `: ${server.last_sync_message}` : ''}. Anything listed
              here is from an earlier sync.
            </Callout>
          )}
          <Scopes server={server} failed={failed} />
          <Leases server={server} failed={failed} />
        </>
      )}
    </Modal>
  );
}

function Scopes({ server, failed }: { server: DhcpServer; failed: boolean }) {
  const query = useDhcpScopes(server.id, true);
  const scopes = query.data?.scopes ?? [];

  return (
    <section aria-label="Scopes" style={{ marginBottom: '1rem' }}>
      <h4 style={{ margin: '0.75rem 0 0.4rem' }}>Scopes</h4>
      {query.isError && !query.data ? (
        <QueryError what="DHCP scopes" query={query} />
      ) : !query.data ? (
        <LoadingState />
      ) : scopes.length === 0 ? (
        <div className="text-muted">
          {failed
            ? 'Plexus holds no scopes for this server.'
            : 'The provider reported no scopes at the last sync.'}
        </div>
      ) : (
        <DataTable>
          <thead>
            <tr>
              <th>Subnet</th>
              <th>Name</th>
              <th>Range</th>
              <th>Used</th>
              <th>Free</th>
              <th>Percent used</th>
            </tr>
          </thead>
          <tbody>
            {scopes.map((s) => (
              <tr key={s.id}>
                <td>{s.subnet}</td>
                <td>{s.name}</td>
                <td>
                  {s.range_start || s.range_end ? `${s.range_start} - ${s.range_end}` : '-'}
                </td>
                <td>{s.used_addresses}</td>
                <td>{s.free_addresses}</td>
                <td>{s.utilization_pct}%</td>
              </tr>
            ))}
          </tbody>
        </DataTable>
      )}
    </section>
  );
}

function Leases({ server, failed }: { server: DhcpServer; failed: boolean }) {
  const [search, setSearch] = useState('');
  const q = useDebouncedValue(search.trim());
  const [offset, setOffset] = useFilterOffset(q);
  const query = useDhcpLeases(server.id, q, offset, true);
  const leases = query.data?.leases ?? [];
  const total = query.data?.total ?? 0;

  // A sync can leave fewer leases than the page being read starts at.
  if (!query.isPlaceholderData && offset > 0 && query.data && offset >= total) {
    setOffset(Math.max(0, Math.ceil(total / DHCP_LEASE_PAGE_SIZE) - 1) * DHCP_LEASE_PAGE_SIZE);
  }

  // Nothing to search when the server has no leases at all.
  const none = !q && !search && query.data && total === 0 && !query.isPlaceholderData;

  return (
    <section aria-label="Leases">
      <h4 style={{ margin: '0.75rem 0 0.4rem' }}>Leases</h4>
      {none ? (
        <div className="text-muted">
          {failed
            ? 'Plexus holds no leases for this server.'
            : 'The provider reported no leases at the last sync.'}
        </div>
      ) : (
        <>
          <input
            type="search"
            className="form-input"
            aria-label="Search leases"
            placeholder="Search by address, MAC or host name"
            maxLength={255}
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            style={{ marginBottom: '0.5rem', maxWidth: '24rem' }}
          />
          {query.isError && (!query.data || query.isPlaceholderData) ? (
            <QueryError what="DHCP leases" query={query} />
          ) : !query.data || (query.isPlaceholderData && leases.length === 0) ? (
            <LoadingState />
          ) : total === 0 ? (
            <div className="text-muted">No lease matches “{q}”.</div>
          ) : (
            <>
              <DataTable>
                <thead>
                  <tr>
                    <th>Address</th>
                    <th>MAC</th>
                    <th>Host name</th>
                    <th>State</th>
                    <th>Expiry</th>
                  </tr>
                </thead>
                <tbody>
                  {leases.map((l) => (
                    <tr key={l.id}>
                      <td>{l.address}</td>
                      <td>{l.mac_address || '-'}</td>
                      <td>{l.hostname || '-'}</td>
                      <td>{l.state || '-'}</td>
                      <td>{leaseExpiry(l.ends_at)}</td>
                    </tr>
                  ))}
                </tbody>
              </DataTable>
              <Pager
                offset={offset}
                pageSize={DHCP_LEASE_PAGE_SIZE}
                total={total}
                onChange={setOffset}
                previousLabel="Previous"
                nextLabel="Next"
              />
            </>
          )}
        </>
      )}
    </section>
  );
}
