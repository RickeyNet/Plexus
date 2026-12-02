import { type TopologyAvailabilityOrg } from '@/api/monitoring';
import { Badge } from '@/components/Badge';
import { DataTable } from '@/components/DataTable';
import { formatBackendDateTime } from '@/lib/datetime';
import { sourceTypeLabel } from '@/pages/Topology/merakiHelpers';

/**
 * When the state of each integration source was last read: its last full
 * collection (or cloud discovery) and its last status-only read, which
 * refreshes device, uplink and tunnel states between collections.
 */
export function SourceReadTimes({ orgs }: { orgs: TopologyAvailabilityOrg[] }) {
  if (!orgs.length) return null;
  return (
    <DataTable compact aria-label="When each source was last read">
      <thead>
        <tr>
          <th>Source</th>
          <th>Last full collection</th>
          <th>Last status read</th>
        </tr>
      </thead>
      <tbody>
        {orgs.map((o) => (
          <tr key={`${o.provider}:${o.org_ref}`}>
            <td>
              {sourceTypeLabel(o.provider)}
              {o.org_name && <span className="text-muted" style={{ fontSize: '0.85em' }}> {o.org_name}</span>}
            </td>
            <td style={{ whiteSpace: 'nowrap' }}>{formatBackendDateTime(o.last_collection_at ?? null)}</td>
            <td style={{ whiteSpace: 'nowrap' }}>
              {o.last_status_read_at ? formatBackendDateTime(o.last_status_read_at) : <span className="text-muted">None</span>}
              {o.status_read_error && (
                <Badge size="sm" tone="danger" title={o.status_read_error} style={{ marginLeft: 'var(--space-1)' }}>
                  Failed
                </Badge>
              )}
            </td>
          </tr>
        ))}
      </tbody>
    </DataTable>
  );
}
