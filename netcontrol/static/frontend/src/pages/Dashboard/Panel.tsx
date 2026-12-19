import { useMemo } from 'react';

import {
  type Annotation,
  type DashboardPanel,
  type MetricSample,
  DASHBOARD_REFRESH_MS,
  useAnnotations,
  useDashboard,
  useExtraMetricsQueries,
  useMetricsQuery,
} from '@/api/dashboard';
import { useMonitoringAlerts } from '@/api/monitoring';
import { Badge, SeverityBadge } from '@/components/Badge';
import { DeleteButton } from '@/components/DeleteButton';
import { DeviceLink } from '@/components/DeviceLink';
import { EmptyState } from '@/components/EmptyState';
import { formatBackendDateTime, formatBackendTime, formatRelativeTime } from '@/lib/datetime';
import { BarChart, GaugeChart, HeatmapChart, TimeSeriesChart } from '@/lib/echart';
import type { TimeRange } from '@/lib/timeRange-context';
import { alertDetailLink } from '@/pages/Monitoring/helpers';

import { CountLink } from './CountLink';

import {
  HEALTH_COLORS,
  HEALTH_LABELS,
  MIN_PANEL_ROWS,
  alertListQuery,
  meanSampleValue,
  panelExtraMetrics,
  panelHosts,
  parsePanelQuery,
  rankHosts,
  resolvePanelValue,
  sampleValue,
  statusPanelDevices,
  textPanelText,
  type HealthStatus,
} from './helpers';

interface PanelProps {
  panel: DashboardPanel;
  variables: Record<string, string>;
  range: TimeRange;
  editing: boolean;
  onEdit: (panel: DashboardPanel) => void;
  onDelete: (panel: DashboardPanel) => void;
}

