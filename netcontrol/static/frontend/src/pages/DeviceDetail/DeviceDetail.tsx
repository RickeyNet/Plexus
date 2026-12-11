import { Suspense, useMemo, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router';

import { useAuthStatus } from '@/api/auth';
import { SeverityBadge } from '@/components/Badge';
import { Callout } from '@/components/Callout';
import { ChangelogPanel } from '@/components/ChangelogPanel';
import { EmptyState } from '@/components/EmptyState';
import { InterfaceAddressesTable } from '@/components/InterfaceAddressesTable';
import { DeviceCircuits } from '@/pages/Circuits/DeviceCircuits';
import { DeviceDcim } from '@/pages/Dcim/DeviceDcim';
import { useCanReadRouting } from '@/pages/Routing/routingHooks';
import { DhcpPoolsPanel } from '@/pages/Monitoring/DhcpPoolsPanel';
import { WirelessApsPanel } from '@/pages/Monitoring/WirelessApsPanel';
import { DeviceLifecycle } from '@/pages/Software/DeviceLifecycle';
import { HostClusters } from '@/pages/Virtualization/HostClusters';
import { LoadingState } from '@/components/LoadingState';
import { PageHelp } from '@/components/PageHelp';
import { PageLoader } from '@/components/PageLoader';
import { ProgressBar } from '@/components/ProgressBar';
import { TabBar } from '@/components/TabBar';
import { formatBackendDateTime } from '@/lib/datetime';
import { lazyNamed } from '@/lib/lazyNamed';
import { utilizationTone } from '@/lib/severity';
import { TimeSeriesChart, TimeSeries } from '@/lib/echart';
import { useTimeRange } from '@/lib/timeRange-context';
import {
  MetricQueryResult,
  MonitoringPoll,
  useComplianceResults,
  useInterfaceTimeSeries,
  useIpamAddressContext,
  useMetricQuery,
  useMonitoringAlerts,
  useMonitoringPollHistory,
  useSyslogEvents,
  useVendorStatus,
} from '@/api/deviceDetail';

import { AlertCorrelationModal } from './AlertCorrelationModal';
import { DeviceInfoBar } from './DeviceInfoBar';
import { HostDependencies } from './HostDependencies';
import { SynologyStatusCard } from './SynologyStatusCard';
import { UpsStatusCard } from './UpsStatusCard';
import { IpsecPeersSection } from './IpsecPeersSection';

// Overview, the tab a device opens on, ships with the page; the larger tabs
// are their own chunks, fetched when first opened.
const InterfaceTab = lazyNamed(() => import('./InterfaceTab'), 'InterfaceTab');
const BgpIntentSection = lazyNamed(() => import('./BgpIntentSection'), 'BgpIntentSection');
const ErrorTrendingTab = lazyNamed(() => import('./ErrorTrendingTab'), 'ErrorTrendingTab');
const FlowTab = lazyNamed(() => import('./FlowTab'), 'FlowTab');
const HardwareTab = lazyNamed(() => import('./HardwareTab'), 'HardwareTab');
const QosTab = lazyNamed(() => import('./QosTab'), 'QosTab');
const RoutesTab = lazyNamed(() => import('./RoutesTab'), 'RoutesTab');
const DeviceCertificates = lazyNamed(() => import('@/pages/Monitoring/DeviceCertificates'), 'DeviceCertificates');

const ALL_TABS = [
  { id: 'overview', label: 'Overview' },
  { id: 'interfaces', label: 'Interfaces' },
  { id: 'errors', label: 'Interface Errors' },
  { id: 'flow', label: 'Flow' },
  { id: 'routes', label: 'Routes' },
  { id: 'alerts', label: 'Alerts' },
  { id: 'compliance', label: 'Compliance' },
  { id: 'syslog', label: 'Syslog' },
  { id: 'qos', label: 'QoS' },
  { id: 'hardware', label: 'Hardware' },
  { id: 'certificates', label: 'Certificates' },
  { id: 'changelog', label: 'Changelog' },
] as const;
type TabId = (typeof ALL_TABS)[number]['id'];

const TAB_HELP: Record<TabId, { title: string; text: string }> = {
  overview: {
    title: 'Device Health at a Glance',
    text: 'CPU, memory, response time, and packet loss for this device over the selected range. The first place to look when triaging an alert.',
  },
  interfaces: {
    title: 'Per-Interface Metrics',
    text: 'Bandwidth in/out, utilization, and operational status for each interface, with traffic charts for the busiest ones over the selected range.',
  },
  errors: {
    title: 'Interface Error Trending',
    text: 'CRC, input/output errors, and discards per interface - the metrics that catch bad cables and flapping links before they cause an outage.',
  },
  flow: {
    title: 'Flow Traffic for This Device',
    text: 'NetFlow/sFlow/IPFIX records this device has exported. Top talkers, applications, conversations, and a bps timeline - scoped to this host and the selected time range.',
  },
  routes: {
    title: 'Route Table and Its Changes',
    text: 'The route table at the last full read, every prefix added, withdrawn or changed (next hop, protocol, distance or metric) between two reads, and the net diff over a window. Watched prefixes alert when they go missing or move to another next hop, so a silent withdrawal shows before the traffic counters do.',
  },
  alerts: {
    title: 'Open Alerts on This Device',
    text: 'Recent alerts raised against this host. Use to correlate the timing of alarms with config changes or interface events.',
  },
  compliance: {
    title: 'Compliance Status for This Host',
    text: 'Most recent scan results across every profile assigned to this device, with the status and score of each scan.',
  },
  syslog: {
    title: 'Syslog from This Device',
    text: 'Recent syslog entries received from this device, in chronological order. Useful when an alert points here and you want to see what the device itself logged.',
  },
  qos: {
    title: 'QoS Policy Statistics',
    text: 'The classes of every service policy on this device per interface and direction, nested policies under their parent class, with the offered, transmitted and dropped rates, the drop % and the queue depth at the last read. A priority class that keeps dropping, or another class past its drop threshold, raises an alert. Select a class for its history.',
  },
  hardware: {
    title: 'Hardware Components',
    text: 'The chassis, modules, power supplies, fans and transceivers read from this device, each with its serial, and every change to them: a module installed, removed, moved or replaced, or a new firmware revision. Newest change first.',
  },
  certificates: {
    title: 'TLS Certificates of This Device',
    text: 'The certificate the device presents on each checked management port (443 by default), with its expiry, issuer, key and whether it is trusted, plus manual entries and OPNsense certificates of this host. Check now reads them at once.',
  },
  changelog: {
    title: 'Changes to This Host',
    text: 'Every edit of this host record in Plexus - who changed which field, from what to what, and when. Newest first.',
  },
};

// A UPS has its own Overview charts (UpsOverviewTab).
const UPS_OVERVIEW_HELP: (typeof TAB_HELP)[TabId] = {
  title: 'UPS Health at a Glance',
  text: 'Battery capacity, output load, runtime left, voltage, input frequency, temperature, response time, and packet loss for this UPS over the selected range. The first place to look when triaging an alert.',
};

export function DeviceDetail() {
  const { hostId: hostIdParam } = useParams<{ hostId: string }>();
  const navigate = useNavigate();
  const parsedHostId = hostIdParam ? parseInt(hostIdParam, 10) : NaN;
  const hostId = Number.isFinite(parsedHostId) ? parsedHostId : null;
  const [tab, setTab] = useState<TabId>('overview');
  const { range } = useTimeRange();

  const auth = useAuthStatus();
  const canReadRouting = useCanReadRouting();
  const flowHidden = useMemo(
    () => new Set(auth.data?.feature_visibility_hidden ?? []).has('traffic-analysis'),
    [auth.data?.feature_visibility_hidden],
  );
  const TABS = useMemo(
    () => ALL_TABS.filter((t) => t.id !== 'flow' || !flowHidden),
    [flowHidden],
  );
  // If the Flow feature gets hidden while its tab is active, fall back to
  // Overview. Done during render (prev-value guard) instead of in an effect.
  if (flowHidden && tab === 'flow') {
    setTab('overview');
  }

  const loadOverview = tab === 'overview';
  const loadInterfaces = tab === 'interfaces';
  const loadAlerts = tab === 'alerts';
  const loadCompliance = tab === 'compliance';
  const loadSyslog = tab === 'syslog';

  const polls = useMonitoringPollHistory(hostId, 1);
  // An APC UPS has no CPU or memory: its Overview charts battery, load,
  // runtime, voltage, frequency and temperature.
  const isUps = polls.data?.polls?.[0]?.device_type === 'apc_ups';
  // A Synology NAS keeps the CPU and memory charts and adds its state card.
  const isNas = polls.data?.polls?.[0]?.device_type === 'synology_dsm';
  const vendor = useVendorStatus(hostId, isUps || isNas);
  const cpu = useMetricQuery('cpu_percent', hostId, range, loadOverview && !isUps);
  const mem = useMetricQuery('memory_percent', hostId, range, loadOverview && !isUps);
  const battery = useMetricQuery('ups_battery_capacity_pct', hostId, range, loadOverview && isUps);
  const load = useMetricQuery('ups_output_load_pct', hostId, range, loadOverview && isUps);
  const runtime = useMetricQuery('ups_runtime_minutes', hostId, range, loadOverview && isUps);
  const inVolts = useMetricQuery('ups_input_voltage_v', hostId, range, loadOverview && isUps);
  const outVolts = useMetricQuery('ups_output_voltage_v', hostId, range, loadOverview && isUps);
  const inHertz = useMetricQuery('ups_input_frequency_hz', hostId, range, loadOverview && isUps);
  const batteryTemp = useMetricQuery('ups_battery_temperature_c', hostId, range, loadOverview && isUps);
  const probeTemp = useMetricQuery('ups_probe_temperature_c', hostId, range, loadOverview && isUps);
  const rt = useMetricQuery('response_time_ms', hostId, range, loadOverview);
  const pl = useMetricQuery('packet_loss_pct', hostId, range, loadOverview);
  const ifData = useInterfaceTimeSeries(hostId, range, loadInterfaces);
  const alerts = useMonitoringAlerts(hostId, 50, loadAlerts);
  const compliance = useComplianceResults(hostId, 20, loadCompliance);
  const syslog = useSyslogEvents(hostId, 100, loadSyslog);

  const latestPoll: MonitoringPoll | null =
    (polls.data?.polls && polls.data.polls[0]) || null;
  const ip = latestPoll?.ip_address || null;
  const vrf = latestPoll?.vrf_name || null;
  const ipamCtx = useIpamAddressContext(ip, vrf);

  if (hostId == null || Number.isNaN(hostId)) {
    return (
      <div>
        <Callout tone="danger">Invalid host id.</Callout>
        <button className="btn btn-secondary" onClick={() => navigate('/monitoring')}>
          Back to device list
        </button>
      </div>
    );
  }

  const title = latestPoll?.hostname || `Device #${hostId}`;
  const help = isUps && tab === 'overview' ? UPS_OVERVIEW_HELP : TAB_HELP[tab];

  return (
    <div>
      {/* The back button sits beside the title, not inside it: .page-title
          clips its text to a gradient, which would blank the button label. */}
      <div className="page-header">
        <div style={{ display: 'flex', alignItems: 'center', gap: 'var(--space-2)' }}>
          <button className="btn btn-sm btn-ghost" onClick={() => navigate('/monitoring')} aria-label="Back to devices">
            ← Devices
          </button>
          <h2 className="page-title">{title}</h2>
        </div>
      </div>

      <div className="stack stack-sm" style={{ marginBottom: 'var(--space-4)' }}>
        <DeviceInfoBar poll={latestPoll} hostId={hostId} />
        {isUps && <UpsStatusCard vendor={vendor.data} />}
        {isNas && <SynologyStatusCard vendor={vendor.data} />}
        {ipamCtx.data && <IpamContext ctx={ipamCtx.data} vrf={vrf} />}
        <HostClusters hostId={hostId} />
        <HostDependencies hostId={hostId} />
        <DeviceDcim hostId={hostId} />
        <DeviceLifecycle hostId={hostId} />
        <DhcpPoolsPanel hostId={hostId} />
        <WirelessApsPanel hostId={hostId} />
      </div>

      {/* One help banner only: the per-tab one inside the card below. */}
      <TabBar
        tabs={TABS.map((t) => ({ key: t.id, label: t.label }))}
        active={tab}
        onChange={setTab}
        aria-label="Device sections"
      />

      <div className="card card-sm" style={{ overflow: 'hidden' }}>
        <PageHelp pageKey={`device-detail.${tab}`} title={help.title} text={help.text} />
        <Suspense fallback={<PageLoader />}>
          {tab === 'overview' &&
            (isUps ? (
              <UpsOverviewTab
                battery={battery}
                load={load}
                runtime={runtime}
                inVolts={inVolts}
                outVolts={outVolts}
                inHertz={inHertz}
                batteryTemp={batteryTemp}
                probeTemp={probeTemp}
                rt={rt}
                pl={pl}
              />
            ) : (
              <OverviewTab cpu={cpu} mem={mem} rt={rt} pl={pl} />
            ))}
          {tab === 'interfaces' && (
            <div className="stack">
              <InterfaceTab ifData={ifData.data} latestPoll={latestPoll} loading={ifData.isLoading} hostId={hostId} />
              <div className="card-inset" style={{ minWidth: 0 }}>
                <InterfaceAddressesTable hostId={hostId} />
              </div>
              {canReadRouting && (
                <div className="card-inset" style={{ minWidth: 0 }}>
                  <BgpIntentSection hostId={hostId} />
                </div>
              )}
              <IpsecPeersSection hostId={hostId} />
              <div className="card-inset" style={{ minWidth: 0 }}>
                <DeviceCircuits hostId={hostId} />
              </div>
            </div>
          )}
          {tab === 'errors' && <ErrorTrendingTab hostId={hostId} range={range} />}
          {tab === 'flow' && !flowHidden && <FlowTab hostId={hostId} range={range} />}
          {tab === 'routes' && <RoutesTab hostId={hostId} />}
          {tab === 'alerts' && (
            <AlertsTab alerts={alerts.data?.alerts || []} loading={alerts.isLoading} />
          )}
          {tab === 'compliance' && (
            <ComplianceTab
              results={compliance.data?.results || []}
              loading={compliance.isLoading}
            />
          )}
          {tab === 'syslog' && (
            <SyslogTab events={syslog.data?.events || []} loading={syslog.isLoading} />
          )}
          {tab === 'qos' && <QosTab hostId={hostId} range={range} />}
          {tab === 'hardware' && <HardwareTab hostId={hostId} />}
          {tab === 'certificates' && <DeviceCertificates hostId={hostId} />}
          {tab === 'changelog' && <ChangelogPanel objectType="host" objectId={hostId} title={null} />}
        </Suspense>
      </div>
    </div>
  );
}

function IpamContext({
  ctx,
  vrf,
}: {
  ctx: NonNullable<ReturnType<typeof useIpamAddressContext>['data']>;
  vrf: string | null;
}) {
  const s = ctx.matched_subnet;
  if (!s) {
    return (
      <div className="card card-sm">
        <div className="card-body">
          <span className="text-muted" style={{ fontSize: '0.82rem' }}>
            No IPAM subnet match
          </span>
        </div>
      </div>
    );
  }
  const pct = s.utilization_pct != null ? Math.round(s.utilization_pct) : null;
  return (
    <div className="card card-sm">
      <div
        className="card-body"
        style={{
          display: 'flex',
          alignItems: 'center',
          gap: 'var(--space-3)',
          flexWrap: 'wrap',
        }}
      >
        <span style={{ fontSize: '0.82rem' }}>
          <strong>Subnet:</strong>{' '}
          <Link to={`/ipam?q=${encodeURIComponent(s.subnet)}`} title="Open this subnet in IPAM">
            <code style={{ fontFamily: 'monospace' }}>{s.subnet}</code>
          </Link>
        </span>
        {(s.vrf_name || vrf) && (
          <span
            className="badge"
            style={{ background: 'rgba(from var(--violet) r g b / 0.15)', color: 'var(--violet)' }}
          >
            VRF: {s.vrf_name || vrf}
          </span>
        )}
        {pct != null && (
          <div style={{ fontSize: '0.82rem', display: 'flex', alignItems: 'center', gap: 'var(--space-1)' }}>
            <strong>Utilization:</strong>
            <ProgressBar value={pct} tone={utilizationTone(pct)} style={{ width: 80, flex: 'none' }} />
            {pct}% ({s.used_count ?? '?'}/{s.total_count ?? '?'})
          </div>
        )}
        {ctx.is_conflict && (
          <span
            className="badge badge-danger"
            title={`IP appears in: ${(ctx.conflict_groups || []).join(', ')}`}
          >
            IP Conflict
          </span>
        )}
      </div>
    </div>
  );
}

function OverviewTab({
  cpu,
  mem,
  rt,
  pl,
}: {
  cpu: MetricQuery;
  mem: MetricQuery;
  rt: MetricQuery;
  pl: MetricQuery;
}) {
  const cpuSeries = useMemo(() => extractSeries(cpu.data, 'CPU %'), [cpu.data]);
  const memSeries = useMemo(() => extractSeries(mem.data, 'Memory %'), [mem.data]);
  const rtSeries = useMemo(() => extractSeries(rt.data, 'Response Time'), [rt.data]);
  const plSeries = useMemo(() => extractSeries(pl.data, 'Packet Loss'), [pl.data]);

  return (
    <div
      style={{
        display: 'grid',
        gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 360px), 1fr))',
        gap: 'var(--space-3)',
      }}
    >
      <ChartCard title="CPU %" query={cpu} series={cpuSeries}>
        <TimeSeriesChart series={cpuSeries} area yAxisName="%" yMin={0} yMax={100} />
      </ChartCard>
      <ChartCard title="Memory %" query={mem} series={memSeries}>
        <TimeSeriesChart series={memSeries} area yAxisName="%" yMin={0} yMax={100} />
      </ChartCard>
      <ChartCard title="Response Time (ms)" query={rt} series={rtSeries}>
        <TimeSeriesChart series={rtSeries} area yAxisName="ms" />
      </ChartCard>
      <ChartCard title="Packet Loss (%)" query={pl} series={plSeries}>
        <TimeSeriesChart series={plSeries} area yAxisName="%" yMin={0} />
      </ChartCard>
    </div>
  );
}

