import { Link } from 'react-router';

import type { PathHop } from '@/api/serviceMonitoring';
import { Badge } from '@/components/Badge';
import { EmptyState } from '@/components/EmptyState';

import { hopAddressText } from './pathTests';
import { formatLossPct, formatMs } from './serviceMonitoring';

/**
 * The hops of one path test run. A hop that did not answer shows `*`; a hop
 * owned by an inventory host links to its device page. `changed` marks the
 * TTLs that differ from the path before a change.
 */
export function PathHopsTable({ hops, changed }: { hops: readonly PathHop[]; changed?: ReadonlySet<number> }) {
  if (hops.length === 0) return <EmptyState compact message="No hops recorded." />;
  return (
    <table className="data-table" aria-label="Hops">
      <thead>
        <tr><th>TTL</th><th>Address</th><th>Inventory host</th><th>Round trip</th><th>Loss</th></tr>
      </thead>
      <tbody>
        {hops.map((h) => {
          const isChanged = changed?.has(h.ttl) ?? false;
          return (
            <tr key={h.ttl}>
              <td style={isChanged ? { boxShadow: 'inset 3px 0 0 var(--warning)' } : undefined}>{h.ttl}</td>
              <td>
                <code>{hopAddressText(h)}</code>
                {isChanged && <Badge tone="warning" size="sm" style={{ marginLeft: '0.4rem' }}>changed</Badge>}
              </td>
              <td>{h.host_id != null ? <Link to={`/devices/${h.host_id}`}>{h.hostname || `Host #${h.host_id}`}</Link> : '-'}</td>
              <td>{formatMs(h.rtt_ms)}</td>
              <td>{formatLossPct(h.loss_pct)}</td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}
