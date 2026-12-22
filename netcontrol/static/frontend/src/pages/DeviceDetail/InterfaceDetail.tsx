import { useMemo } from 'react';
import { Link } from 'react-router';

import { type InterfaceTimeSeriesResult, type MonitoringPoll, useInterfaceErrorSummary } from '@/api/deviceDetail';
import { useDeviceNeighbors } from '@/api/deviceNeighbors';
import { useMonitoringAlerts } from '@/api/monitoring';
import { useHostQos } from '@/api/qos';
import { DeviceLink } from '@/components/DeviceLink';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { ChartNote } from '@/components/ChartNote';
import { useAuthStatus } from '@/api/auth';
import { interfaceCompareLink } from '@/lib/metricCompare';
import { canUseFeature } from '@/lib/tabGating';
import { compareSeries, type PreviousQuery } from '@/lib/compare';
import { HostChart } from './HostChart';
import { formatRate, formatSpeed } from './format';
import { formatPct, interfaceLoad, interfaceNeighbors, opticAlarms } from './interfaceLevels';
import { interfaceRows, trafficSeries } from './interfaceTraffic';
import { TIME_RANGE_PRESETS, type TimeRange } from '@/lib/timeRange-context';
import { clampPreset, toDays } from '@/lib/timeRangeMap';

import { InterfaceErrors } from './ErrorTrendingTab';
import { pollInterfaces, resolveIfIndex } from './interfaceParts';
import { InterfaceQos } from './QosTab';

/**
 * The detail of one interface row of the Interfaces tab (`?if=<name>`): its
 * state, its traffic over the range, its errors and error events, and the
 * classes of its QoS policies.
 */
