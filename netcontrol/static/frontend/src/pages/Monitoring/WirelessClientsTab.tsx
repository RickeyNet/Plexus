import { Link } from 'react-router';

import { useWirelessClients, type WirelessClient } from '@/api/wireless';
import { Badge } from '@/components/Badge';
import { DataTable } from '@/components/DataTable';
import { DeviceLink } from '@/components/DeviceLink';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { formatBackendDateTime } from '@/lib/datetime';
import { useObjectScope } from '@/lib/objectScope';
import { useDebouncedValue } from '@/lib/useDebouncedValue';
import { useParamText } from '@/lib/useLinkedParam';

import {
  AP_PARAM,
  AP_SEARCH_PARAM,
  AP_STATE_LABELS,
  AP_STATE_TONES,
  CLIENT_LIMIT,
  failureCounts,
  lastFailureText,
} from './wireless';

const SMALL = { fontSize: 'var(--text-xs)' } as const;

function Sub({ children }: { children: string }) {
  return children ? (
    <div className="text-muted" style={SMALL}>
      {children}
    </div>
  ) : null;
}

function Failures({ client }: { client: WirelessClient }) {
  const failures = client.failures;
  if (!failures) return <span className="text-muted">Not read</span>;
  const counts = failureCounts(failures);
  const read = failures.read_at ? `Read ${formatBackendDateTime(failures.read_at)}` : undefined;
  if (counts.length === 0) return <span title={read}>None</span>;
  return (
    <div title={read}>
      <div style={{ display: 'flex', gap: 'var(--space-1)', flexWrap: 'wrap' }}>
        {counts.map((text) => (
          <Badge key={text} tone="warning" size="sm">
            {text}
          </Badge>
        ))}
      </div>
      <Sub>{lastFailureText(failures)}</Sub>
    </div>
  );
}

// Monitoring -> Devices -> Wireless clients: a search over the Meraki wireless
// clients, each with the access point it last used, its signal, its failed
// joins and the switch port MAC tracking found it on. The search text is in the
// URL (`?q=`). "Not read" and "Not reported" mean unknown, never zero.
export function WirelessClientsTab() {
  const { restricted } = useObjectScope();
  const [search, setSearch] = useParamText(AP_SEARCH_PARAM);
  const query = useWirelessClients(useDebouncedValue(search.trim()), CLIENT_LIMIT);

  // Meraki clients belong to an organization, not a device: the server lists
  // none for an account limited to some inventory groups.
  if (restricted) {
    return (
      <EmptyState
        message="Wireless clients need access to all devices"
        description="Meraki wireless clients belong to an organization, not an inventory device, so they are not shown to an account limited to some inventory groups."
      />
    );
  }

  const clients = query.data?.clients ?? [];

  return (
    <div className="stack stack-sm">
      <p className="text-muted" style={{ margin: 0, fontSize: 'var(--text-sm)' }}>
        Wireless clients of Meraki organizations, as of the last collection, newest first: the access point each last used,
        its signal, its failed attempts to join in the 24 hours read, and the switch port MAC tracking found it on. Cisco and
        Aruba controllers report client counts only.
      </p>
      <div className="toolbar">
        <input
          className="form-input form-input-sm"
          type="search"
          aria-label="Search wireless clients"
          placeholder="MAC, IP, name, AP…"
          maxLength={200}
          value={search}
          onChange={(e) => setSearch(e.target.value)}
        />
      </div>

      {query.isError && !query.data ? (
        <QueryError what="wireless clients" query={query} />
      ) : !query.data ? (
        <LoadingState />
      ) : clients.length === 0 ? (
        query.data.query ? (
          <EmptyState message="No wireless client matches" description="Clear the search or try part of a MAC, IP or name." />
        ) : (
          <EmptyState
            message="No wireless clients yet"
            description="They come from the collection of a Meraki organization with wireless and clients included."
          />
        )
      ) : (
        <>
          {clients.length >= CLIENT_LIMIT && (
            <p className="text-muted" role="status" style={{ margin: 0, ...SMALL }}>
              Showing the newest {CLIENT_LIMIT}. Search to find others.
            </p>
          )}
          <DataTable aria-label="Wireless clients">
            <thead>
              <tr>
                <th>Client</th>
                <th>Access point</th>
                <th>Network</th>
                <th>Signal</th>
                <th>Failed joins (24 h)</th>
                <th>Wired port</th>
                <th>Last seen</th>
              </tr>
            </thead>
            <tbody>
              {clients.map((c) => (
                <tr key={`${c.org_ref}|${c.network_name}|${c.mac_address}`}>
                  <td>
                    <strong>{c.name || c.mac_address}</strong>
                    <Sub>{[c.name ? c.mac_address : '', c.ip_address || c.ip6_address, c.manufacturer].filter(Boolean).join(' · ')}</Sub>
                  </td>
                  <td>
                    {c.ap_id != null ? (
                      <Link to={`/monitoring/devices/wireless?${AP_PARAM}=${c.ap_id}`}>{c.ap_name || c.ap_serial}</Link>
                    ) : (
                      c.ap_name || c.ap_serial || '-'
                    )}
                    {c.ap_state && (
                      <div>
                        <Badge tone={AP_STATE_TONES[c.ap_state]} size="sm">
                          {AP_STATE_LABELS[c.ap_state]}
                        </Badge>
                      </div>
                    )}
                  </td>
                  <td>
                    {c.ssid || '-'}
                    <Sub>{[c.network_name, c.vlan ? `VLAN ${c.vlan}` : ''].filter(Boolean).join(' · ')}</Sub>
                  </td>
                  <td>{c.signal_dbm != null ? `${c.signal_dbm} dBm` : <span className="text-muted">Not reported</span>}</td>
                  <td>
                    <Failures client={c} />
                  </td>
                  <td>
                    {c.wired ? (
                      <>
                        <DeviceLink hostId={c.wired.host_id} name={c.wired.hostname} />
                        <Sub>{c.wired.port_name}</Sub>
                      </>
                    ) : (
                      <span className="text-muted">Not found</span>
                    )}
                  </td>
                  <td>
                    {formatBackendDateTime(c.last_seen)}
                    <Sub>{c.status}</Sub>
                  </td>
                </tr>
              ))}
            </tbody>
          </DataTable>
        </>
      )}
    </div>
  );
}
