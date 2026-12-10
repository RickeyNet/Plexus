// The Current state table of Monitoring > Availability & SLA > Integrations:
// a checkbox per row with a tri-state header checkbox over the rows listed,
// each row's state, uptime and traffic, and its row actions. The
// checkboxes and Mute / Unmute show only where the account may use them.

import type { TopologyAvailabilityEntity } from '@/api/monitoring';
import { Badge, StatusBadge } from '@/components/Badge';
import { BusyButton } from '@/components/BusyButton';
import { DataTable } from '@/components/DataTable';
import { formatBackendDateTime } from '@/lib/datetime';
import type { HeaderCheck } from '@/lib/rowSelection';
import { entityTypeLabel, muteBadgeTitle } from '@/pages/Dashboard/sourceHealth';
import { sourceTypeLabel } from '@/pages/Topology/merakiHelpers';

import { AVAILABILITY_TABLE_MAX_HEIGHT, formatUptimePct } from './helpers';
import { topologyEntityKey } from './topologyEntities';
import { formatTraffic, hasEntityMetrics } from './topologyMetrics';

export function TopologyEntitiesTable({
  entities,
  selectable,
  canChange,
  selected,
  header,
  onToggle,
  onToggleAll,
  isUnmuting,
  onMute,
  onUnmute,
  onMeasure,
}: {
  entities: readonly TopologyAvailabilityEntity[];
  /** The account may mute at all: without it the table has no checkbox column. */
  selectable: boolean;
  /** Whether the account may mute or unmute this row (its checkbox, Mute and Unmute). */
  canChange: (e: TopologyAvailabilityEntity) => boolean;
  /** Keys (topologyEntityKey) of the rows ticked. */
  selected: ReadonlySet<string>;
  header: HeaderCheck;
  onToggle: (key: string, on: boolean) => void;
  onToggleAll: (on: boolean) => void;
  isUnmuting: (muteId: number) => boolean;
  onMute: (e: TopologyAvailabilityEntity) => void;
  onUnmute: (e: TopologyAvailabilityEntity) => void;
  onMeasure: (e: TopologyAvailabilityEntity) => void;
}) {
  return (
    <DataTable stickyHeader maxHeight={AVAILABILITY_TABLE_MAX_HEIGHT}>
      <thead>
        <tr>
          {selectable && (
            <th style={{ width: 32 }}>
              <input
                type="checkbox"
                aria-label="Select every row listed"
                checked={header === 'all'}
                ref={(el) => {
                  if (el) el.indeterminate = header === 'some';
                }}
                onChange={(ev) => onToggleAll(ev.target.checked)}
              />
            </th>
          )}
          <th>Name</th>
          <th>Source</th>
          <th>Type</th>
          <th>Site</th>
          <th>State</th>
          <th style={{ textAlign: 'right' }}>Uptime</th>
          <th>Last change</th>
          <th style={{ textAlign: 'right' }}>Outages</th>
          <th style={{ textAlign: 'right' }}>Avg traffic</th>
          <th aria-label="Actions" />
        </tr>
      </thead>
      <tbody>
        {entities.map((e) => {
          const key = topologyEntityKey(e);
          const changeable = canChange(e);
          return (
            <tr key={key}>
              {selectable && (
                <td>
                  {changeable && (
                    <input
                      type="checkbox"
                      aria-label={`Select ${e.name}`}
                      checked={selected.has(key)}
                      onChange={(ev) => onToggle(key, ev.target.checked)}
                    />
                  )}
                </td>
              )}
              <td title={e.model || undefined}>{e.name}</td>
              <td>
                {sourceTypeLabel(e.provider)}
                {e.org_name && <span className="text-muted" style={{ fontSize: '0.85em' }}> {e.org_name}</span>}
              </td>
              <td>{entityTypeLabel(e.entity_type)}</td>
              <td>{e.site || '-'}</td>
              <td>
                <StatusBadge status={e.current_state} />
                {e.muted && (
                  <Badge size="sm" title={e.mute ? muteBadgeTitle(e.mute) : undefined} style={{ marginLeft: 'var(--space-1)' }}>
                    Muted
                  </Badge>
                )}
                {e.missing && (
                  <span className="text-muted" style={{ fontSize: '0.8em', marginLeft: '0.3rem' }}>
                    not in last collection
                  </span>
                )}
              </td>
              <td style={{ textAlign: 'right' }}>{formatUptimePct(e.uptime_pct)}</td>
              <td style={{ whiteSpace: 'nowrap' }}>{formatBackendDateTime(e.last_change)}</td>
              <td style={{ textAlign: 'right' }}>{e.outage_count}</td>
              <td style={{ textAlign: 'right', whiteSpace: 'nowrap' }}>{formatTraffic(e.avg_in_bps, e.avg_out_bps)}</td>
              <td style={{ textAlign: 'right', whiteSpace: 'nowrap' }}>
                {hasEntityMetrics(e) && (
                  <button
                    type="button"
                    className="btn btn-sm btn-secondary"
                    aria-label={`Show measurements of ${e.name}`}
                    style={{ marginRight: 'var(--space-1)' }}
                    onClick={() => onMeasure(e)}
                  >
                    Measurements
                  </button>
                )}
                {!changeable ? null : e.muted ? (
                  e.mute && (
                    <BusyButton
                      className="btn btn-sm btn-secondary"
                      busy={isUnmuting(e.mute.id)}
                      aria-label={`Unmute ${e.name}`}
                      onClick={() => onUnmute(e)}
                    >
                      Unmute
                    </BusyButton>
                  )
                ) : (
                  <button
                    type="button"
                    className="btn btn-sm btn-secondary"
                    aria-label={`Mute ${e.name}`}
                    onClick={() => onMute(e)}
                  >
                    Mute
                  </button>
                )}
              </td>
            </tr>
          );
        })}
      </tbody>
    </DataTable>
  );
}
