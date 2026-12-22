/**
 * The Dashboard's network health figure and its trend: the share of the
 * polled devices the caller reads that are healthy now, and over the selected
 * time range, from the stored health history
 * (`GET /api/monitoring/health-trend`, `netcontrol/health_history.py`).
 */
import { useMemo } from 'react';

import { useNetworkHealth } from '@/api/dashboard';
import { TimeSeriesChart } from '@/lib/echart';
import { ClampedRangeHint } from '@/components/TimeRangeBar';
import { useTimeRange } from '@/lib/timeRange-context';
import { HEALTH_RANGES, clampPreset, describePreset, toHours } from '@/lib/timeRangeMap';

import { PANEL_BODY_HEIGHT, PANEL_BODY_STYLE } from './helpers';
import { PanelEmpty, PanelError } from './PanelStates';

export function NetworkHealthPanel() {
  const { range: globalRange } = useTimeRange();
  const range = clampPreset(globalRange, HEALTH_RANGES);
  const query = useNetworkHealth(toHours(range), true);
  const data = query.data;

  // Stretches with no stored state are left off the line, not drawn as 0%.
  // They can only lead it: a stored state holds until the next one.
  const series = useMemo(() => {
    const points = (data?.points ?? []).flatMap((p) => (p.score == null ? [] : [{ time: p.at, value: p.score }]));
    return points.length ? [{ name: 'Healthy devices (%)', data: points, color: 'var(--success)' }] : [];
  }, [data]);
  const missing = data ? data.hosts - data.known : 0;

  return (
    <section className="glass-card card dashboard-overview-card" aria-label="Network health">
      <div className="dashboard-overview-header">
        <h3 className="dashboard-overview-title">Network Health</h3>
        <ClampedRangeHint requested={globalRange} shown={range} />
      </div>

      {data && (
        <div className="dashboard-response-summary">
          <div className="dashboard-response-stat">
            <span className="dashboard-response-stat-label">Healthy now</span>
            <span className="dashboard-response-stat-value">{data.score == null ? '-' : `${data.score}%`}</span>
          </div>
          {data.known > 0 && (
            <span style={{ color: 'var(--text-muted)', fontSize: '0.82rem', alignSelf: 'center' }}>
              {data.healthy} of {data.known} device{data.known === 1 ? '' : 's'}
              {missing > 0 && `; ${missing} more with no health history yet`}
            </span>
          )}
        </div>
      )}

      {query.isPending ? (
        <div className="skeleton skeleton-card" style={PANEL_BODY_STYLE} />
      ) : query.error && !data ? (
        <PanelError what="network health" query={query} />
      ) : series.length === 0 ? (
        <PanelEmpty
          message={`No health history in ${describePreset(range)}`}
          description="A device's health is stored at its next poll, while polling is on."
        />
      ) : (
        <TimeSeriesChart series={series} downloadName="Network health" area yAxisName="%" unit="%" yMin={0} yMax={100} height={PANEL_BODY_HEIGHT} />
      )}
    </section>
  );
}
