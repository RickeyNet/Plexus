import { useId } from 'react';
import { useLocation, useNavigate } from 'react-router';

import { groupLabel } from '@/api/inventory';
import { useInventoryGroups } from '@/api/compliance';
import { StatusBadge } from '@/components/Badge';
import { DataTable } from '@/components/DataTable';
import { DeviceLink } from '@/components/DeviceLink';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { StatGrid, StatTile } from '@/components/StatTile';
import { availabilityExportPath, useAvailabilityOutages, useAvailabilitySummary, useMonitoringSummary } from '@/api/monitoring';
import { clickableProps } from '@/lib/clickable';
import { formatBackendDateTime } from '@/lib/datetime';
import { statusTone, type Tone } from '@/lib/severity';
import { useParamFilter } from '@/lib/useLinkedParam';

import { AvailabilityHostDetailFromUrl } from './AvailabilityHostDetail';
import { AvailabilityPeriodSelect } from './AvailabilityPeriodSelect';
import { offDevicesTiles } from './devicesList';
import {
  AVAILABILITY_DAYS_PARAM,
  AVAILABILITY_HOST_PARAM,
  AVAILABILITY_TABLE_MAX_HEIGHT,
  componentLabel,
  countTone,
  formatUnknownTime,
  formatUptime,
  formatUptimePct,
  parseAvailabilityDays,
  parseAvailabilityHost,
} from './helpers';

/** The group filter in the URL (`?group=<id>`), so Back from a device's detail keeps it. */
const GROUP_PARAM = 'group';

const stop = (e: { stopPropagation: () => void }) => e.stopPropagation();

/**
 * Monitoring -> Availability & SLA -> Devices (/monitoring/availability):
 * when each inventory device and its interfaces were up or down, from the
 * monitoring polls, over the period (`?days=`) and group (`?group=`) picked.
 * One page, no table tabs: the current state of each device with the
 * period's outages under it; a row opens that device's outages and state
 * changes (`?host=<id>`), its name its device page.
 */
