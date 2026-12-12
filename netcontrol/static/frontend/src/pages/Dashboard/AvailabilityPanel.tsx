import { useMemo } from 'react';
import { Link } from 'react-router';

import { DASHBOARD_REFRESH_MS, type DeviceHealth } from '@/api/dashboard';
import { useAvailabilitySummary } from '@/api/monitoring';
import { Badge } from '@/components/Badge';
import { QueryError } from '@/components/QueryError';
import { StatGrid, StatTile } from '@/components/StatTile';
import { formatBackendDateTime } from '@/lib/datetime';
import type { Tone } from '@/lib/severity';

import { formatUptimePct } from '../Monitoring/helpers';
import { type DownKind, describeDownDevice, downDeviceName, downDevices, leastAvailable } from './availability';
import { CountLink } from './CountLink';
import { countNoun, devicesPanelLink } from './dashboardLinks';
import { AVAILABILITY_LINK } from './sourceHealth';
import { devicePath } from '@/lib/devicePath';

/** Rows the panel lists before it links to the rest. */
const DOWN_ROWS = 8;
const LEAST_AVAILABLE_ROWS = 5;
const WEEK_DAYS = 7;

const KIND_BADGE: Record<DownKind, { tone: Tone; label: string; solid?: boolean }> = {
  down: { tone: 'danger', label: 'Down', solid: true },
  failing: { tone: 'warning', label: 'No answer' },
  unreachable: { tone: 'neutral', label: 'Unreachable' },
};

/**
 * Uptime of the inventory hosts over the last day and week (from the poll
 * results, so the ping alone is enough) and the devices that are down now:
 * for how long, and behind which down device.
 */
export function AvailabilityPanel({ devices }: { devices: DeviceHealth[] }) {
  const day = useAvailabilitySummary(null, 1, DASHBOARD_REFRESH_MS);
  const week = useAvailabilitySummary(null, WEEK_DAYS, DASHBOARD_REFRESH_MS);
  const down = useMemo(() => downDevices(devices), [devices]);
  const least = useMemo(() => leastAvailable(week.data?.hosts, LEAST_AVAILABLE_ROWS), [week.data]);
  const failed = week.error && !week.data ? week : day.error && !day.data ? day : null;
  const outages = week.data?.total_outages;

  return (
    <div className="glass-card card dashboard-overview-card">
      <div className="dashboard-overview-header">
        <h3 className="dashboard-overview-title">Availability</h3>
        <Link to={AVAILABILITY_LINK} className="text-muted" style={{ fontSize: '0.85em' }}>
          Uptime and outages per host &rarr;
        </Link>
      </div>
      <StatGrid compact>
        <StatTile label="Uptime, 24 hours" value={formatUptimePct(day.data?.avg_uptime_pct)} />
        <StatTile
          label="Uptime, 7 days"
          value={formatUptimePct(week.data?.avg_uptime_pct)}
          hint={outages == null ? undefined : countNoun(outages, 'outage', 'outages')}
        />
        <StatTile label="Down now" value={down.length} tone={down.length > 0 ? 'danger' : undefined} />
      </StatGrid>
      {failed && <QueryError what="uptime figures" query={failed} />}
      {down.length > 0 ? (
        <>
          {down.slice(0, DOWN_ROWS).map((row) => {
            const badge = KIND_BADGE[row.kind];
            const since = row.device.down_since;
            return (
              <div className="dashboard-alert-item" key={row.device.host_id ?? downDeviceName(row)}>
                <Badge tone={badge.tone} solid={badge.solid} size="sm">
                  {badge.label}
                </Badge>
                <span className="dashboard-alert-host">
                  <CountLink
                    to={row.device.host_id == null ? null : devicePath(row.device.host_id)}
                    label={`Open ${downDeviceName(row)}`}
                  >
                    {downDeviceName(row)}
                  </CountLink>
                </span>
                <span
                  className="dashboard-alert-msg"
                  title={row.downSeconds != null && since ? `Down since ${formatBackendDateTime(since)}` : undefined}
                >
                  {describeDownDevice(row)}
                </span>
              </div>
            );
          })}
          {down.length > DOWN_ROWS && (
            <div style={{ marginTop: '0.5rem', fontSize: '0.85em' }}>
              <Link to={devicesPanelLink('critical')}>
                {countNoun(down.length - DOWN_ROWS, 'more device is', 'more devices are')} down: show them in Devices
              </Link>
            </div>
          )}
        </>
      ) : (
        <>
          <p className="text-muted" style={{ margin: '0.25rem 0 0' }}>
            No device is down.
          </p>
          {least.length > 0 && (
            <>
              <h4 style={{ margin: '1rem 0 0.25rem', fontSize: '0.95em' }}>Least available, 7 days</h4>
              {least.map((h) => (
                <div className="dashboard-alert-item" key={h.host_id}>
                  <span className="dashboard-alert-host">
                    <CountLink to={devicePath(h.host_id)} label={`Open ${h.hostname ?? h.ip_address ?? 'the device'}`}>
                      {h.hostname || h.ip_address || `Host ${h.host_id}`}
                    </CountLink>
                  </span>
                  <span className="dashboard-alert-msg">
                    {formatUptimePct(h.uptime_pct)} uptime, {countNoun(h.outage_count ?? 0, 'outage', 'outages')}
                  </span>
                </div>
              ))}
            </>
          )}
        </>
      )}
    </div>
  );
}
