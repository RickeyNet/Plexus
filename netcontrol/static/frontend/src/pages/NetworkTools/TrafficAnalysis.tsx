import { useState } from 'react';

import { PageHelp } from '@/components/PageHelp';
import { QueryError } from '@/components/QueryError';
import { TabBar } from '@/components/TabBar';
import { ClampedRangeHint } from '@/components/TimeRangeBar';
import { BarChart, TimeSeriesChart } from '@/lib/echart';
import { useHostOptions } from '@/api/inventory';
import {
  FLOW_RANGES,
  FlowConversation,
  FlowExporter,
  FlowStatus,
  FlowTalker,
  FlowTimelinePoint,
  flowBucketMinutes,
  useFlowExporters,
  useFlowStatus,
  useFlowTopApplications,
  useFlowTopConversations,
  useFlowTimeline,
  useFlowViewTalkers,
} from '@/api/networkTools';
import { formatBackendDateTime } from '@/lib/datetime';
import { useTimeRange } from '@/lib/timeRange-context';
import { clampPreset, toHours } from '@/lib/timeRangeMap';
import { usePathTab } from '@/lib/usePathTab';

import { FlowApplicationsTable } from './FlowApplicationsTable';
import { FlowAsnAttribution, FlowTalkerAddress } from './FlowAsnDetails';
import { AsView, CustomApplicationsCard, DscpView, FlowAlertRulesView } from './FlowDepthViews';
import { formatBytes } from './formatting';
import { DeviceLink } from '@/components/DeviceLink';
import { useDeviceName } from '@/pages/DeviceDetail/useDeviceName';

type Tab = 'talkers' | 'applications' | 'conversations' | 'qos' | 'as' | 'timeline' | 'exporters' | 'alerts';

const TABS: { key: Tab; label: string }[] = [
  { key: 'talkers', label: 'Top Talkers' },
  { key: 'applications', label: 'Top Applications' },
  { key: 'conversations', label: 'Conversations' },
  { key: 'qos', label: 'DSCP' },
  { key: 'as', label: 'AS' },
  { key: 'timeline', label: 'Timeline' },
  { key: 'exporters', label: 'Exporters' },
  { key: 'alerts', label: 'Alerts' },
];
const TAB_KEYS = TABS.map((t) => t.key);

const TAB_HELP: Record<Tab, { title: string; text: string }> = {
  talkers: {
    title: 'Top Talkers',
    text: 'IP addresses generating or receiving the most traffic. When GeoLite2 ASN data is configured, public IPs can show their network operator, not the website or app.',
  },
  applications: {
    title: 'Top Applications',
    text: 'Traffic by application: the name the exporter sends in its options data (NBAR and similar), else a custom application you define for a port range, else the destination port and protocol (well-known ports by service name).',
  },
  qos: {
    title: 'Traffic by DSCP',
    text: 'Traffic by the DSCP class marked on the packets (EF, AF41, CS0 and so on), to check that voice and video are marked as the QoS policy expects.',
  },
  as: {
    title: 'Traffic by AS',
    text: 'Traffic by the source and destination autonomous system numbers the exporter recorded (from its BGP table). 0 means none: local traffic, or an exporter that does not record AS numbers.',
  },
  conversations: {
    title: 'Top Conversations',
    text: 'IP-to-IP flow pairs with the highest byte counts. Useful for spotting heavy backups, replication, or unexpected east-west traffic.',
  },
  timeline: {
    title: 'Traffic Timeline',
    text: 'Total bytes per time bucket across the window chosen in the time bar. Bucket size auto-scales: 1m for 1h, 5m for 6h, 15m for 24h+.',
  },
  exporters: {
    title: 'Flow Exporters',
    text: 'Devices that have sent flow records to the collector. Shows protocol (NetFlow / sFlow), packet count, sampling rate (from sFlow samples, NetFlow v9 / IPFIX sampler options or the v5 header; sampled traffic is scaled up by it), and last-seen time.',
  },
  alerts: {
    title: 'Flow alerts',
    text: 'Threshold alerts on a talker, an application or an exporter interface: the rate of their flow records over a window, checked every minute. Admins add and remove rules.',
  },
};

