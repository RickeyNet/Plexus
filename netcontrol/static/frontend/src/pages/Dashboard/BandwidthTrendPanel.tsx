import { useMemo } from 'react';
import { Link } from 'react-router';

import { DASHBOARD_REFRESH_MS, useTopInterfaces, type TopInterface } from '@/api/dashboard';
import { DeviceLink } from '@/components/DeviceLink';
import { ClampedRangeHint } from '@/components/TimeRangeBar';
import { devicePath } from '@/lib/devicePath';
import { TimeSeriesChart, type TimeSeries } from '@/lib/echart';
import { SERIES_COLORS } from '@/lib/themeColors';
import { useTimeRange } from '@/lib/timeRange-context';
import { clampPreset } from '@/lib/timeRangeMap';

import { PANEL_BODY_HEIGHT, PANEL_BODY_STYLE } from './helpers';
import { PanelError, PanelRangeEmpty } from './PanelStates';

// /api/dashboard/top-interfaces only knows 1h..7d and falls back to 6h otherwise.
const TOP_INTERFACE_RANGES = ['1h', '6h', '24h', '7d'] as const;

// Distinct line colors for up to 5 interfaces, from the theme's series palette.
const LINE_COLORS = SERIES_COLORS.slice(0, 5);

export function BandwidthTrendPanel() {
  const { range: globalRange } = useTimeRange();
  const range = clampPreset(globalRange, TOP_INTERFACE_RANGES);
  const query = useTopInterfaces({ range, limit: 5, refetchInterval: DASHBOARD_REFRESH_MS });
  const { data, isPending, error } = query;

  const series = useMemo<TimeSeries[]>(() => {
    const interfaces = data ?? [];
    return interfaces.map((iface, i) => ({
      name: labelFor(iface),
      color: LINE_COLORS[i % LINE_COLORS.length],
      data: iface.samples
        .filter((s) => s.ts != null)
        .map((s) => ({
          time: s.ts as string,
          // Sum in + out so each interface is one line; matches the "total
          // traffic on this port" mental model.
          value: (s.in_bps ?? 0) + (s.out_bps ?? 0),
        })),
    }));
  }, [data]);

  const hasData = series.some((s) => s.data.length > 0);

  return (
    <div className="glass-card card dashboard-overview-card">
      <div className="dashboard-overview-header">
        <h3 className="dashboard-overview-title">Busiest Interfaces</h3>
        <ClampedRangeHint requested={globalRange} shown={range} />
      </div>

      {isPending ? (
        <div className="skeleton skeleton-card" style={PANEL_BODY_STYLE} />
      ) : error && !data ? (
        <PanelError what="interface bandwidth" query={query} />
      ) : !hasData ? (
        <PanelRangeEmpty
          what="interface bandwidth samples"
          shown={range}
          allowed={TOP_INTERFACE_RANGES}
          hint="Bandwidth is sampled from the interface counters of devices polled over SNMP."
        />
      ) : (
        <>
          <TimeSeriesChart series={series} downloadName="Top interface bandwidth" area yAxisName="bps" height={PANEL_BODY_HEIGHT} />
          {/* The chart's series, each device a link to its page and each port to its interface detail (rule 1). */}
          <ul className="dashboard-series-links" aria-label="Interfaces charted">
            {(data ?? []).map((iface, i) => (
              <li key={`${iface.host_id}:${iface.if_index}`}>
                <span
                  className="dashboard-series-swatch"
                  style={{ background: LINE_COLORS[i % LINE_COLORS.length] }}
                  aria-hidden="true"
                />
                <DeviceLink hostId={iface.host_id} name={iface.hostname} />
                {': '}
                <Link to={devicePath(iface.host_id, 'interfaces', { if: iface.if_name || undefined })}>
                  {iface.if_name || `if ${iface.if_index}`}
                </Link>
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  );
}

function labelFor(iface: TopInterface): string {
  const host = iface.hostname || `host ${iface.host_id}`;
  const port = iface.if_name || `if ${iface.if_index}`;
  return `${host}: ${port}`;
}