function UpsOverviewTab({
  battery,
  load,
  runtime,
  inVolts,
  outVolts,
  inHertz,
  batteryTemp,
  probeTemp,
  rt,
  pl,
}: {
  battery: MetricQuery;
  load: MetricQuery;
  runtime: MetricQuery;
  inVolts: MetricQuery;
  outVolts: MetricQuery;
  inHertz: MetricQuery;
  batteryTemp: MetricQuery;
  probeTemp: MetricQuery;
  rt: MetricQuery;
  pl: MetricQuery;
}) {
  const batterySeries = useMemo(() => extractSeries(battery.data, 'Battery %'), [battery.data]);
  const loadSeries = useMemo(() => extractSeries(load.data, 'Load %'), [load.data]);
  const runtimeSeries = useMemo(() => extractSeries(runtime.data, 'Runtime'), [runtime.data]);
  const voltageSeries = useMemo(
    () => [...extractSeries(inVolts.data, 'Input'), ...extractSeries(outVolts.data, 'Output')],
    [inVolts.data, outVolts.data],
  );
  const hertzSeries = useMemo(() => extractSeries(inHertz.data, 'Input frequency'), [inHertz.data]);
  const tempSeries = useMemo(
    // Most cards have no probe: leave its empty line out of the legend.
    () =>
      [...extractSeries(batteryTemp.data, 'Battery'), ...extractSeries(probeTemp.data, 'Probe')].filter(
        (s) => s.data.length > 0,
      ),
    [batteryTemp.data, probeTemp.data],
  );
  const rtSeries = useMemo(() => extractSeries(rt.data, 'Response Time'), [rt.data]);
  const plSeries = useMemo(() => extractSeries(pl.data, 'Packet Loss'), [pl.data]);

  return (
    <div
      style={{
        display: 'grid',
        gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 360px), 1fr))',
        gap: 'var(--space-3)',
      }}
    >
      <ChartCard title="Battery Capacity %" query={battery} series={batterySeries}>
        <TimeSeriesChart series={batterySeries} area yAxisName="%" yMin={0} yMax={100} />
      </ChartCard>
      <ChartCard title="Output Load %" query={load} series={loadSeries}>
        <TimeSeriesChart series={loadSeries} area yAxisName="%" yMin={0} yMax={100} />
      </ChartCard>
      <ChartCard title="Runtime Left (min)" query={runtime} series={runtimeSeries}>
        <TimeSeriesChart series={runtimeSeries} area yAxisName="min" yMin={0} />
      </ChartCard>
      <ChartCard title="Input / Output Voltage (V)" query={inVolts} series={voltageSeries}>
        <TimeSeriesChart series={voltageSeries} yAxisName="V" />
      </ChartCard>
      <ChartCard title="Input Frequency (Hz)" query={inHertz} series={hertzSeries}>
        <TimeSeriesChart series={hertzSeries} yAxisName="Hz" />
      </ChartCard>
      <ChartCard title="Temperature (°C)" query={batteryTemp} series={tempSeries}>
        <TimeSeriesChart series={tempSeries} yAxisName="°C" />
      </ChartCard>
      <ChartCard title="Response Time (ms)" query={rt} series={rtSeries}>
        <TimeSeriesChart series={rtSeries} area yAxisName="ms" />
      </ChartCard>
      <ChartCard title="Packet Loss (%)" query={pl} series={plSeries}>
        <TimeSeriesChart series={plSeries} area yAxisName="%" yMin={0} />
      </ChartCard>
    </div>
  );
}

