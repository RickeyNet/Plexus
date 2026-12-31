import { useMemo } from 'react';

import { type TopologyEntityRef, useTopologyEntityMetrics } from '@/api/monitoring';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { StatGrid, StatTile } from '@/components/StatTile';
import { TimeSeriesChart } from '@/lib/echart';

import { entityMetricCharts, entityValueCharts, formatTraffic } from './topologyMetrics';

/**
 * What the vendor measures of one tracked entity over the period, in its
 * detail view: the window means and a chart per measurement it has samples
 * of (an OPNsense gateway's latency, jitter and loss; a Meraki uplink's loss
 * and latency; a Cato WAN link's RTT, jitter and loss; a tunnel's traffic
 * in / out; a vSphere host's, virtual machine's or datastore's CPU, memory,
 * storage, disk latency and traffic, with a break where a collection did
 * not read a value).
 */
export function TopologyEntityMeasurements({ entity, days }: { entity: TopologyEntityRef; days: number }) {
  const history = useTopologyEntityMetrics(entity, days);
  const charts = useMemo(
    () => [...entityMetricCharts(history.data?.samples ?? []), ...entityValueCharts(history.data?.values ?? [])],
    [history.data],
  );
  const summary = history.data?.summary;
  const tiles = [
    { label: 'Avg latency', value: summary?.avg_latency_ms, text: (v: number) => `${v.toFixed(1)} ms` },
    { label: 'Avg jitter', value: summary?.jitter_ms, text: (v: number) => `${v.toFixed(1)} ms` },
    { label: 'Avg loss', value: summary?.avg_packet_loss_pct, text: (v: number) => `${v.toFixed(2)}%` },
  ].filter((t) => typeof t.value === 'number');
  const traffic = formatTraffic(summary?.avg_in_bps, summary?.avg_out_bps);

  if (history.error && !history.data) return <QueryError what="measurements" query={history} />;
  if (history.isPending) return <LoadingState />;
  return (
    <div className="stack">
      {(tiles.length > 0 || traffic !== '-') && (
        <StatGrid compact>
          {tiles.map((t) => (
            <StatTile key={t.label} center label={`${t.label} (${days}d)`} value={t.text(t.value as number)} />
          ))}
          {traffic !== '-' && <StatTile center label={`Avg traffic (${days}d)`} value={traffic} />}
        </StatGrid>
      )}
      {charts.length === 0 ? (
        <EmptyState compact message={`No measurements retained for the last ${days} days.`} />
      ) : (
        charts.map((c) => (
          <div className="card" key={c.key}>
            <div style={{ fontWeight: 600, marginBottom: '0.5rem' }}>{c.title}</div>
            <TimeSeriesChart series={c.series} downloadName={`${c.title} ${entity.entity_type} ${entity.entity_id}`} unit={c.unit} valueFormatter={c.valueFormatter} yMin={0} height={200} />
          </div>
        ))
      )}
    </div>
  );
}