export function TrafficAnalysis() {
  // The window comes from the shell's shared time bar (App.tsx shows it on
  // this tab); past the raw records the views read the hourly summaries.
  const { range } = useTimeRange();
  const flowRange = clampPreset(range, FLOW_RANGES);
  const hours = toHours(flowRange);
  const [hostId, setHostId] = useState<number | null>(null);
  // Sub-tab lives in the path (/network-tools/traffic/<view>); Network Tools
  // names `traffic` as nested so the segment survives its own resolver.
  const [tab, setTab] = usePathTab('/network-tools/traffic', TAB_KEYS, 'talkers');

  const status = useFlowStatus();

  // Single host list for the filter dropdown.
  const hostOptions = useHostOptions().data ?? [];

  return (
    <>
      {/* Rendered inside Network Tools, which owns the page header. */}
      <div className="toolbar" style={{ justifyContent: 'flex-end' }}>
        <select
          className="form-select list-control-select"
          value={hostId ?? ''}
          onChange={(e) => setHostId(e.target.value ? Number(e.target.value) : null)}
          aria-label="Filter by host"
        >
          <option value="">All hosts</option>
          {hostOptions.map((h) => (
            <option key={h.id} value={h.id}>
              {h.label}
            </option>
          ))}
        </select>
        <ClampedRangeHint requested={range} shown={flowRange} />
        <CollectorBadges status={status.data} />
      </div>

      <PageHelp
        guide="Network-Tools"
        pageKey="traffic-analysis"
        title="Traffic Analysis"
        text="Analyze NetFlow/sFlow/IPFIX traffic patterns by talker, application, conversation, or over time. Filter by host to scope to a single exporter, or view all collected flows."
      />

      <TabBar tabs={TABS} active={tab} onChange={setTab} size="sm" aria-label="Traffic views" />

      {/* Each view renders its own card, so the tab body is a plain stack. */}
      <div className="stack">
        <div>
          <PageHelp
            pageKey={`traffic-analysis.${tab}`}
            title={TAB_HELP[tab].title}
            text={TAB_HELP[tab].text}
          />
          {tab === 'talkers' && <TopTalkersView hours={hours} hostId={hostId} />}
          {tab === 'applications' && <ApplicationsView hours={hours} hostId={hostId} />}
          {tab === 'conversations' && <ConversationsView hours={hours} hostId={hostId} />}
          {tab === 'qos' && <DscpView hours={hours} hostId={hostId} />}
          {tab === 'as' && <AsView hours={hours} hostId={hostId} />}
          {tab === 'timeline' && <TimelineView hours={hours} hostId={hostId} />}
          {tab === 'exporters' && <ExportersView />}
          {tab === 'alerts' && <FlowAlertRulesView hours={hours} />}
        </div>

        {status.error && !status.data && (
          <QueryError what="collector status" query={status} />
        )}
      </div>
    </>
  );
}

function CollectorBadges({ status }: { status: FlowStatus | undefined }) {
  if (!status) return null;
  return (
    <div style={{ display: 'flex', gap: '0.35rem', flexWrap: 'wrap' }}>
      <span className={`badge ${status.running ? 'badge-success' : 'badge-warning'}`}>
        NetFlow {status.running ? 'running' : 'stopped'}
      </span>
      <span className={`badge ${status.sflow_running ? 'badge-success' : 'badge-warning'}`}>
        sFlow {status.sflow_running ? 'running' : 'stopped'}
      </span>
    </div>
  );
}

// ── Top Talkers tab ─────────────────────────────────────────────────────────

function TopTalkersView({ hours, hostId }: { hours: number; hostId: number | null }) {
  const src = useFlowViewTalkers({ hours, direction: 'src', hostId });
  const dst = useFlowViewTalkers({ hours, direction: 'dst', hostId });

  return (
    <div className="chart-grid-2col">
      <div className="glass-card card">
        <h4 style={{ margin: '0 0 0.5rem' }}>Top Sources</h4>
        <TalkerSection query={src} what="top sources" />
      </div>
      <div className="glass-card card">
        <h4 style={{ margin: '0 0 0.5rem' }}>Top Destinations</h4>
        <TalkerSection query={dst} what="top destinations" />
      </div>
    </div>
  );
}