export function InterfaceDetail({
  hostId,
  range,
  name,
  ifData,
  previous,
  latestPoll,
  closeTo,
  flowTo,
}: {
  hostId: number;
  range: TimeRange;
  name: string;
  ifData: InterfaceTimeSeriesResult | undefined;
  /** The period before the range, while comparing. */
  previous?: PreviousQuery<InterfaceTimeSeriesResult>;
  latestPoll: MonitoringPoll | null;
  /** The Interfaces tab without this detail. */
  closeTo: string;
  /** The Flow tab cut to this interface (its top talkers); null when flow analysis is hidden. */
  flowTo?: string | null;
}) {
  const canCompare = canUseFeature('monitoring', useAuthStatus().data);
  const errors = useInterfaceErrorSummary(hostId, toDays(clampPreset(range, TIME_RANGE_PRESETS)));
  const qos = useHostQos(hostId);
  const ifIndex = resolveIfIndex(name, {
    poll: latestPoll,
    ifData,
    errors: errors.data?.interfaces,
    qos: qos.data?.classes,
  });
  const status = pollInterfaces(latestPoll).find((i) => i.if_index === ifIndex)?.status;
  const { series: traffic, note } = useMemo(
    () =>
      compareSeries(trafficSeries(interfaceRows(ifData, ifIndex)), { data: ifData, previous }, (before) =>
        trafficSeries(interfaceRows(before, ifIndex)),
      ),
    [ifData, ifIndex, previous],
  );

  const load = useMemo(
    () => interfaceLoad(
        interfaceRows(ifData, ifIndex),
        (ifData?.latest ?? []).filter((d) => d.if_index === ifIndex),
      ),
    [ifData, ifIndex],
  );
  const optics = useMonitoringAlerts({ host_id: hostId, metric: 'optic_level_alarm', state: 'unresolved', limit: 100 });
  const alarms = useMemo(() => opticAlarms(optics.data?.alerts ?? [], name), [optics.data, name]);

  const neighborsQuery = useDeviceNeighbors(hostId);
  const connected = useMemo(
    () => interfaceNeighbors(neighborsQuery.data?.neighbors ?? [], name),
    [neighborsQuery.data, name],
  );

  const stillLoading = ifIndex == null && (errors.isLoading || qos.isLoading);
  return (
    <section id="interface-detail" className="card-inset stack" style={{ minWidth: 0 }} aria-label={`Interface ${name}`}>
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 'var(--space-2)' }}>
        <h4 style={{ margin: 0, fontSize: '0.95rem' }}>
          Interface {name}
          {status && (
            <span
              className={`badge ${status === 'up' ? 'badge-success' : status === 'admin_down' ? 'badge-secondary' : 'badge-danger'}`}
              style={{ marginLeft: 'var(--space-2)' }}
            >
              {status === 'admin_down' ? 'Admin Down' : status === 'up' ? 'Up' : 'Down'}
            </span>
          )}
        </h4>
        <span style={{ display: 'inline-flex', gap: 'var(--space-2)' }}>
          {flowTo && (
            <Link to={flowTo} className="btn btn-sm btn-secondary">
              Top talkers on {name}
            </Link>
          )}
          {ifIndex != null && canCompare && (
            <Link to={interfaceCompareLink(hostId, ifIndex)} className="btn btn-sm btn-secondary">
              Compare metrics
            </Link>
          )}
          <Link to={closeTo} className="btn btn-sm btn-ghost" aria-label={`Close the detail of ${name}`}>
            Close
          </Link>
        </span>
      </div>
      {stillLoading ? (
        <LoadingState text="Loading the interface…" />
      ) : ifIndex == null ? (
        <EmptyState compact message={`No interface named ${name} on this device`} />
      ) : (
        <>
          <dl
            aria-label="Load"
            style={{ display: 'flex', flexWrap: 'wrap', gap: 'var(--space-4)', margin: 0, fontSize: '0.85rem' }}
          >
            <Stat label="Speed" value={load.speedMbps == null ? 'Unknown' : formatSpeed(load.speedMbps)} />
            <Stat label="Utilization" value={formatPct(load.latestPct)} />
            <Stat label="Peak in range" value={formatPct(load.peakPct)} />
            <Stat label="In" value={load.inBps == null ? '-' : formatRate(load.inBps)} />
            <Stat label="Out" value={load.outBps == null ? '-' : formatRate(load.outBps)} />
          </dl>
          {load.speedMbps == null && load.samples > 0 && (
            <p className="text-muted" style={{ margin: 0, fontSize: '0.85rem' }}>
              The device reports no speed for this interface, so there is no utilization percent.
            </p>
          )}
          <div>
            <div style={{ fontWeight: 600, marginBottom: 'var(--space-1)' }}>Connected device</div>
            {neighborsQuery.isLoading ? (
              <LoadingState text="Loading the connected device…" />
            ) : connected.length > 0 ? (
              <ul style={{ margin: 0, paddingLeft: 'var(--space-4)', fontSize: '0.85rem' }}>
                {connected.map((n) => (
                  <li key={`${n.neighbor_host_id ?? n.neighbor_name}|${n.neighbor_interface}`}>
                    <DeviceLink hostId={n.neighbor_host_id} name={n.neighbor_name} address={n.neighbor_ip} />
                    {n.neighbor_interface && <> on {n.neighbor_interface}</>}
                    {n.neighbor_ip && <span className="text-muted"> ({n.neighbor_ip})</span>}
                    {n.protocol && <span className="text-muted"> via {n.protocol.toUpperCase()}</span>}
                  </li>
                ))}
              </ul>
            ) : (
              <p className="text-muted" style={{ margin: 0, fontSize: '0.85rem' }}>
                {neighborsQuery.isError
                  ? 'The connected device could not be loaded.'
                  : 'No connected device is reported on this interface. CDP and LLDP list only devices that announce themselves and that you may read.'}
              </p>
            )}
          </div>
          <div>
            <div style={{ fontWeight: 600, marginBottom: 'var(--space-1)' }}>Optic levels</div>
            {optics.isLoading ? (
              <LoadingState text="Loading optic alarms…" />
            ) : optics.isError ? (
              <p className="text-muted" style={{ margin: 0, fontSize: '0.85rem' }}>
                The optic alarms could not be loaded, so this interface&apos;s optic state is unknown.
              </p>
            ) : alarms.length > 0 ? (
              <ul style={{ margin: 0, paddingLeft: 'var(--space-4)', fontSize: '0.85rem' }}>
                {alarms.map((a) => (
                  <li key={a.id}>
                    <span className={`badge ${a.severity === 'critical' ? 'badge-danger' : 'badge-warning'}`}>{a.severity}</span>{' '}
                    {a.message}
                  </li>
                ))}
              </ul>
            ) : (
              <p className="text-muted" style={{ margin: 0, fontSize: '0.85rem' }}>
                No optic alarm is open for this interface. The device reports an optic&apos;s light level only
                when it is outside its thresholds, so a level in range is not shown, and an interface with no
                optic has none.
              </p>
            )}
          </div>
          <div>
            <div style={{ fontWeight: 600, marginBottom: 'var(--space-1)' }}>Traffic</div>
            {traffic.some((s) => s.data.length > 0) ? (
              <HostChart
                hostId={hostId}
                height={180}
                area
                yAxisName="bps"
                downloadName={`Traffic ${name}`}
                series={traffic}
              />
            ) : (
              <p className="text-muted" style={{ margin: 0, fontSize: '0.85rem' }}>
                No traffic samples in this range.
              </p>
            )}
            <ChartNote text={note} />
          </div>
          <div>
            <div style={{ fontWeight: 600, marginBottom: 'var(--space-1)' }}>Errors and discards</div>
            <InterfaceErrors hostId={hostId} range={range} ifIndex={ifIndex} ifName={name} />
          </div>
          <div>
            <div style={{ fontWeight: 600, marginBottom: 'var(--space-1)' }}>QoS</div>
            <InterfaceQos hostId={hostId} range={range} ifIndex={ifIndex} />
          </div>
        </>
      )}
    </section>
  );
}

function Stat({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <dt className="text-muted">{label}</dt>
      <dd style={{ margin: 0, fontWeight: 600 }}>{value}</dd>
    </div>
  );
}