export function Panel({ panel, variables, range, editing, onEdit, onDelete }: PanelProps) {
  const raw = parsePanelQuery(panel.metric_query_json);
  const metric = resolvePanelValue(raw.metric, variables, 'cpu_percent');
  const host = resolvePanelValue(raw.host, variables, '*');
  const group = raw.group ? resolvePanelValue(raw.group, variables, '*') : null;
  const groupNum = group && group !== '*' ? Number(group) : null;

  const isAlertList = panel.chart_type === 'alertlist';
  const isStatus = panel.chart_type === 'status';
  const isText = panel.chart_type === 'text';
  const query = useMetricsQuery({
    metric,
    host,
    range,
    group: groupNum != null && Number.isFinite(groupNum) ? groupNum : null,
    // An alert list reads alerts and a status panel device health, not samples.
    enabled: !isAlertList && !isStatus && !isText,
    // A custom panel refreshes on the Dashboard's interval.
    refetchInterval: DASHBOARD_REFRESH_MS,
  });

  // Legacy parity: deployment/config/alert markers only overlay line charts.
  const isLine = !['gauge', 'bar', 'heatmap', 'table', 'toplist', 'alertlist', 'status', 'text'].includes(panel.chart_type);
  const annotationsQuery = useAnnotations({
    host,
    range,
    enabled: isLine,
    refetchInterval: isLine ? DASHBOARD_REFRESH_MS : false,
  });

  // Further metrics are drawn on a line chart only; any other type keeps its one metric.
  const extraMetrics = isLine ? panelExtraMetrics(raw) : [];
  const extraQueries = useExtraMetricsQueries(extraMetrics, {
    host,
    range,
    group: groupNum != null && Number.isFinite(groupNum) ? groupNum : null,
    enabled: extraMetrics.length > 0,
    refetchInterval: DASHBOARD_REFRESH_MS,
  });
  const extras = extraMetrics.map((m, i) => ({
    metric: m,
    items: extraQueries[i]?.data?.data ?? [],
    isPending: extraQueries[i]?.isPending ?? false,
    error: extraQueries[i]?.error ?? null,
  }));

  const items = query.data?.data ?? [];

  const gridStyle: React.CSSProperties = {
    gridColumn: `span ${panel.grid_w || 6}`,
    // Rows are a fixed unit (.dashboard-grid), so this sets the panel's height.
    gridRow: `span ${Math.max(panel.grid_h || 4, MIN_PANEL_ROWS)}`,
  };

  return (
    <div className={`dashboard-panel${editing ? ' editing' : ''}`} style={gridStyle}>
      <div className="panel-header">
        <span className="panel-title">{panel.title || 'Untitled'}</span>
        {editing && (
          <div className="panel-actions" style={{ display: 'flex', gap: '0.25rem' }}>
            <button
              type="button"
              className="btn btn-xs btn-secondary"
              aria-label={`Edit panel ${panel.title || 'Untitled'}`}
              onClick={() => onEdit(panel)}
            >
              Edit
            </button>
            <DeleteButton
              size="xs"
              label="Remove"
              aria-label={`Remove panel ${panel.title || 'Untitled'}`}
              onClick={() => onDelete(panel)}
            />
          </div>
        )}
      </div>
      <div className="panel-chart-container">
        {isText ? (
          // Text is a React child, never HTML or a variable, so markup in it stays inert.
          <div aria-label="Panel text" style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', overflow: 'auto', height: '100%' }}>
            {textPanelText(raw.text)}
          </div>
        ) : isAlertList ? (
          <AlertListPanelBody host={host} raw={raw} />
        ) : isStatus ? (
          <StatusPanelBody host={host} group={group} limit={raw.limit} />
        ) : (
          <PanelBody
            chartType={panel.chart_type}
            metric={metric}
            items={items}
            isPending={query.isPending}
            error={query.error}
            annotations={annotationsQuery.data}
            extras={extras}
            limit={raw.limit}
            order={raw.order}
            title={panel.title || metric}
          />
        )}
      </div>
      {/* The server's row cap cut the oldest samples: averages and rankings cover a shorter span than the range. */}
      {query.data?.truncated && !isAlertList && !isStatus && !isText && (
        <div className="text-muted" role="note" style={{ fontSize: '0.75rem' }}>
          Too many samples for this range: the oldest were left out, so averages and rankings cover a shorter span. Pick a shorter range or fewer hosts.
        </div>
      )}
      {/* A chart of hosts names each under it, a link to its device page (rule 1); a table links its rows. */}
      {['line', 'bar', 'heatmap'].includes(isLine ? 'line' : panel.chart_type) && items.length > 0 && (
        <div className="panel-hosts" aria-label="Hosts charted">
          {panelHosts(items).map((h) => (
            <DeviceLink key={h.name} hostId={h.hostId} name={h.name} />
          ))}
        </div>
      )}
    </div>
  );
}

interface PanelBodyProps {
  chartType: string;
  metric: string;
  items: MetricSample[];
  isPending: boolean;
  error: unknown;
  annotations?: Annotation[];
  extras?: { metric: string; items: MetricSample[]; isPending?: boolean; error?: unknown }[];
  limit?: unknown;
  order?: string;
  /** Names the saved chart image. */
  title: string;
}

