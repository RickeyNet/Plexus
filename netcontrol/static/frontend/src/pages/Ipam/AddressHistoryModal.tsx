// The subnet drill-down's History dialog: who held an address, newest first,
// who held it at a chosen time, and every address a host name has had.
import { type FormEvent, useId, useState } from 'react';

import { type IpamIpHistoryEntry, useIpamHostHistory, useIpamIpHistory, useIpamIpOwnerAt } from '@/api/ipam';
import { Badge } from '@/components/Badge';
import { DataTable } from '@/components/DataTable';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { Modal } from '@/components/Modal';
import { QueryError } from '@/components/QueryError';
import { formatBackendDateTime, localInputToIso } from '@/lib/datetime';

import { historySourceLabel, historyStatus, ownerAtText, vrfLabel } from './addressHistory';

type View = { kind: 'address'; address: string; vrf: string } | { kind: 'host'; hostname: string };

interface Props {
  address: string;
  /** The VRF the address's history is kept under ('' none). */
  vrf: string;
  onClose: () => void;
}

export function AddressHistoryModal({ address, vrf, onClose }: Props) {
  // The views opened from here (a host name, then one of its addresses...), for Back.
  const [trail, setTrail] = useState<View[]>([{ kind: 'address', address, vrf }]);
  const view = trail[trail.length - 1];
  const previous = trail.length > 1 ? trail[trail.length - 2] : null;
  const open = (next: View) => setTrail((t) => [...t, next]);

  return (
    <Modal
      isOpen
      onClose={onClose}
      size="medium"
      title={view.kind === 'address' ? `History of ${view.address}` : `Addresses of ${view.hostname}`}
      footer={
        <button type="button" className="btn btn-secondary" onClick={onClose}>
          Close
        </button>
      }
    >
      {previous && (
        <div style={{ marginBottom: 'var(--space-3)' }}>
          <button type="button" className="btn-link" onClick={() => setTrail((t) => t.slice(0, -1))}>
            ← Back to {previous.kind === 'address' ? previous.address : previous.hostname}
          </button>
        </div>
      )}
      {view.kind === 'address' ? (
        <AddressHistory
          key={`address|${view.address}|${view.vrf}`}
          address={view.address}
          vrf={view.vrf}
          onHost={(hostname) => open({ kind: 'host', hostname })}
        />
      ) : (
        <HostHistory
          key={`host|${view.hostname}`}
          hostname={view.hostname}
          onAddress={(next, nextVrf) => open({ kind: 'address', address: next, vrf: nextVrf })}
        />
      )}
    </Modal>
  );
}

/** The source, status, from and until cells of a holder row. */
function HolderCells({ entry }: { entry: IpamIpHistoryEntry }) {
  return (
    <>
      <td>
        {historySourceLabel(entry.source_type)}
        {entry.recorded_by && <span className="text-muted"> by {entry.recorded_by}</span>}
      </td>
      <td>
        <Badge tone={entry.ended_at ? 'neutral' : 'success'} size="sm">
          {historyStatus(entry)}
        </Badge>
      </td>
      <td>{formatBackendDateTime(entry.started_at)}</td>
      <td>{entry.ended_at ? formatBackendDateTime(entry.ended_at) : 'now'}</td>
    </>
  );
}

function AddressHistory({
  address,
  vrf,
  onHost,
}: {
  address: string;
  vrf: string;
  onHost: (hostname: string) => void;
}) {
  const fid = useId();
  const history = useIpamIpHistory(address, vrf);
  // The time typed (local, datetime-local) and the one asked about (UTC ISO).
  const [at, setAt] = useState('');
  const [when, setWhen] = useState<string | null>(null);
  const owner = useIpamIpOwnerAt(address, vrf, when);
  const rows = history.data?.history ?? [];

  const lookUp = (e: FormEvent) => {
    e.preventDefault();
    setWhen(localInputToIso(at) || null);
  };

  let ownerAnswer = null;
  if (when) {
    if (owner.isError && !owner.data) ownerAnswer = <QueryError what="the holder at that time" query={owner} />;
    else if (owner.isPending) ownerAnswer = <LoadingState variant="inline" text="Looking up…" />;
    else ownerAnswer = <p style={{ margin: 0 }}>{ownerAtText(owner.data?.owner ?? null)}</p>;
  }

  let table;
  if (history.isError && !history.data) {
    table = <QueryError what="address history" query={history} />;
  } else if (history.isPending) {
    table = <LoadingState text="Loading address history…" />;
  } else if (rows.length === 0) {
    table = (
      <EmptyState
        compact
        message="No history recorded for this address."
        description="A holder is recorded when an inventory host takes or gives up the address and when a local allocation is added or removed."
      />
    );
  } else {
    table = (
      <DataTable compact aria-label={`History of ${address}`}>
        <thead>
          <tr>
            <th>Host name</th>
            <th>Source</th>
            <th>Status</th>
            <th>From</th>
            <th>Until</th>
            <th>Note</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((entry) => (
            <tr key={entry.id}>
              <td>
                {entry.hostname ? (
                  <button
                    type="button"
                    className="btn-link"
                    title={`Every address ${entry.hostname} has had`}
                    onClick={() => onHost(entry.hostname)}
                  >
                    {entry.hostname}
                  </button>
                ) : (
                  <span className="text-muted">-</span>
                )}
              </td>
              <HolderCells entry={entry} />
              <td>{entry.note || '-'}</td>
            </tr>
          ))}
        </tbody>
      </DataTable>
    );
  }

  return (
    <div className="stack stack-sm">
      <div className="text-muted">{vrfLabel(vrf)} · newest first</div>
      <form className="toolbar" onSubmit={lookUp}>
        <label htmlFor={`${fid}-at`}>Who held it at</label>
        <input
          id={`${fid}-at`}
          className="form-input form-input-sm"
          type="datetime-local"
          title="Your local time"
          value={at}
          onChange={(e) => setAt(e.target.value)}
        />
        <button type="submit" className="btn btn-secondary btn-sm" disabled={!at}>
          Look up
        </button>
      </form>
      {ownerAnswer}
      {table}
    </div>
  );
}

function HostHistory({
  hostname,
  onAddress,
}: {
  hostname: string;
  onAddress: (address: string, vrf: string) => void;
}) {
  const history = useIpamHostHistory(hostname);
  const rows = history.data?.history ?? [];

  if (history.isError && !history.data) return <QueryError what="host address history" query={history} />;
  if (history.isPending) return <LoadingState text="Loading host address history…" />;
  if (rows.length === 0) {
    return <EmptyState compact message="No address history for this host name." />;
  }
  return (
    <div className="stack stack-sm">
      <div className="text-muted">Every address recorded for {hostname}, newest first</div>
      <DataTable compact aria-label={`Addresses of ${hostname}`}>
        <thead>
          <tr>
            <th>Address</th>
            <th>VRF</th>
            <th>Source</th>
            <th>Status</th>
            <th>From</th>
            <th>Until</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((entry) => (
            <tr key={entry.id}>
              <td>
                <button
                  type="button"
                  className="btn-link"
                  title={`Every holder of ${entry.address}`}
                  onClick={() => onAddress(entry.address, entry.vrf_name)}
                >
                  {entry.address}
                </button>
              </td>
              <td>{entry.vrf_name || '-'}</td>
              <HolderCells entry={entry} />
            </tr>
          ))}
        </tbody>
      </DataTable>
    </div>
  );
}