export function AvailabilityTab() {
  const groups = useInventoryGroups();
  const fid = useId();
  const location = useLocation();
  const navigate = useNavigate();
  const [groupId, setGroupParam] = useParamFilter(GROUP_PARAM, parseAvailabilityHost);
  const [daysParam, setDaysParam] = useParamFilter(AVAILABILITY_DAYS_PARAM, parseAvailabilityDays);
  const days = daysParam ?? 7;

  const summary = useAvailabilitySummary(groupId, days);
  // Devices with monitoring Off are not tracked. The Devices list has no group
  // filter, so their count is shown for all groups only.
  const monitoring = useMonitoringSummary();
  const offTiles = groupId === null ? offDevicesTiles(monitoring.data) : [];
  const outages = useAvailabilityOutages({ groupId, days, limit: 200 });

  const s = summary.data;
  const hosts = s?.hosts ?? [];
  const hostsUp = s ? hosts.filter((h) => statusTone(h.current_state) === 'success').length : null;
  const cards: { label: string; value: string | number; tone?: Tone }[] = [
    { label: 'Devices tracked', value: s?.host_count ?? '-' },
    { label: 'Currently Up', value: hostsUp ?? '-', tone: countTone(hostsUp, 'success') },
    { label: 'Currently Down', value: s?.currently_down ?? '-', tone: countTone(s?.currently_down, 'danger') },
    { label: 'Avg Uptime', value: formatUptimePct(s?.avg_uptime_pct) },
    { label: `Outages (${days}d)`, value: s?.total_outages ?? '-' },
  ];

  /** Open a device's outages and state changes: a history entry, so Back closes it. */
  function openHost(hostId: number) {
    const params = new URLSearchParams(location.search);
    params.set(AVAILABILITY_HOST_PARAM, String(hostId));
    void navigate({ pathname: location.pathname, search: `?${params.toString()}` });
  }

  return (
    <div>
      <div className="toolbar">
        <AvailabilityPeriodSelect id={`${fid}-period`} days={days} onChange={(n) => setDaysParam(String(n))} />
        <label className="text-muted" htmlFor={`${fid}-group`}>Group:</label>
        <select
          id={`${fid}-group`}
          className="form-select"
          value={groupId ?? ''}
          onChange={(e) => setGroupParam(e.target.value || null)}
        >
          <option value="">All Groups</option>
          {(groups.data ?? []).map((g) => (
            <option key={g.id} value={g.id}>{groupLabel(g)}</option>
          ))}
        </select>
        <a
          className="btn"
          href={availabilityExportPath(groupId, days)}
          download="availability.csv"
          title="Download the devices of this period and group as a CSV file"
        >
          Export CSV
        </a>
      </div>

      <StatGrid compact>
        {cards.map((c) => (
          <StatTile key={c.label} center label={c.label} value={c.value} tone={c.tone} />
        ))}
        {offTiles.map(({ to, ...t }) => (
          <StatTile
            key={t.label}
            center
            label={t.label}
            value={t.value}
            title={t.title}
            onClick={to ? () => void navigate(to) : undefined}
          />
        ))}
      </StatGrid>

      {summary.error && !s ? (
        <QueryError what="availability summary" query={summary} />
      ) : summary.isPending ? (
        <LoadingState />
      ) : hosts.length === 0 ? (
        <EmptyState message="No availability data - run polls to begin tracking." />
      ) : (
        <DataTable stickyHeader maxHeight={AVAILABILITY_TABLE_MAX_HEIGHT}>
          <thead>
            <tr>
              <th>Name</th>
              <th>IP address</th>
              <th>State</th>
              <th style={{ textAlign: 'right' }}>Uptime</th>
              <th style={{ textAlign: 'right' }} title="Time with no known state, left out of the uptime">Unknown</th>
              <th style={{ textAlign: 'right' }}>Outages</th>
            </tr>
          </thead>
          <tbody>
            {hosts.map((h) => (
              <tr key={h.host_id} className="row-clickable" {...clickableProps(() => openHost(h.host_id), { role: null })}>
                <td onClick={stop}>
                  <DeviceLink hostId={h.host_id} name={h.hostname} address={h.ip_address} />
                </td>
                <td>{h.ip_address || '-'}</td>
                <td><StatusBadge status={h.current_state} /></td>
                <td style={{ textAlign: 'right' }}>{formatUptimePct(h.uptime_pct)}</td>
                <td style={{ textAlign: 'right' }}>{formatUnknownTime(h.unknown_seconds)}</td>
                <td style={{ textAlign: 'right' }}>{h.outage_count ?? '-'}</td>
              </tr>
            ))}
          </tbody>
        </DataTable>
      )}

      <section aria-labelledby={`${fid}-outages`} className="stack stack-sm" style={{ marginTop: 'var(--space-4)' }}>
        <h3 id={`${fid}-outages`} style={{ margin: 0 }}>Outages in the last {days} days</h3>
        {outages.error && !outages.data ? (
          <QueryError what="outages" query={outages} />
        ) : outages.isPending ? (
          <LoadingState />
        ) : !outages.data?.outages?.length ? (
          <EmptyState message={`No outages recorded in the last ${days} days.`} />
        ) : (
          <DataTable stickyHeader maxHeight={AVAILABILITY_TABLE_MAX_HEIGHT}>
            <thead>
              <tr>
                <th>Name</th>
                <th>Component</th>
                <th>Started</th>
                <th>Ended</th>
                <th style={{ textAlign: 'right' }}>Duration</th>
              </tr>
            </thead>
            <tbody>
              {outages.data.outages.map((o) => (
                <tr key={o.id} className="row-clickable" {...clickableProps(() => openHost(o.host_id), { role: null })}>
                  <td onClick={stop}><DeviceLink hostId={o.host_id} name={o.hostname} /></td>
                  <td>{componentLabel(o.entity_type, o.entity_id)}</td>
                  <td style={{ whiteSpace: 'nowrap' }}>{formatBackendDateTime(o.down_at)}</td>
                  <td style={{ whiteSpace: 'nowrap' }}>
                    {o.up_at ? formatBackendDateTime(o.up_at) : <span style={{ color: 'var(--danger)' }}>Ongoing</span>}
                  </td>
                  <td style={{ textAlign: 'right' }}>{o.duration_seconds != null ? formatUptime(o.duration_seconds) : '-'}</td>
                </tr>
              ))}
            </tbody>
          </DataTable>
        )}
      </section>

      <AvailabilityHostDetailFromUrl lookup={hosts} days={days} />
    </div>
  );
}