function PanelBody({ chartType, metric, items, isPending, error, annotations, extras = [], limit, order, title }: PanelBodyProps) {
  // With several metrics the panel is empty, loading or failed only when every metric is.
  const all = [{ metric, items, isPending, error }, ...extras];
  const hasData = all.some((m) => m.items.length > 0);
  // One metric: a failed refresh shows the error even over rows already loaded.
  if (!extras.length && error && !isPending) {
    return (
      <div className="panel-state" style={{ color: 'var(--danger)' }}>
        Failed to load: {(error as Error).message}
      </div>
    );
  }
  if (!hasData) {
    if (all.some((m) => m.isPending)) {
      return <div className="skeleton skeleton-card" style={{ height: '100%' }} />;
    }
    const failed = all.find((m) => m.error);
    if (failed) {
      return (
        <div className="panel-state" style={{ color: 'var(--danger)' }}>
          Failed to load: {(failed.error as Error).message}
        </div>
      );
    }
    // One empty state for every chart type, rather than blank axes or a zero gauge.
    return (
      <div className="panel-state">
        <EmptyState compact message="No data" description="No samples for this metric in the selected range." />
      </div>
    );
  }

  if (chartType === 'gauge') {
    const avg = meanSampleValue(items);
    if (avg == null) return <NoValuesState />;
    return <GaugeChart value={avg} title={metric} height="100%" />;
  }

  if (chartType === 'bar') {
    // A host with no valued sample gets no bar rather than a bar at 0.
    const labels: string[] = [];
    const values: number[] = [];
    for (const [h, arr] of Object.entries(groupByHost(items))) {
      const avg = meanSampleValue(arr);
      if (avg == null) continue;
      labels.push(h);
      values.push(Math.round(avg * 10) / 10);
    }
    if (!labels.length) return <NoValuesState />;
    return <BarChart categories={labels} values={values} rotateLabels={labels.length > 6 ? 30 : 0} height="100%" />;
  }

  if (chartType === 'heatmap') {
    return <HeatmapPanelBody items={items} />;
  }

  if (chartType === 'toplist') {
    return <TopListPanelBody items={items} limit={limit} order={order} />;
  }

  if (chartType === 'table') {
    return <TablePanelBody items={items} metric={metric} />;
  }

  // Default: line. With several metrics each series is named host and metric.
  const toSeries = (rows: MetricSample[], suffix: string) =>
    Object.entries(groupByHost(rows)).map(([hostname, pts]) => ({
      name: suffix ? `${hostname} · ${suffix}` : hostname,
      data: pts.flatMap((d) => {
        const value = sampleValue(d);
        return value == null ? [] : [{ time: d.sampled_at ?? d.period_start ?? '', value }];
      }),
    }));
  const series = extras.length
    ? [toSeries(items, metric), ...extras.map((e) => toSeries(e.items, e.metric))].flat()
    : toSeries(items, '');
  const chart = <TimeSeriesChart series={series} downloadName={title} area annotations={annotations} height="100%" />;
  // A metric that failed or is still loading is named rather than silently left out.
  const missing = all.filter((m) => m.error || (m.isPending && !m.items.length));
  if (!missing.length) return chart;
  return (
    <div style={{ display: 'flex', flexDirection: 'column', height: '100%' }}>
      <div style={{ flex: 1, minHeight: 0 }}>{chart}</div>
      <div className="text-muted" role="note" style={{ fontSize: '0.75rem' }}>
        {missing.map((m) => (m.error ? `${m.metric}: failed to load` : `${m.metric}: loading`)).join('; ')}
      </div>
    </div>
  );
}

function AlertListPanelBody({ host, raw }: { host: string; raw: ReturnType<typeof parsePanelQuery> }) {
  const params = alertListQuery(raw, host);
  const query = useMonitoringAlerts({
    host_id: params.host_id,
    severity: params.severity,
    state: params.state,
    limit: params.limit,
  });
  if (query.isPending) return <div className="skeleton skeleton-card" style={{ height: '100%' }} />;
  // A failed refresh keeps the rows already shown; the error is for a first load only.
  if (query.error && !query.data) {
    return (
      <div className="panel-state" style={{ color: 'var(--danger)' }}>
        Failed to load: {(query.error as Error).message}
      </div>
    );
  }
  const alerts = query.data?.alerts ?? [];
  if (!alerts.length) {
    return (
      <div className="panel-state">
        <EmptyState compact message="No alerts" description="No alert matches this panel's severity, state and host." />
      </div>
    );
  }
  return (
    <div style={{ overflow: 'auto', height: '100%' }}>
      <ul className="alertlist" aria-label="Alerts" style={{ listStyle: 'none', margin: 0, padding: 0 }}>
        {alerts.map((a) => {
          const about = a.hostname || a.subject_name || 'alert';
          return (
            <li key={a.id} className="dashboard-alert-item">
              <SeverityBadge severity={(a.severity ?? 'info').toLowerCase()} size="sm" />
              <span className="dashboard-alert-host">
                {a.host_id != null ? <DeviceLink hostId={a.host_id} name={a.hostname} /> : about}
              </span>
              <CountLink to={alertDetailLink(a.id)} label={`Open the alert on ${about}: ${a.message || a.metric}`} className="dashboard-alert-link">
                <span className="dashboard-alert-msg">{a.message || a.metric}</span>
              </CountLink>
              <span className="dashboard-alert-time">{a.created_at ? formatRelativeTime(a.created_at) : ''}</span>
            </li>
          );
        })}
      </ul>
      {query.data && query.data.total > alerts.length && (
        <div className="text-muted" style={{ fontSize: '0.85em', padding: '0.25rem 0' }}>
          Showing {alerts.length} of {query.data.total}
        </div>
      )}
    </div>
  );
}

