import { useMemo } from 'react';
import { Link } from 'react-router';

import { type InterfaceTimeSeriesResult, type MonitoringPoll, useInterfaceErrorSummary } from '@/api/deviceDetail';
import { useHostQos } from '@/api/qos';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { ChartNote } from '@/components/ChartNote';
import { interfaceCompareLink } from '@/lib/metricCompare';
import { compareSeries, type PreviousQuery } from '@/lib/compare';
import { HostChart } from './HostChart';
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
          {ifIndex != null && (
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
          <div>
            <div style={{ fontWeight: 600, marginBottom: 'var(--space-1)' }}>Traffic</div>
            {traffic.some((s) => s.data.length > 0) ? (
              <HostChart hostId={hostId} height={180} area yAxisName="bps" series={traffic} />
            ) : (
              <p className="text-muted" style={{ margin: 0, fontSize: '0.85rem' }}>
                No traffic samples in this range.
              </p>
            )}
            <ChartNote text={note} />
          </div>
          <div>
            <div style={{ fontWeight: 600, marginBottom: 'var(--space-1)' }}>Errors and discards</div>
            <InterfaceErrors hostId={hostId} range={range} ifIndex={ifIndex} />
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
