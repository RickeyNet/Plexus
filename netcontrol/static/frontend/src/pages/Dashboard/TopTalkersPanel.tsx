import { useEffect, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router';
import { useEChart } from '@/lib/useEChart';
import { resolveThemeVars, useThemeName } from '@/lib/themeColors';

import { DASHBOARD_REFRESH_MS } from '@/api/dashboard';
import { FLOW_RANGES, type FlowTalker, useFlowStatus, useFlowTopTalkers } from '@/api/networkTools';
import { SegmentedControl } from '@/components/SegmentedControl';
import { ClampedRangeHint } from '@/components/TimeRangeBar';
import { useTimeRange } from '@/lib/timeRange-context';
import { clampPreset, toHours } from '@/lib/timeRangeMap';
import { FlowAsnAttribution } from '@/pages/NetworkTools/FlowAsnDetails';
import { flowAsnLabel, formatBytes } from '@/pages/NetworkTools/formatting';

import { PANEL_BODY_HEIGHT, PANEL_BODY_STYLE } from './helpers';
import { PanelEmpty, PanelError, PanelRangeEmpty } from './PanelStates';
import { SETUP_LINKS } from './setupGuide';

type Direction = 'src' | 'dst';

const DIRECTIONS: { key: Direction; label: string }[] = [
  { key: 'src', label: 'Source' },
  { key: 'dst', label: 'Destination' },
];

export function TopTalkersPanel() {
  const status = useFlowStatus(true, DASHBOARD_REFRESH_MS);
  const { range } = useTimeRange();
  const flowRange = clampPreset(range, FLOW_RANGES);
  const hours = toHours(flowRange);
  const [direction, setDirection] = useState<Direction>('src');
  const talkers = useFlowTopTalkers({ hours, direction, hostId: null, limit: 10, refetchInterval: DASHBOARD_REFRESH_MS });

  const collectorOff = status.data && !status.data.enabled;

  return (
    <div className="glass-card card dashboard-overview-card">
      <div className="dashboard-overview-header">
        <h3 className="dashboard-overview-title">Top Talkers</h3>
        <div style={{ display: 'flex', gap: '0.5rem', alignItems: 'center' }}>
          <ClampedRangeHint requested={range} shown={flowRange} />
          <SegmentedControl
            options={DIRECTIONS}
            value={direction}
            onChange={setDirection}
            size="xs"
            aria-label="Direction"
          />
        </div>
      </div>

      {status.isPending ? (
        <div className="skeleton skeleton-card" style={PANEL_BODY_STYLE} />
      ) : collectorOff ? (
        <PanelEmpty
          message="The NetFlow / sFlow collector is off"
          description="Top talkers are read from the flow records it receives."
          action={
            <Link to={SETUP_LINKS.netflow} className="btn btn-sm btn-secondary">
              Turn it on in Settings
            </Link>
          }
        />
      ) : talkers.isPending ? (
        <div className="skeleton skeleton-card" style={PANEL_BODY_STYLE} />
      ) : talkers.error && !talkers.data ? (
        <PanelError what="top talkers" query={talkers} />
      ) : !talkers.data || talkers.data.length === 0 ? (
        <PanelRangeEmpty
          what="traffic recorded"
          shown={flowRange}
          allowed={FLOW_RANGES}
          hint="The collector is on but has received no flow records. Check that devices export NetFlow or sFlow to this server."
        />
      ) : (
        <TalkersBars rows={talkers.data} />
      )}
    </div>
  );
}

// ECharts uses innerHTML for its HTML tooltip. IPs and organization names
// come from external data and must not become markup.
function escapeTooltip(text: string): string {
  const entities: Record<string, string> = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
  return text.replace(/[&<>"']/g, (c) => entities[c]);
}

function TalkersBars({ rows }: { rows: FlowTalker[] }) {
  const ref = useRef<HTMLDivElement>(null);
  const theme = useThemeName();

  // Sort ascending so the largest talker renders at the top of a horizontal
  // bar chart (echarts draws the first category at the bottom).
  const sorted = useMemo(
    () => [...rows].sort((a, b) => a.total_bytes - b.total_bytes),
    [rows],
  );
  const hasAsns = sorted.some((r) => r.asn != null);

  // One instance for the life of the panel; data and theme changes reuse it.
  const chartRef = useEChart(ref);

  useEffect(() => {
    const chart = chartRef.current;
    if (!chart) return;
    const shortLabels = new Map(sorted.map((r) => [r.ip, r.asn_organization || (r.asn != null ? `AS${r.asn}` : '')]));

    chart.setOption(resolveThemeVars({
      animation: false,
      tooltip: {
        trigger: 'axis',
        axisPointer: { type: 'shadow' },
        formatter: (params: { name: string; value: number; data: { flows: number; network?: string } }[]) => {
          const p = params[0];
          const network = p.data.network ? `<br/>${escapeTooltip(p.data.network)}` : '';
          return `<strong>${escapeTooltip(p.name)}</strong>${network}<br/>${formatBytes(p.value)}<br/>${p.data.flows} flows`;
        },
      },
      grid: { left: 8, right: 60, top: 8, bottom: 24, containLabel: true },
      xAxis: {
        type: 'value',
        axisLabel: {
          color: 'var(--text-muted)',
          formatter: (v: number) => formatBytes(v),
        },
        splitLine: { lineStyle: { color: 'var(--border)' } },
      },
      yAxis: {
        type: 'category',
        data: sorted.map((r) => r.ip),
        axisLabel: {
          color: 'var(--text-muted)',
          fontSize: 11,
          width: 190,
          overflow: 'truncate',
          formatter: (ip: string) => {
            const label = shortLabels.get(ip);
            return label ? `${ip} · ${label}` : ip;
          },
        },
        axisLine: { lineStyle: { color: 'var(--border)' } },
      },
      series: [
        {
          type: 'bar',
          data: sorted.map((r) => ({
            value: r.total_bytes,
            flows: r.flow_count,
            network: flowAsnLabel(r),
          })),
          itemStyle: { color: 'var(--info)', borderRadius: [0, 3, 3, 0] },
          label: {
            show: true,
            position: 'right',
            color: 'var(--text)',
            fontSize: 11,
            formatter: (p: { value: number }) => formatBytes(p.value),
          },
          barMaxWidth: 18,
        },
      ],
    }), { notMerge: true });
  }, [chartRef, sorted, theme]);

  return (
    <>
      <div ref={ref} style={{ width: '100%', height: hasAsns ? PANEL_BODY_HEIGHT - 20 : PANEL_BODY_HEIGHT }} />
      {hasAsns && <FlowAsnAttribution />}
    </>
  );
}
