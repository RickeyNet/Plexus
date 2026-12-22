import { useSearchParams } from 'react-router';

import {
  type TopDeviceAlerts,
  type TopDevicePollMetric,
  type TopFlappingInterface,
  type TopInterfaceUtilization,
  useTopDeviceAlerts,
  useTopDeviceLoss,
  useTopDeviceResponseTime,
  useTopInterfaceFlaps,
  useTopInterfaceUtilization,
} from '@/api/dashboard';
import { DataTable } from '@/components/DataTable';
import { DeviceLink } from '@/components/DeviceLink';
import { EmptyState } from '@/components/EmptyState';
import { PageHeader } from '@/components/PageHeader';
import { PageHelp } from '@/components/PageHelp';
import { QueryError } from '@/components/QueryError';
import { interfaceLabel } from '@/pages/Dashboard/topDevices';
import { flapRowKey } from './flapRowKey';
import {
  TOP_LIST_COUNTS,
  TOP_LIST_PERIODS,
  formatChangeTime,
  formatLoss,
  formatResponseTime,
  formatSpeed,
  formatUtilization,
  parseTopCount,
  parseTopPeriod,
} from '@/lib/topList';

/**
 * Top lists: the busiest interfaces by utilization percent and the devices
 * with the most packet loss and the slowest responses, for a chosen
 * count and period. Count and period are the `count=` and `period=` values of
 * the address, so a copied link shows the same list. The list holds only the
 * devices the signed-in user may read.
 */
export function TopLists() {
  const [params, setParams] = useSearchParams();
  const count = parseTopCount(params.get('count'));
  const period = parseTopPeriod(params.get('period'));
  const query = useTopInterfaceUtilization({ period, count });
  const loss = useTopDeviceLoss({ period, count });
  const responseTime = useTopDeviceResponseTime({ period, count });
  const flaps = useTopInterfaceFlaps({ period, count });
  const alerts = useTopDeviceAlerts({ period, count });

  const set = (key: 'count' | 'period', value: string) => {
    const next = new URLSearchParams(params);
    next.set(key, value);
    setParams(next, { replace: true });
  };

  return (
    <div className="stack">
      <PageHeader title="Top lists" />
      <PageHelp
        guide="Dashboard#top-lists"
        pageKey="top-lists"
        title="Top lists"
        text="Ranks the interfaces of the devices you can see by their average utilization percent (the busier direction's share of the link speed), the devices by their average packet loss and response time, the interfaces that changed between up and down most often, and the devices with the most alerts, over the chosen period. Choose how many to list. The count and period are in the address, so a copied link shows the same list."
      />
      <div className="filter-bar" style={{ display: 'flex', gap: 'var(--space-2)', flexWrap: 'wrap', alignItems: 'end' }}>
        <div className="form-group">
          <label className="form-label" htmlFor="top-count">Show</label>
          <select id="top-count" className="form-select form-select-sm" value={count} onChange={(e) => set('count', e.target.value)}>
            {TOP_LIST_COUNTS.map((n) => (
              <option key={n} value={n}>Top {n}</option>
            ))}
          </select>
        </div>
        <div className="form-group">
          <label className="form-label" htmlFor="top-period">Period</label>
          <select id="top-period" className="form-select form-select-sm" value={period} onChange={(e) => set('period', e.target.value)}>
            {TOP_LIST_PERIODS.map((p) => (
              <option key={p} value={p}>Last {p.replace('h', ' hours').replace(/^1 hours$/, '1 hour')}</option>
            ))}
          </select>
        </div>
      </div>
      <section className="glass-card card" aria-label="Interfaces by utilization">
        <h3 className="dashboard-overview-title">Interfaces by utilization percent</h3>
        {query.isPending ? (
          <div className="skeleton skeleton-card" />
        ) : query.error && !query.data ? (
          <QueryError what="the interface utilization" query={query} />
        ) : !query.data || query.data.length === 0 ? (
          <EmptyState
            compact
            message="No interface utilization in this period"
            description="Utilization is read from the interface counters of devices polled over SNMP that report a link speed."
          />
        ) : (
          <UtilizationTable rows={query.data} />
        )}
      </section>
      <DeviceRanking
        label="Devices by packet loss"
        title="Devices by packet loss"
        query={loss}
        what="the packet loss"
        valueHeader="Average loss"
        peakHeader="Peak loss"
        format={formatLoss}
        empty="No packet loss in this period"
        emptyHint="A device is listed when its polls measured packet loss above 0%."
      />
      <section className="glass-card card" aria-label="Flapping interfaces">
        <h3 className="dashboard-overview-title">Flapping interfaces</h3>
        {flaps.isPending ? (
          <div className="skeleton skeleton-card" />
        ) : flaps.error && !flaps.data ? (
          <QueryError what="the flapping interfaces" query={flaps} />
        ) : !flaps.data || flaps.data.length === 0 ? (
          <EmptyState compact message="No interface changed state in this period" description="An interface is listed each time it goes up or down after it was first seen." />
        ) : (
          <FlapTable rows={flaps.data} />
        )}
      </section>
      <section className="glass-card card" aria-label="Devices with the most alerts">
        <h3 className="dashboard-overview-title">Devices with the most alerts</h3>
        {alerts.isPending ? (
          <div className="skeleton skeleton-card" />
        ) : alerts.error && !alerts.data ? (
          <QueryError what="the alert counts" query={alerts} />
        ) : !alerts.data || alerts.data.length === 0 ? (
          <EmptyState compact message="No alerts in this period" description="Alerts raised in the period count, whatever their state now." />
        ) : (
          <AlertCountTable rows={alerts.data} />
        )}
      </section>
      <DeviceRanking
        label="Devices by response time"
        title="Devices by response time"
        query={responseTime}
        what="the response time"
        valueHeader="Average response"
        peakHeader="Slowest response"
        format={formatResponseTime}
        empty="No response times in this period"
        emptyHint="Response times come from polls that measured one."
      />
    </div>
  );
}

