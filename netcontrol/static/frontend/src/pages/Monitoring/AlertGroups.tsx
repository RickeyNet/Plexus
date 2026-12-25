import { Link, useLocation } from 'react-router';

import { useMonitoringAlertGroups, type AlertGroupBy } from '@/api/monitoring';
import { Badge } from '@/components/Badge';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { Pager } from '@/components/Pager';
import { QueryError } from '@/components/QueryError';
import { formatBackendDateTime } from '@/lib/datetime';
import { countLabel } from '@/lib/formatCount';
import { severityTone } from '@/lib/severity';
import { useFilterOffset } from '@/lib/useFilterOffset';

import { AlertGroupActions, type AlertGroupFilter } from './AlertGroupActions';
import { alertGroupByLabel, alertGroupName, alertGroupSearch } from './alertGrouping';
import type { AlertsAck } from './helpers';

// Groups per page (grouped by device, a fleet has one group per device).
const PAGE_SIZE = 100;
const SEVERITIES = ['critical', 'warning', 'info'] as const;

/** The alerts the list's filters match, counted per group, largest first. */
export function AlertGroups({
  groupBy,
  filter,
  ackFilter,
  emptyMessage,
}: {
  groupBy: AlertGroupBy;
  filter: AlertGroupFilter;
  ackFilter: AlertsAck;
  emptyMessage: string;
}) {
  const { pathname, search } = useLocation();
  const query = useMonitoringAlertGroups(groupBy, filter);
  const [offset, setOffset] = useFilterOffset({ ...filter, groupBy });

  if (!query.data) {
    return query.error ? <QueryError what="alert groups" query={query} /> : <LoadingState />;
  }
  const { groups, total } = query.data;
  if (groups.length === 0) return <EmptyState message={emptyMessage} />;

  return (
    <div>
      <div className="text-muted" style={{ marginBottom: '0.4rem', fontSize: '0.9em' }}>
        {countLabel(total, 'alert', 'alerts')} in {countLabel(groups.length, 'group', 'groups')} by{' '}
        {alertGroupByLabel(groupBy).toLowerCase()}, largest first
      </div>
      <div style={{ display: 'flex', flexDirection: 'column', gap: '0.4rem' }}>
        {groups.slice(offset, offset + PAGE_SIZE).map((group) => {
          const name = alertGroupName(groupBy, group);
          return (
            <div key={group.key} className="card card-sm">
              <div style={{ display: 'flex', justifyContent: 'space-between', flexWrap: 'wrap', gap: '0.4rem' }}>
                <Link to={{ pathname, search: alertGroupSearch(search, group.key, name) }} style={{ fontWeight: 600 }}>
                  {name}
                </Link>
                <span>{countLabel(group.total, 'alert', 'alerts')}</span>
              </div>
              <div style={{ display: 'flex', alignItems: 'center', flexWrap: 'wrap', gap: '0.4rem', marginTop: '0.3rem' }}>
                {SEVERITIES.filter((s) => group[s] > 0).map((s) => (
                  <Badge key={s} tone={severityTone(s)} size="sm">
                    {group[s].toLocaleString()} {s}
                  </Badge>
                ))}
                <span className="text-muted" style={{ fontSize: '0.8em' }}>
                  Oldest since {formatBackendDateTime(group.oldest)}
                </span>
              </div>
              <AlertGroupActions
                name={name}
                total={group.total}
                filter={{ ...filter, group_by: groupBy, group_key: group.key }}
                ackFilter={ackFilter}
              />
            </div>
          );
        })}
      </div>
      <Pager offset={offset} pageSize={PAGE_SIZE} total={groups.length} onChange={setOffset} />
    </div>
  );
}