function StatusPanelBody({ host, group, limit }: { host: string; group: string | null; limit?: unknown }) {
  const query = useDashboard();
  const devices = query.data?.device_health;
  const unpolled = query.data?.unpolled_devices;
  const view = useMemo(
    () => statusPanelDevices([...(devices ?? []), ...(unpolled ?? [])], host, group, limit),
    [devices, unpolled, host, group, limit],
  );
  if (query.isPending) return <div className="skeleton skeleton-card" style={{ height: '100%' }} />;
  // A failed refresh keeps the devices already shown; the error is for a first load only.
  if (query.error && !query.data) {
    return (
      <div className="panel-state" style={{ color: 'var(--danger)' }}>
        Failed to load: {(query.error as Error).message}
      </div>
    );
  }
  // The server leaves device_health out when the account lacks the monitoring feature.
  if (!devices) {
    return (
      <div className="panel-state">
        <EmptyState compact message="No device health" description="Your account may not be allowed to see device health." />
      </div>
    );
  }
  if (!view.total) {
    return (
      <div className="panel-state">
        <EmptyState compact message="No devices" description="No device matches this panel's host and group." />
      </div>
    );
  }
  const order: HealthStatus[] = ['down', 'critical', 'warning', 'unknown', 'reachable', 'healthy'];
  return (
    <div style={{ overflow: 'auto', height: '100%' }}>
      <div aria-label="Devices per status" style={{ display: 'flex', flexWrap: 'wrap', gap: '0.5rem 1rem', paddingBottom: '0.5rem' }}>
        {order.map((s) => (
          <span key={s} style={{ color: view.counts[s] ? HEALTH_COLORS[s] : 'var(--text-muted)' }}>
            {HEALTH_LABELS[s]} <strong>{view.counts[s]}</strong>
          </span>
        ))}
      </div>
      <ul aria-label="Device status" style={{ listStyle: 'none', margin: 0, padding: 0 }}>
        {view.rows.map(({ device, status }) => (
          <li key={device.host_id ?? `${device.hostname}-${device.ip_address}`} style={{ display: 'flex', gap: '0.5rem', alignItems: 'center', padding: '0.25rem 0' }}>
            <Badge tone={status === 'healthy' ? 'success' : status === 'reachable' ? 'info' : status === 'warning' ? 'warning' : status === 'unknown' ? 'neutral' : 'danger'} size="sm">
              {HEALTH_LABELS[status]}
            </Badge>
            <DeviceLink hostId={device.host_id} name={device.hostname ?? device.ip_address ?? 'unknown'} />
          </li>
        ))}
      </ul>
      {view.total > view.rows.length && (
        <div className="text-muted" style={{ fontSize: '0.85em', padding: '0.25rem 0' }}>
          Showing {view.rows.length} of {view.total}
        </div>
      )}
    </div>
  );
}