function DeviceRanking({
  label,
  title,
  query,
  what,
  valueHeader,
  peakHeader,
  format,
  empty,
  emptyHint,
}: {
  label: string;
  title: string;
  query: ReturnType<typeof useTopDeviceLoss>;
  what: string;
  valueHeader: string;
  peakHeader: string;
  format: (value: number) => string;
  empty: string;
  emptyHint: string;
}) {
  return (
    <section className="glass-card card" aria-label={label}>
      <h3 className="dashboard-overview-title">{title}</h3>
      {query.isPending ? (
        <div className="skeleton skeleton-card" />
      ) : query.error && !query.data ? (
        <QueryError what={what} query={query} />
      ) : !query.data || query.data.length === 0 ? (
        <EmptyState compact message={empty} description={emptyHint} />
      ) : (
        <DataTable compact aria-label={`${title}, ranked`}>
          <thead>
            <tr>
              <th scope="col">#</th>
              <th scope="col">Device</th>
              <th scope="col">Address</th>
              <th scope="col">{valueHeader}</th>
              <th scope="col">{peakHeader}</th>
            </tr>
          </thead>
          <tbody>
            {query.data.map((row: TopDevicePollMetric, i: number) => (
              <tr key={row.host_id}>
                <td>{i + 1}</td>
                <td><DeviceLink hostId={row.host_id} name={row.hostname} /></td>
                <td>{row.ip_address || '-'}</td>
                <td>{format(row.value)}</td>
                <td>{format(row.peak_value)}</td>
              </tr>
            ))}
          </tbody>
        </DataTable>
      )}
    </section>
  );
}

function FlapTable({ rows }: { rows: TopFlappingInterface[] }) {
  return (
    <DataTable compact aria-label="Interfaces ranked by state changes">
      <thead>
        <tr>
          <th scope="col">#</th>
          <th scope="col">Device</th>
          <th scope="col">Interface</th>
          <th scope="col">Changes</th>
          <th scope="col">Last change</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((row, i) => (
          <tr key={flapRowKey(row, i)}>
            <td>{i + 1}</td>
            <td><DeviceLink hostId={row.host_id} name={row.hostname} /></td>
            <td>{interfaceLabel(row)}</td>
            <td>{row.flap_count}</td>
            <td>{formatChangeTime(row.last_change_at)}</td>
          </tr>
        ))}
      </tbody>
    </DataTable>
  );
}

function AlertCountTable({ rows }: { rows: TopDeviceAlerts[] }) {
  return (
    <DataTable compact aria-label="Devices ranked by alerts">
      <thead>
        <tr>
          <th scope="col">#</th>
          <th scope="col">Device</th>
          <th scope="col">Address</th>
          <th scope="col">Alerts</th>
          <th scope="col">Open</th>
          <th scope="col">Critical</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((row, i) => (
          <tr key={row.host_id}>
            <td>{i + 1}</td>
            <td><DeviceLink hostId={row.host_id} name={row.hostname} /></td>
            <td>{row.ip_address || '-'}</td>
            <td>{row.alert_count}</td>
            <td>{row.open_count}</td>
            <td>{row.critical_count}</td>
          </tr>
        ))}
      </tbody>
    </DataTable>
  );
}

function UtilizationTable({ rows }: { rows: TopInterfaceUtilization[] }) {
  return (
    <DataTable compact aria-label="Interfaces ranked by utilization percent">
      <thead>
        <tr>
          <th scope="col">#</th>
          <th scope="col">Device</th>
          <th scope="col">Interface</th>
          <th scope="col">Speed</th>
          <th scope="col">Average</th>
          <th scope="col">Peak</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((row, i) => (
          <tr key={`${row.host_id}:${row.if_index ?? row.if_name}`}>
            <td>{i + 1}</td>
            <td><DeviceLink hostId={row.host_id} name={row.hostname} /></td>
            <td>{interfaceLabel(row)}</td>
            <td>{formatSpeed(row.if_speed_mbps)}</td>
            <td>{formatUtilization(row.utilization_pct)}</td>
            <td>{formatUtilization(row.peak_utilization_pct)}</td>
          </tr>
        ))}
      </tbody>
    </DataTable>
  );
}