/** The parts of a metric query a chart card needs to pick its state. */
interface MetricQuery {
  data?: MetricQueryResult;
  isLoading: boolean;
  error: Error | null;
}

// Matches the TimeSeriesChart default height, so a card keeps its size when
// the placeholder is replaced by the chart.
const CHART_PLACEHOLDER_HEIGHT = 240;

/** A titled chart that shows a loading, error or empty state until it has points. */
function ChartCard({
  title,
  query,
  series,
  children,
}: {
  title: string;
  query: MetricQuery;
  series: TimeSeries[];
  children: React.ReactNode;
}) {
  const hasPoints = series.some((s) => s.data.length > 0);
  let body = children;
  if (!hasPoints) {
    body = (
      <div
        style={{
          minHeight: CHART_PLACEHOLDER_HEIGHT,
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
        }}
      >
        {query.isLoading ? (
          <LoadingState />
        ) : query.error ? (
          <EmptyState compact message="Could not load this metric" description={query.error.message} />
        ) : (
          <EmptyState
            compact
            message="No data in this time range"
            description="Samples appear here after the device has been polled."
          />
        )}
      </div>
    );
  }
  return (
    <div className="card-inset" style={{ minWidth: 0 }}>
      <div
        className="card-title"
        style={{ fontSize: 'var(--text-base)', marginBottom: 'var(--space-2)' }}
      >
        {title}
      </div>
      {body}
    </div>
  );
}

