// The Outages table of Monitoring > Availability & SLA > Integrations: what
// was out (name, source, type and site), when it started and ended, and a
// Muted badge on the outages of what is muted (listed on request). A name
// opens the entity's detail (`?entity=`), the filters kept.

import { Link, useLocation } from 'react-router';

import type { TopologyAvailabilityOutage } from '@/api/monitoring';
import { Badge } from '@/components/Badge';
import { DataTable } from '@/components/DataTable';
import { formatBackendDateTime } from '@/lib/datetime';
import { entityTypeLabel } from '@/pages/Dashboard/sourceHealth';
import { sourceTypeLabel } from '@/pages/Topology/merakiHelpers';

import { AVAILABILITY_TABLE_MAX_HEIGHT, formatUptime } from './helpers';
import { withEntityParam } from './topologyEntities';

export function TopologyOutagesTable({ outages }: { outages: readonly TopologyAvailabilityOutage[] }) {
  const location = useLocation();
  return (
    <DataTable stickyHeader maxHeight={AVAILABILITY_TABLE_MAX_HEIGHT}>
      <thead>
        <tr>
          <th>Name</th>
          <th>Source</th>
          <th>Type</th>
          <th>Site</th>
          <th>Started</th>
          <th>Ended</th>
          <th style={{ textAlign: 'right' }}>Duration</th>
        </tr>
      </thead>
      <tbody>
        {outages.map((o) => (
          <tr key={`${o.provider}:${o.org_ref}:${o.entity_type}:${o.entity_id}:${o.started_at}`}>
            <td>
              <Link to={{ search: withEntityParam(location.search, o) }}>{o.name}</Link>
              {o.muted && (
                <Badge size="sm" style={{ marginLeft: 'var(--space-1)' }}>
                  Muted
                </Badge>
              )}
            </td>
            <td>{sourceTypeLabel(o.provider)}</td>
            <td>{entityTypeLabel(o.entity_type)}</td>
            <td>{o.site || '-'}</td>
            <td style={{ whiteSpace: 'nowrap' }}>{formatBackendDateTime(o.started_at)}</td>
            <td style={{ whiteSpace: 'nowrap' }}>
              {o.ended_at ? formatBackendDateTime(o.ended_at) : <span style={{ color: 'var(--danger)' }}>Ongoing</span>}
            </td>
            <td style={{ textAlign: 'right' }}>{formatUptime(o.duration_seconds)}</td>
          </tr>
        ))}
      </tbody>
    </DataTable>
  );
}