interface QueryShape<T> {
  data?: T[];
  error: Error | null;
  isPending: boolean;
  isFetching: boolean;
  refetch: () => Promise<unknown>;
}

function TalkerSection({ query, what }: { query: QueryShape<FlowTalker>; what: string }) {
  if (query.error && !query.data) {
    return <QueryError what={what} query={query} />;
  }
  if (query.isPending) return <Skeleton />;
  const rows = (query.data ?? []).slice(0, 10);
  if (rows.length === 0) return <NoData />;

  const categories = rows.map((r) => r.ip);
  const values = rows.map((r) => r.total_bytes);

  return (
    <>
      <BarChart categories={categories} values={values} valueFormatter={formatBytes} rotateLabels={45} height={220} />
      <table className="data-table table-sm" style={{ marginTop: '0.5rem' }}>
        <thead>
          <tr>
            <th>IP</th>
            <th style={{ textAlign: 'right' }}>Traffic</th>
            <th style={{ textAlign: 'right' }}>Flows</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.ip}>
              <td>
                <FlowTalkerAddress row={r} />
              </td>
              <td style={{ textAlign: 'right' }}>{formatBytes(r.total_bytes)}</td>
              <td style={{ textAlign: 'right' }}>{r.flow_count}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {rows.some((r) => r.asn != null) && <FlowAsnAttribution />}
    </>
  );
}

// ── Top Applications tab ────────────────────────────────────────────────────

function ApplicationsView({ hours, hostId }: { hours: number; hostId: number | null }) {
  const apps = useFlowTopApplications({ hours, hostId });

  let body;
  if (apps.error && !apps.data) {
    body = <QueryError what="top applications" query={apps} />;
  } else if (apps.isPending) {
    body = <Skeleton />;
  } else if ((apps.data ?? []).length === 0) {
    body = <NoData />;
  } else {
    body = (
      <div className="glass-card card">
        <h4 style={{ margin: '0 0 0.5rem' }}>Top Applications by Traffic</h4>
        <FlowApplicationsTable rows={(apps.data ?? []).slice(0, 15)} />
      </div>
    );
  }
  return (
    <div className="stack">
      {body}
      <CustomApplicationsCard />
    </div>
  );
}

// ── Conversations tab ───────────────────────────────────────────────────────

