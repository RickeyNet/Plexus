import { useState } from 'react';

import {
  freePortsExportUrl,
  useFreePorts,
  useSwitchPorts,
  type PortStatus,
  type SwitchPorts,
} from '@/api/endpointTracking';
import { Badge } from '@/components/Badge';
import { DataTable } from '@/components/DataTable';
import { DeviceLink } from '@/components/DeviceLink';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { Modal } from '@/components/Modal';
import { QueryError } from '@/components/QueryError';
import { formatBackendDateTime } from '@/lib/datetime';

import { FREE_PORT_DAYS, PORT_STATUS } from './endpointTracking';

const COLUMNS: readonly PortStatus[] = ['free', 'in_use', 'recent', 'watching', 'unknown'];

/** Per switch, how many ports are free, with the ports themselves behind a click. */
export function FreePorts() {
  const [days, setDays] = useState(30);
  const [open, setOpen] = useState<SwitchPorts | null>(null);
  const query = useFreePorts(days);
  const switches = query.data?.switches ?? [];

  return (
    <>
      <div className="toolbar">
        <label htmlFor="free-ports-days">Free when not used for</label>
        <select
          id="free-ports-days"
          className="form-select form-select-sm"
          style={{ maxWidth: '10rem' }}
          value={days}
          onChange={(e) => setDays(Number(e.target.value))}
        >
          {FREE_PORT_DAYS.map((d) => <option key={d} value={d}>{d} days</option>)}
        </select>
        {switches.length > 0 && (
          <a className="btn btn-sm btn-secondary" style={{ marginLeft: 'auto' }} href={freePortsExportUrl(days)}>
            Export CSV
          </a>
        )}
      </div>
      {query.isPending && <LoadingState />}
      {query.isError && !query.data && <QueryError what="the free ports" query={query} />}
      {query.data && switches.length === 0 && (
        <EmptyState
          message="No switch ports have been read yet."
          description="A switch is listed once a MAC collection has read its MAC table and its ports."
        />
      )}
      {switches.length > 0 && (
        <div className="glass-card card">
          <DataTable aria-label="Free ports by switch">
            <thead>
              <tr>
                <th>Switch</th>
                <th>Group</th>
                <th>Ports</th>
                {COLUMNS.map((s) => <th key={s} title={PORT_STATUS[s].title}>{PORT_STATUS[s].label}</th>)}
                <th>Ports read</th>
                <th aria-label="Actions" />
              </tr>
            </thead>
            <tbody>
              {switches.map((s) => (
                <tr key={s.host_id}>
                  <td><DeviceLink hostId={s.host_id} name={s.hostname} address={s.ip_address} /></td>
                  <td>{s.group_name || '-'}</td>
                  <td>{s.ports}</td>
                  {COLUMNS.map((c) => <td key={c}>{c === 'free' ? <strong>{s[c]}</strong> : s[c]}</td>)}
                  <td>{formatBackendDateTime(s.read_at)}</td>
                  <td>
                    <button
                      type="button"
                      className="btn btn-sm btn-secondary"
                      aria-label={`Show ports of ${s.hostname}`}
                      onClick={() => setOpen(s)}
                    >
                      Show ports
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </DataTable>
        </div>
      )}
      {open && (
        <Modal isOpen onClose={() => setOpen(null)} title={`Ports of ${open.hostname}`} size="large">
          <SwitchPortList hostId={open.host_id} days={days} />
        </Modal>
      )}
    </>
  );
}

export function SwitchPortList({ hostId, days }: { hostId: number; days: number }) {
  const query = useSwitchPorts(hostId, days);
  const [status, setStatus] = useState<PortStatus | 'all'>('free');
  if (!query.data) return query.isError ? <QueryError what="the ports" query={query} /> : <LoadingState />;
  const shown = query.data.ports.filter((p) => status === 'all' || p.status === status);
  return (
    <>
      <div className="toolbar">
        <label htmlFor="switch-ports-status">Show</label>
        <select
          id="switch-ports-status"
          className="form-select form-select-sm"
          style={{ maxWidth: '12rem' }}
          value={status}
          onChange={(e) => setStatus(e.target.value as PortStatus | 'all')}
        >
          {COLUMNS.map((s) => <option key={s} value={s}>{PORT_STATUS[s].label}</option>)}
          <option value="all">All ports</option>
        </select>
      </div>
      {shown.length === 0 ? (
        <EmptyState
          compact
          message={status === 'free' ? `No port is known to be free for ${days} days.` : 'No port is in this state.'}
        />
      ) : (
        <DataTable aria-label="Ports" stickyHeader maxHeight="60vh">
          <thead>
            <tr>
              <th>Port</th>
              <th>Status</th>
              <th>Description</th>
              <th>VLAN</th>
              <th>Last used</th>
              <th>Read since</th>
            </tr>
          </thead>
          <tbody>
            {shown.map((p) => {
              const state = PORT_STATUS[p.status];
              return (
                <tr key={p.port}>
                  <td>{p.port}</td>
                  <td>
                    <Badge size="sm" tone={state.tone} title={state.title}>{state.label}</Badge>
                    {p.shut_down && <> <Badge size="sm" title="Switched off in the configuration">Shut down</Badge></>}
                  </td>
                  <td>{p.description || '-'}</td>
                  <td>{p.vlan || '-'}</td>
                  <td>{p.status === 'in_use' ? 'Now' : formatBackendDateTime(p.last_used_at, 'Not seen in use')}</td>
                  <td>{formatBackendDateTime(p.watched_since)}</td>
                </tr>
              );
            })}
          </tbody>
        </DataTable>
      )}
    </>
  );
}