function NoValuesState() {
  return (
    <div className="panel-state">
      <EmptyState compact message="No data" description="No sample in the selected range carries a value." />
    </div>
  );
}

function HeatmapPanelBody({ items }: { items: MetricSample[] }) {
  const { xLabels, yLabels, data } = useMemo(() => {
    const grouped = groupByHost(items);
    const hostNames = Object.keys(grouped);
    const timeSet = new Set<string>();
    for (const d of items) {
      const t = d.sampled_at ?? d.period_start;
      if (t) timeSet.add(t);
    }
    const times = [...timeSet].sort();
    const cells: [number, number, number][] = [];
    times.forEach((t, ti) => {
      hostNames.forEach((h, hi) => {
        const pt = grouped[h].find((d) => (d.sampled_at ?? d.period_start) === t);
        const v = pt ? sampleValue(pt) : null;
        // No cell where there is no value, so the gap does not read as a measured 0.
        if (v != null) cells.push([ti, hi, Math.round(v * 10) / 10]);
      });
    });
    return {
      xLabels: times.map((t) => formatBackendTime(t)),
      yLabels: hostNames,
      data: cells,
    };
  }, [items]);

  return <HeatmapChart xLabels={xLabels} yLabels={yLabels} data={data} height="100%" />;
}

function TopListPanelBody({ items, limit, order }: { items: MetricSample[]; limit?: unknown; order?: string }) {
  const ranked = useMemo(() => rankHosts(items, limit, order), [items, limit, order]);
  if (!ranked.length) return <NoValuesState />;
  // Bars are scaled to the largest value shown; a negative value gets no bar.
  const max = Math.max(...ranked.map((r) => r.value), 0);
  return (
    <ol className="toplist" aria-label="Ranked hosts" style={{ listStyle: 'none', margin: 0, padding: 0, overflow: 'auto', height: '100%' }}>
      {ranked.map((r, i) => (
        <li
          key={r.name}
          style={{ display: 'grid', gridTemplateColumns: '1.5rem minmax(0, 1fr) auto', gap: '0.5rem', alignItems: 'center', padding: '0.25rem 0' }}
        >
          <span className="text-muted">{i + 1}</span>
          <span style={{ minWidth: 0 }}>
            <DeviceLink hostId={r.hostId} name={r.name} />
            <span
              aria-hidden="true"
              style={{ display: 'block', height: 4, marginTop: 2, borderRadius: 2, background: 'var(--primary)', width: `${max > 0 && r.value > 0 ? Math.round((r.value / max) * 100) : 0}%` }}
            />
          </span>
          <span>{(Math.round(r.value * 100) / 100).toLocaleString()}</span>
        </li>
      ))}
    </ol>
  );
}

function TablePanelBody({ items, metric }: { items: MetricSample[]; metric: string }) {
  return (
    <div style={{ overflow: 'auto', height: '100%' }}>
      <table className="data-table">
        <thead>
          <tr>
            <th>Host</th>
            <th>Time</th>
            <th>{metric}</th>
          </tr>
        </thead>
        <tbody>
          {items.map((d, i) => (
            <tr key={`${d.host_id ?? d.hostname ?? '-'}-${d.sampled_at ?? d.period_start ?? i}`}>
              <td>
                <DeviceLink hostId={d.host_id} name={d.hostname ?? `host-${d.host_id ?? '?'}`} />
              </td>
              <td>
                {formatBackendDateTime(d.sampled_at ?? d.period_start)}
              </td>
              <td>{sampleValue(d)?.toFixed(2) ?? '-'}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function groupByHost(items: MetricSample[]): Record<string, MetricSample[]> {
  const map: Record<string, MetricSample[]> = {};
  for (const d of items) {
    const key = d.hostname ?? `host-${d.host_id ?? '?'}`;
    if (!map[key]) map[key] = [];
    map[key].push(d);
  }
  return map;
}