function ConversationsView({ hours, hostId }: { hours: number; hostId: number | null }) {
  const convos = useFlowTopConversations({ hours, hostId });

  if (convos.error && !convos.data) {
    return <QueryError what="top conversations" query={convos} />;
  }
  if (convos.isPending) return <Skeleton />;
  const rows = (convos.data ?? []).slice(0, 20);
  if (rows.length === 0) return <NoData />;

  return (
    <div className="glass-card card">
      <h4 style={{ margin: '0 0 0.5rem' }}>Top Conversations</h4>
      <table className="data-table table-sm">
        <thead>
          <tr>
            <th>Source</th>
            <th>Destination</th>
            <th style={{ textAlign: 'right' }}>Traffic</th>
            <th style={{ textAlign: 'right' }}>Flows</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r: FlowConversation, i: number) => (
            <tr key={`${r.src_ip}-${r.dst_ip}-${i}`}>
              <td>
                <code>{r.src_ip}</code>
              </td>
              <td>
                <code>{r.dst_ip}</code>
              </td>
              <td style={{ textAlign: 'right' }}>{formatBytes(r.total_bytes)}</td>
              <td style={{ textAlign: 'right' }}>{r.flow_count}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

// ── Timeline tab ────────────────────────────────────────────────────────────

function TimelineView({ hours, hostId }: { hours: number; hostId: number | null }) {
  const deviceName = useDeviceName(hostId);
  const timeline = useFlowTimeline({ hours, hostId });

  if (timeline.error && !timeline.data) {
    return <QueryError what="traffic timeline" query={timeline} />;
  }
  if (timeline.isPending) return <Skeleton />;
  const points = timeline.data ?? [];
  if (points.length === 0) return <NoData />;

  // The chart wants bytes-per-second so the y-axis bps formatter renders right.
  const bucketMinutes = flowBucketMinutes(hours);
  const bucketSeconds = bucketMinutes * 60;

  const series = [
    {
      name: 'Traffic',
      color: 'var(--info)',
      data: points
        .filter((p: FlowTimelinePoint) => p.bucket)
        .map((p: FlowTimelinePoint) => ({
          time: p.bucket as string,
          value: (p.total_bytes * 8) / bucketSeconds,
        })),
    },
  ];

  return (
    <div className="glass-card card">
      <h4 style={{ margin: '0 0 0.5rem' }}>Traffic over time</h4>
      <TimeSeriesChart series={series} downloadName={`Flow traffic ${deviceName}`} area yAxisName="bps" height={320} />
      <div className="text-muted" style={{ fontSize: '0.78rem', marginTop: '0.25rem' }}>
        Bucket size: {bucketMinutes} min. Bytes are normalised to bps assuming a full bucket
        - the last bucket may underestimate if it hasn't closed yet. Windows past the raw records
        (48 hours by default) come from the hourly summaries, which keep each hour&apos;s busiest
        groups per exporter.
      </div>
    </div>
  );
}

// ── Exporters tab ───────────────────────────────────────────────────────────

function ExportersView() {
  const exporters = useFlowExporters();

  if (exporters.error && !exporters.data) {
    return <QueryError what="flow exporters" query={exporters} />;
  }
  if (exporters.isPending) return <Skeleton />;
  const rows = exporters.data?.exporters ?? [];
  const cacheSize = exporters.data?.cache_size ?? 0;

  if (rows.length === 0) {
    return (
      <div className="empty-state">
        <p>No flow exporters seen yet.</p>
        <p style={{ fontSize: '0.85em', opacity: 0.7 }}>
          Configure devices to export NetFlow v5/v9/IPFIX to UDP/2055 or sFlow v5 to UDP/6343.
        </p>
      </div>
    );
  }

  return (
    <div className="glass-card card">
      <div
        style={{
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center',
          flexWrap: 'wrap',
          gap: '0.5rem',
          marginBottom: '0.5rem',
        }}
      >
        <h4 style={{ margin: 0 }}>Flow Exporters</h4>
        <span className="badge">Resolution cache: {cacheSize}</span>
      </div>
      <table className="data-table table-sm">
        <thead>
          <tr>
            <th>Exporter IP</th>
            <th>Host</th>
            <th>Type</th>
            <th style={{ textAlign: 'right' }}>Packets</th>
            <th style={{ textAlign: 'right' }}>Sampling</th>
            <th>First Seen</th>
            <th>Last Seen</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r: FlowExporter) => (
            <tr key={r.id}>
              <td>
                <code>{r.exporter_ip}</code>
              </td>
              <td>
                {r.hostname ? (
                  r.host_id ? (
                    <DeviceLink hostId={r.host_id} name={r.hostname} />
                  ) : (
                    r.hostname
                  )
                ) : (
                  <span className="text-muted">(unresolved)</span>
                )}
              </td>
              <td>{r.flow_type}</td>
              <td style={{ textAlign: 'right' }}>{r.packets_received.toLocaleString()}</td>
              <td style={{ textAlign: 'right' }}>
                {r.sampling_rate ? `1:${r.sampling_rate}` : '-'}
              </td>
              <td>{formatBackendDateTime(r.first_seen)}</td>
              <td>{formatBackendDateTime(r.last_seen)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

// ── Shared helpers ──────────────────────────────────────────────────────────

function NoData() {
  return (
    <div className="empty-state">
      <p>No flow data in this window.</p>
      <p style={{ fontSize: '0.85em', opacity: 0.7 }}>
        Configure devices to export NetFlow/sFlow/IPFIX to the collector, or widen the time range.
      </p>
    </div>
  );
}

function Skeleton() {
  return <div className="skeleton" style={{ height: '260px' }} />;
}