function extractSeries(result: MetricQueryResult | undefined, name: string): TimeSeries[] {
  if (!result) return [{ name, data: [] }];
  const raw = result.data || [];
  return [
    {
      name,
      // A sample with no value is left out, not drawn as a measured 0.
      data: raw.flatMap((d) => {
        const value = d.val_avg ?? d.value;
        return value == null ? [] : [{ time: d.sampled_at || d.period_start || d.timestamp || '', value }];
      }),
    },
  ];
}

// ── Tab content ────────────────────────────────────────────────────────────

interface MonitoringAlert {
  id: number;
  created_at: string;
  severity: string;
  metric?: string;
  message?: string;
  acknowledged?: boolean;
}

function AlertsTab({ alerts, loading }: { alerts: MonitoringAlert[]; loading: boolean }) {
  const [correlateId, setCorrelateId] = useState<number | null>(null);

  if (loading) return <LoadingState text="Loading alerts…" />;
  if (!alerts.length) return <EmptyState compact message="No alerts for this device" />;
  return (
    <>
      <table className="data-table">
        <thead>
          <tr>
            <th>Time</th>
            <th>Severity</th>
            <th>Metric</th>
            <th>Message</th>
            <th>Status</th>
            <th></th>
          </tr>
        </thead>
        <tbody>
          {alerts.map((a) => (
            <tr key={a.id}>
              <td>{formatBackendDateTime(a.created_at)}</td>
              <td>
                <SeverityBadge severity={a.severity} />
              </td>
              <td>{a.metric || ''}</td>
              <td>{a.message || ''}</td>
              <td>{a.acknowledged ? 'Ack' : 'Open'}</td>
              <td>
                <button
                  type="button"
                  className="btn btn-sm btn-secondary"
                  onClick={() => setCorrelateId(a.id)}
                  title="View correlated deployments and config drift"
                >
                  Correlate
                </button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <AlertCorrelationModal
        isOpen={correlateId != null}
        onClose={() => setCorrelateId(null)}
        alertId={correlateId}
      />
    </>
  );
}

interface ComplianceResult {
  profile_name?: string;
  status?: string;
  score?: number | null;
  scanned_at?: string;
}

function ComplianceTab({
  results,
  loading,
}: {
  results: ComplianceResult[];
  loading: boolean;
}) {
  if (loading) return <LoadingState text="Loading compliance…" />;
  if (!results.length) return <EmptyState compact message="No compliance data for this device" />;
  return (
    <table className="data-table">
      <thead>
        <tr>
          <th>Profile</th>
          <th>Status</th>
          <th>Score</th>
          <th>Scanned</th>
        </tr>
      </thead>
      <tbody>
        {results.map((r, i) => {
          const cls =
            r.status === 'pass' ? 'success' : r.status === 'fail' ? 'danger' : 'warning';
          return (
            <tr key={i}>
              <td>{r.profile_name || ''}</td>
              <td>
                <span className={`badge badge-${cls}`}>{r.status || ''}</span>
              </td>
              <td>{r.score != null ? r.score + '%' : 'N/A'}</td>
              <td>{formatBackendDateTime(r.scanned_at, 'N/A')}</td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

interface SyslogEvent {
  timestamp?: string;
  severity?: string;
  message?: string;
  event_data?: string;
}

function SyslogTab({ events, loading }: { events: SyslogEvent[]; loading: boolean }) {
  if (loading) return <LoadingState text="Loading syslog…" />;
  if (!events.length) return <EmptyState compact message="No syslog events for this device" />;
  return (
    <table className="data-table">
      <thead>
        <tr>
          <th>Time</th>
          <th>Severity</th>
          <th>Message</th>
        </tr>
      </thead>
      <tbody>
        {events.map((e, i) => {
          const sev = e.severity || '';
          return (
            <tr key={i}>
              <td style={{ whiteSpace: 'nowrap' }}>
                {formatBackendDateTime(e.timestamp, '-')}
              </td>
              <td>
                <SeverityBadge severity={sev} />
              </td>
              <td>{e.message || e.event_data || '-'}</td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}
