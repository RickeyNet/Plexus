// What the Windows agent of a Hyper-V server last reported about itself:
// its virtual machines, virtual disks, virtual switches and failover cluster.
import { Link } from 'react-router';

import type { HyperVReading } from '@/api/serverAgents';
import { Callout } from '@/components/Callout';
import { formatBytesValue } from '@/lib/chartFormat';
import { formatBackendDateTime, parseBackendDate } from '@/lib/datetime';

// Three missed reports (one every 5 minutes): the server's word is no longer current.
const STALE_MS = 900_000;

export function HyperVResults({ reading, now }: { reading?: HyperVReading | null; now: number }) {
  // A server that never sent the report (a Linux server, an agent of an earlier release) shows nothing.
  if (!reading) return null;
  const received = parseBackendDate(reading.received_at);
  const { machines, storage, switches, cluster, sync } = reading;
  return (
    <section>
      <h5>Hyper-V</h5>
      <p>Last reported {formatBackendDateTime(reading.received_at)}</p>
      {received && now - received.getTime() >= STALE_MS && (
        <Callout tone="warning">The Hyper-V report is stale. The virtual machines of this server are kept as last reported.</Callout>
      )}
      {reading.status === 'absent' && <p>This server does not have the Hyper-V role.</p>}
      {reading.status === 'failed' && (
        <Callout tone="warning">The agent could not read Hyper-V on this server. Its virtual machines are kept as last reported.</Callout>
      )}
      {reading.status === 'ok' && (
        <>
          <p>
            <strong>Virtual machines:</strong>{' '}
            {machines.total == null ? 'Not read' : `${machines.total} (${machines.running ?? 0} running)`}
            {machines.status === 'partial' && ' · The list is incomplete'}
            {' · '}<Link to="/virtualization">Open Virtualization</Link>
          </p>
          <p>
            <strong>Virtual disks:</strong>{' '}
            {storage.virtual_disks == null ? 'Not read' : `${storage.virtual_disks} · ${
              storage.provisioned_bytes == null ? 'Capacity unknown' : `${formatBytesValue(storage.provisioned_bytes)} provisioned`
            }`}
          </p>
          <div>
            <h5>Virtual switches</h5>
            {switches?.status !== 'ok' && <p>Not read</p>}
            {switches?.status === 'ok' && (switches.rows?.length ? (
              <ul>{switches.rows.map((row) => <li key={row.id}>{row.name || row.id}: {row.health}</li>)}</ul>
            ) : <p>No virtual switches.</p>)}
          </div>
          <div>
            <h5>Failover cluster</h5>
            {cluster?.status === 'absent' && <p>Not part of a failover cluster.</p>}
            {cluster?.status !== 'ok' && cluster?.status !== 'absent' && <p>Not read</p>}
            {cluster?.status === 'ok' && (
              <>
                <p>{cluster.name}</p>
                <ul>{(cluster.nodes ?? []).map((node) => <li key={node.name}>{node.name}: {node.state}</li>)}</ul>
              </>
            )}
          </div>
          {!!sync?.unconfirmed_cluster && (
            <Callout tone="warning">
              The other servers of this failover cluster do not name this server as a node, so Plexus lists it on its own.
              Check that the inventory name of each node is its Windows computer name.
            </Callout>
          )}
          {!!sync?.held && (
            <Callout tone="info">
              {sync.held} virtual {sync.held === 1 ? 'machine is' : 'machines are'} also reported by another server and
              {sync.held === 1 ? ' stays' : ' stay'} with that server until it stops listing {sync.held === 1 ? 'it' : 'them'}.
            </Callout>
          )}
        </>
      )}
    </section>
  );
}
