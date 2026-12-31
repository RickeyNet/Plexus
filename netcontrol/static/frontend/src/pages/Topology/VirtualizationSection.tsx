import type { TopologyVirtualization } from '@/api/topology';

import { machineDetail, networkDetail } from './virtualHosts';

const ROW = { fontSize: '0.78rem', padding: '0.3rem 0.55rem', background: 'var(--bg-secondary)', borderRadius: '0.3rem' } as const;
const LIST = { display: 'flex', flexDirection: 'column', gap: '0.3rem' } as const;

/**
 * What a virtualization host's node holds: the networks on the host with
 * their uplinks and the virtual machines it runs. A list the source could not
 * read says so, rather than reading as "none".
 */
export function VirtualizationSection({ virtualization }: { virtualization: TopologyVirtualization }) {
  const { machines, networks } = virtualization;
  return (
    <section aria-label="Virtualization">
      <h5 style={{ margin: '0.85rem 0 0.2rem' }}>Virtualization</h5>
      <div className="text-muted" style={{ fontSize: '0.75rem', marginBottom: '0.4rem' }}>
        {virtualization.provider_name} host {virtualization.host} · {virtualization.source}
      </div>
      <h6 style={{ margin: '0.5rem 0 0.3rem' }}>Networks{networks ? ` (${networks.length})` : ''}</h6>
      {networks === null ? (
        <div className="text-muted" style={{ fontSize: '0.78rem' }}>The host's networks were not read.</div>
      ) : networks.length === 0 ? (
        <div className="text-muted" style={{ fontSize: '0.78rem' }}>No virtual switch on this host.</div>
      ) : (
        <div style={LIST}>
          {networks.map((network) => (
            <div key={`${network.kind}|${network.name}`} style={ROW}>
              <div style={{ fontWeight: 500 }}>{network.name || '(unnamed)'}</div>
              <div className="text-muted" style={{ fontSize: '0.72rem' }}>{networkDetail(network)}</div>
            </div>
          ))}
        </div>
      )}
      <h6 style={{ margin: '0.6rem 0 0.3rem' }}>Virtual machines{machines ? ` (${machines.length})` : ''}</h6>
      {machines === null ? (
        <div className="text-muted" style={{ fontSize: '0.78rem' }}>The host's virtual machines were not read.</div>
      ) : machines.length === 0 ? (
        <div className="text-muted" style={{ fontSize: '0.78rem' }}>No virtual machine on this host.</div>
      ) : (
        <div style={LIST}>
          {machines.map((machine, index) => (
            <div key={`${machine.name}|${index}`} style={ROW}>
              <div style={{ fontWeight: 500 }}>{machine.name}</div>
              <div className="text-muted" style={{ fontSize: '0.72rem' }}>{machineDetail(machine)}</div>
            </div>
          ))}
        </div>
      )}
    </section>
  );
}
