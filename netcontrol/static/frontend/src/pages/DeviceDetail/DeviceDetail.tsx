import { Suspense, useMemo } from 'react';
import { Link, Navigate, useLocation, useNavigate, useParams } from 'react-router';

import { useAuthStatus } from '@/api/auth';
import { Callout } from '@/components/Callout';
import { EmptyState } from '@/components/EmptyState';
import { InterfaceAddressesTable } from '@/components/InterfaceAddressesTable';
import { DeviceCircuits } from '@/pages/Circuits/DeviceCircuits';
import { DeviceDcim } from '@/pages/Dcim/DeviceDcim';
import { useCanReadRouting } from '@/pages/Routing/routingHooks';
import { CAPACITY_METRICS, parseCapacityMetric } from '@/pages/Monitoring/capacity';
import { DhcpPoolsPanel } from '@/pages/Monitoring/DhcpPoolsPanel';
import { WirelessApsPanel } from '@/pages/Monitoring/WirelessApsPanel';
import { PollHistory } from './PollHistory';
import { DeviceLifecycle } from '@/pages/Software/DeviceLifecycle';
import { HostClusters } from '@/pages/Virtualization/HostClusters';
import { LoadingState } from '@/components/LoadingState';
import { DeviceDiagnosis } from '@/pages/Jobs/DeviceDiagnosis';
import { PageHelp } from '@/components/PageHelp';
import { PageLoader } from '@/components/PageLoader';
import { ProgressBar } from '@/components/ProgressBar';
import { TabBar } from '@/components/TabBar';
import { TracePathLink } from '@/components/TracePathLink';
import { formatBackendDateTime } from '@/lib/datetime';
import {
  DEFAULT_DEVICE_TAB,
  DEVICE_TAB_IDS,
  DEVICE_TABS,
  type DeviceTab,
  deviceBasePath,
  devicePath,
  movedDeviceTabTarget,
} from '@/lib/devicePath';
import { lazyNamed } from '@/lib/lazyNamed';
import { utilizationTone } from '@/lib/severity';
import { deviceMapPath } from '@/lib/mapPath';
import { tracePath } from '@/lib/tracePath';
import { ChartNote } from '@/components/ChartNote';
import { compareSeries, type PreviousQuery } from '@/lib/compare';
import { TimeSeries } from '@/lib/echart';
import { HostChart } from './HostChart';
import { GraphTemplatesSection } from './GraphTemplatesSection';
import { useBaselineBand } from '@/lib/useBaselineBand';
import { useTimeRange } from '@/lib/timeRange-context';
import { useParamFilter } from '@/lib/useLinkedParam';
import { usePathTab } from '@/lib/usePathTab';
import {
  MetricQueryResult,
  MonitoringPoll,
  useComplianceResults,
  useHostHealth,
  useInterfaceTimeSeries,
  useIpamAddressContext,
  useMetricQuery,
  useMonitoringPollHistory,
  useVendorStatus,
} from '@/api/deviceDetail';

import { CatoSocketStatusCard } from './CatoSocketStatusCard';
import { CustomValuesCard } from './CustomValuesCard';
import { NAS_TYPES, POWER_UNIT_TYPES } from '@/lib/deviceTypes';
import { deviceCompareLink } from '@/lib/metricCompare';
import { canUseFeature } from '@/lib/tabGating';
import { DeviceHealthHeader } from './DeviceHealthHeader';
import { DeviceInfoBar } from './DeviceInfoBar';
import { HealthLineCard } from './HealthLineCard';
import { flowTalkersPath } from './flowView';
import { HostDependencies } from './HostDependencies';
import { SynologyStatusCard } from './SynologyStatusCard';
import { UpsStatusCard } from './UpsStatusCard';
import { IpsecPeersSection } from './IpsecPeersSection';
import { NeighborsSection } from './NeighborsSection';
import { MeasuredValuesSection } from './MeasuredValuesSection';
import { PollNowButton } from './PollNowButton';
import { SupportFileButton } from './SupportFileButton';

// Overview, the tab a device opens on, ships with the page; the larger tabs
// are their own chunks, fetched when first opened.
const InterfaceTab = lazyNamed(() => import('./InterfaceTab'), 'InterfaceTab');
const ServerAgentReadings = lazyNamed(() => import('../Settings/ServerAgentsSection'), 'ServerAgentReadings');
const BgpIntentSection = lazyNamed(() => import('./BgpIntentSection'), 'BgpIntentSection');
const ErrorsQosSummary = lazyNamed(() => import('./ErrorTrendingTab'), 'ErrorsQosSummary');
const FlowTab = lazyNamed(() => import('./FlowTab'), 'FlowTab');
const HardwareTab = lazyNamed(() => import('./HardwareTab'), 'HardwareTab');
const InterfaceDetail = lazyNamed(() => import('./InterfaceDetail'), 'InterfaceDetail');
const RoutesTab = lazyNamed(() => import('./RoutesTab'), 'RoutesTab');
const TimelineTab = lazyNamed(() => import('./TimelineTab'), 'TimelineTab');
const DeviceCertificates = lazyNamed(() => import('@/pages/Monitoring/DeviceCertificates'), 'DeviceCertificates');

// The tabs live in the URL: /devices/<id>/<tab> (lib/devicePath.ts).
type TabId = DeviceTab;

const TAB_HELP: Record<TabId, { title: string; text: string }> = {
  overview: {
    title: 'Device Health at a Glance',
    text: 'CPU, memory, response time, and packet loss for this device over the selected range. Administrators also see server agent readings for enrolled hosts. Below, the round-trip time, jitter, loss and MOS of each IP SLA operation and the temperature, voltage and current sensors, when the device has them, then the newest polls with what each read.',
  },
  interfaces: {
    title: 'Per-Interface Metrics',
    text: 'Bandwidth in/out, utilization, and operational status for each interface, with traffic charts for the busiest ones over the selected range. Errors and QoS by interface lists the open error events and every interface with errors, discards or a QoS policy. Select an interface for its detail: its traffic, error and discard counts (CRC, input/output errors, discards) with their trend and events, and the classes of its QoS policies with their rates, drops and queue depth.',
  },
  flow: {
    title: 'Flow Traffic for This Device',
    text: 'NetFlow/sFlow/IPFIX records this device has exported. Top talkers, applications, conversations, and a bps timeline - scoped to this host and the selected time range.',
  },
  routes: {
    title: 'Route Table and Its Changes',
    text: 'The route table at the last full read, every prefix added, withdrawn or changed (next hop, protocol, distance or metric) between two reads, and the net diff over a window. Watched prefixes alert when they go missing or move to another next hop, so a silent withdrawal shows before the traffic counters do.',
  },
  timeline: {
    title: 'What Happened on This Device',
    text: 'Alerts, syslog messages, edits of this host record and up / down changes of the device and its interfaces in one list, newest first. Filter by kind. An alert opens its alert page; Correlate lists the deployments and config drift before it. The Changes kind shows each edit field by field.',
  },
  compliance: {
    title: 'Compliance Status for This Host',
    text: 'Most recent scan results across every profile assigned to this device, with the status and score of each scan.',
  },
  hardware: {
    title: 'Hardware Components and Certificates',
    text: 'The chassis, modules, power supplies, fans and transceivers read from this device, each with its serial, and every change to them, newest first. Below, the TLS certificate the device presents on each checked management port with its expiry, issuer, key and trust, plus manual entries and OPNsense certificates of this host; Check now reads them at once.',
  },
};

// A UPS has its own Overview charts (UpsOverviewTab).
const UPS_OVERVIEW_HELP: (typeof TAB_HELP)[TabId] = {
  title: 'UPS Health at a Glance',
  text: 'Battery capacity, output load, runtime left, voltage, input frequency, temperature, response time, and packet loss for this UPS over the selected range. The first place to look when triaging an alert. Below, the newest polls with what each read.',
};

/**
 * The device page. A URL naming a tab of the twelve-tab page (`/devices/<id>/alerts`)
 * is sent to that content's new home first, its query and hash kept.
 */
export function DeviceDetail() {
  const { hostId } = useParams<{ hostId: string }>();
  const { pathname, search, hash } = useLocation();
  const moved = hostId ? movedDeviceTabTarget(hostId, pathname, search, hash) : null;
  if (moved) return <Navigate to={moved} replace />;
  return <DevicePage />;
}

function DevicePage() {
  const { hostId: hostIdParam } = useParams<{ hostId: string }>();
  const navigate = useNavigate();
  const location = useLocation();
  const parsedHostId = hostIdParam ? parseInt(hostIdParam, 10) : NaN;
  const hostId = Number.isFinite(parsedHostId) ? parsedHostId : null;
  const { range, compare } = useTimeRange();

  const auth = useAuthStatus();
  const canReadRouting = useCanReadRouting();
  const flowHidden = useMemo(
    () => new Set(auth.data?.feature_visibility_hidden ?? []).has('traffic-analysis'),
    [auth.data?.feature_visibility_hidden],
  );
  const TABS = useMemo(
    () => DEVICE_TABS.filter((t) => t.id !== 'flow' || !flowHidden),
    [flowHidden],
  );
  const allowedTabs = useMemo(() => TABS.map((t) => t.id), [TABS]);
  // The tab is the URL's: /devices/<id> is Overview, an unknown segment or a
  // hidden tab (Flow with traffic analysis hidden) is rewritten to Overview.
  const [tab] = usePathTab<TabId>(
    deviceBasePath(hostIdParam ?? ''),
    DEVICE_TAB_IDS,
    DEFAULT_DEVICE_TAB,
    allowedTabs,
  );
  // A tab change replaces the history entry, so Back (the browser's or the
  // button's) returns to the list the device was opened from.
  const selectTab = (next: TabId) => {
    if (hostId != null && next !== tab) navigate(devicePath(hostId, next), { replace: true });
  };
  // The page was opened from another one in this app (not a fresh tab or a
  // pasted URL): Back returns there.
  const cameFromApp = location.key !== 'default';
  const goBack = () => (cameFromApp ? navigate(-1) : navigate('/monitoring'));

  const loadOverview = tab === 'overview';
  const loadInterfaces = tab === 'interfaces';
  const loadCompliance = tab === 'compliance';
  // Interfaces: the interface whose row detail is open.
  const [openInterface] = useParamFilter('if', (v) => (v ? v.slice(0, 200) : null));
  // Overview: the metric a Capacity row opened (`?metric=`). CPU and memory
  // are picked out among the charts; any other gets its own chart on top.
  const [focusMetric, setFocusMetric] = useParamFilter('metric', parseCapacityMetric);

  const polls = useMonitoringPollHistory(hostId, 1);
  // An APC UPS has no CPU or memory: its Overview charts battery, load,
  // runtime, voltage, frequency and temperature.
  const isUps = POWER_UNIT_TYPES.includes(polls.data?.polls?.[0]?.device_type ?? '');
  // A Synology NAS, and a storage system read into the same state, keeps
  // the CPU and memory charts and adds its state card.
  const isNas = NAS_TYPES.includes(polls.data?.polls?.[0]?.device_type ?? '');
  const isSocket = polls.data?.polls?.[0]?.device_type === 'cato_socket';
  const vendor = useVendorStatus(hostId, isUps || isNas || isSocket);
  const cpu = useMetricQuery('cpu_percent', hostId, range, loadOverview && !isUps, compare);
  const mem = useMetricQuery('memory_percent', hostId, range, loadOverview && !isUps, compare);
  const battery = useMetricQuery('ups_battery_capacity_pct', hostId, range, loadOverview && isUps, compare);
  const load = useMetricQuery('ups_output_load_pct', hostId, range, loadOverview && isUps, compare);
  const runtime = useMetricQuery('ups_runtime_minutes', hostId, range, loadOverview && isUps, compare);
  const inVolts = useMetricQuery('ups_input_voltage_v', hostId, range, loadOverview && isUps, compare);
  const outVolts = useMetricQuery('ups_output_voltage_v', hostId, range, loadOverview && isUps, compare);
  const inHertz = useMetricQuery('ups_input_frequency_hz', hostId, range, loadOverview && isUps, compare);
  const batteryTemp = useMetricQuery('ups_battery_temperature_c', hostId, range, loadOverview && isUps, compare);
  const probeTemp = useMetricQuery('ups_probe_temperature_c', hostId, range, loadOverview && isUps, compare);
  const rt = useMetricQuery('response_time_ms', hostId, range, loadOverview, compare);
  const pl = useMetricQuery('packet_loss_pct', hostId, range, loadOverview, compare);
  const focusCharted = !isUps && (focusMetric === 'cpu_percent' || focusMetric === 'memory_percent');
  const focused = useMetricQuery(focusMetric ?? '', hostId, range, loadOverview && focusMetric != null && !focusCharted, compare);
  const ifData = useInterfaceTimeSeries(hostId, range, loadInterfaces, compare);
  const compliance = useComplianceResults(hostId, 20, loadCompliance);

  const latestPoll: MonitoringPoll | null =
    (polls.data?.polls && polls.data.polls[0]) || null;
  const ip = latestPoll?.ip_address || null;
  const vrf = latestPoll?.vrf_name || null;
  // A device that was never polled still has its inventory address.
  const health = useHostHealth(hostId);
  const traceAddress = ip ?? health.data?.ip_address;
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
  const interfaceLink = (name: string) => devicePath(hostId, 'interfaces', { if: name });
  const help = isUps && tab === 'overview' ? UPS_OVERVIEW_HELP : TAB_HELP[tab];

  return (
    <div>
      {/* The back button sits beside the title, not inside it: .page-title
          clips its text to a gradient, which would blank the button label. */}
      <div className="page-header">
        <div style={{ display: 'flex', alignItems: 'center', gap: 'var(--space-2)' }}>
          <button
            className="btn btn-sm btn-ghost"
            onClick={goBack}
            aria-label={cameFromApp ? 'Back to the previous page' : 'Back to devices'}
          >
            {cameFromApp ? '← Back' : '← Devices'}
          </button>
          <h2 className="page-title">{title}</h2>
        </div>
        <div style={{ display: 'flex', gap: 'var(--space-2)', flexWrap: 'wrap' }}>
          <PollNowButton hostId={hostId} />
          <SupportFileButton hostId={hostId} deviceType={health.data?.device_type} />
          {canUseFeature('monitoring', auth.data) && (
            <Link to={deviceCompareLink(hostId)} className="btn btn-sm btn-secondary" title="Draw this device's CPU, memory and response time on the Compare metrics page">
              Compare metrics
            </Link>
          )}
          <TracePathLink to={deviceMapPath(hostId, true)} className="btn btn-sm btn-secondary" title="Open the Topology map zoomed in on this device and its neighbors">
            Show on map
          </TracePathLink>
          {traceAddress && (
            <>
              <TracePathLink to={tracePath({ src: traceAddress })} className="btn btn-sm btn-secondary" title={`Open the map and trace from ${traceAddress} to an address you add`}>
                Trace from here
              </TracePathLink>
              <TracePathLink to={tracePath({ dst: traceAddress })} className="btn btn-sm btn-secondary" title={`Open the map and trace to ${traceAddress} from an address you add`}>
                Trace to here
              </TracePathLink>
            </>
          )}
        </div>
      </div>

      <div className="stack stack-sm" style={{ marginBottom: 'var(--space-4)' }}>
        <DeviceHealthHeader hostId={hostId} />
        <DeviceInfoBar poll={latestPoll} hostId={hostId} />
        {isUps && <UpsStatusCard vendor={vendor.data} />}
        {isNas && <SynologyStatusCard vendor={vendor.data} />}
        {isSocket && <CatoSocketStatusCard vendor={vendor.data} />}
        <DeviceDiagnosis key={hostId} hostId={hostId} deviceType={latestPoll?.device_type} />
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
        onChange={selectTab}
        aria-label="Device sections"
      />

      <div className="card card-sm" style={{ overflow: 'hidden' }}>
        <PageHelp pageKey={`device-detail.${tab}`} title={help.title} text={help.text} />
        <Suspense fallback={<PageLoader />}>
          {tab === 'overview' && (
            <div className="stack">
            {focusMetric && !focusCharted && (
              <FocusedMetricChart
                hostId={hostId}
                label={CAPACITY_METRICS[focusMetric].label}
                unit={CAPACITY_METRICS[focusMetric].unit}
                query={focused}
                onClose={() => setFocusMetric(null)}
              />
            )}
            <HealthLineCard hostId={hostId} range={range} />
            {auth.data?.role === 'admin' && <ServerAgentReadings key={hostId} hostId={hostId} />}
            {isUps ? (
              <UpsOverviewTab
                hostId={hostId}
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
              <OverviewTab hostId={hostId} cpu={cpu} mem={mem} rt={rt} pl={pl} focus={focusCharted ? focusMetric : null} />
            )}
            <MeasuredValuesSection hostId={hostId} range={range} compare={compare} />
            <CustomValuesCard hostId={hostId} />
            <GraphTemplatesSection hostId={hostId} range={range} />
            <PollHistory hostId={hostId} />
            </div>
          )}
          {tab === 'interfaces' && (
            <div className="stack">
              {openInterface && (
                <InterfaceDetail
                  key={openInterface}
                  hostId={hostId}
                  range={range}
                  name={openInterface}
                  ifData={ifData.data}
                  previous={ifData.previous}
                  latestPoll={latestPoll}
                  closeTo={devicePath(hostId, 'interfaces')}
                  flowTo={flowHidden ? null : flowTalkersPath(hostId, openInterface)}
                />
              )}
              <InterfaceTab
                ifData={ifData.data}
                previous={ifData.previous}
                latestPoll={latestPoll}
                loading={ifData.isLoading}
                hostId={hostId}
                linkFor={interfaceLink}
                selected={openInterface}
              />
              <ErrorsQosSummary hostId={hostId} range={range} linkFor={interfaceLink} />
              <div className="card-inset" style={{ minWidth: 0 }}>
                <InterfaceAddressesTable hostId={hostId} />
              </div>
              {canReadRouting && (
                <div className="card-inset" style={{ minWidth: 0 }}>
                  <BgpIntentSection hostId={hostId} />
                </div>
              )}
              <IpsecPeersSection hostId={hostId} />
              <NeighborsSection hostId={hostId} />
              <div className="card-inset" style={{ minWidth: 0 }}>
                <DeviceCircuits hostId={hostId} />
              </div>
            </div>
          )}
          {tab === 'flow' && !flowHidden && <FlowTab hostId={hostId} range={range} />}
          {tab === 'routes' && <RoutesTab hostId={hostId} />}
          {tab === 'timeline' && <TimelineTab hostId={hostId} latestPoll={latestPoll} />}
          {tab === 'compliance' && (
            <ComplianceTab
              results={compliance.data?.results || []}
              loading={compliance.isLoading}
            />
          )}
          {tab === 'hardware' && (
            <div className="stack">
              <HardwareTab hostId={hostId} />
              <section id="certificates" aria-label="Certificates" className="stack stack-sm">
                <div style={{ fontWeight: 600 }}>Certificates</div>
                <DeviceCertificates hostId={hostId} />
              </section>
            </div>
          )}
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
  hostId,
  cpu,
  mem,
  rt,
  pl,
  focus,
}: {
  hostId: number;
  cpu: MetricQuery;
  mem: MetricQuery;
  rt: MetricQuery;
  pl: MetricQuery;
  /** The metric a Capacity row opened, picked out. */
  focus: string | null;
}) {
  const cpuSeries = useMemo(() => extractSeries(cpu.data, 'CPU %'), [cpu.data]);
  const memSeries = useMemo(() => extractSeries(mem.data, 'Memory %'), [mem.data]);
  const rtSeries = useMemo(() => extractSeries(rt.data, 'Response Time'), [rt.data]);
  const plSeries = useMemo(() => extractSeries(pl.data, 'Packet Loss'), [pl.data]);
  // The range learned as normal for each hour, shaded behind each line.
  const cpuBand = useBaselineBand(hostId, 'cpu_percent', cpuSeries);
  const memBand = useBaselineBand(hostId, 'memory_percent', memSeries);
  const rtBand = useBaselineBand(hostId, 'response_time_ms', rtSeries);
  const plBand = useBaselineBand(hostId, 'packet_loss_pct', plSeries);

  return (
    <div
      className="device-chart-grid"
      style={{
        display: 'grid',
        gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 360px), 1fr))',
        gap: 'var(--space-3)',
      }}
    >
      <ChartCard title="CPU %" query={cpu} name="CPU %" focused={focus === 'cpu_percent'}>
        {(series) => (
          <>
            <HostChart hostId={hostId} series={series} area yAxisName="%" yMin={0} yMax={100} band={cpuBand.band} downloadName="CPU %" />
            <ChartNote text={cpuBand.caption} />
          </>
        )}
      </ChartCard>
      <ChartCard title="Memory %" query={mem} name="Memory %" focused={focus === 'memory_percent'}>
        {(series) => (
          <>
            <HostChart hostId={hostId} series={series} area yAxisName="%" yMin={0} yMax={100} band={memBand.band} downloadName="Memory %" />
            <ChartNote text={memBand.caption} />
          </>
        )}
      </ChartCard>
      <ChartCard title="Response Time (ms)" query={rt} name="Response Time">
        {(series) => (
          <>
            <HostChart hostId={hostId} series={series} area yAxisName="ms" band={rtBand.band} downloadName="Response time" />
            <ChartNote text={rtBand.caption} />
          </>
        )}
      </ChartCard>
      <ChartCard title="Packet Loss (%)" query={pl} name="Packet Loss">
        {(series) => (
          <>
            <HostChart hostId={hostId} series={series} area yAxisName="%" yMin={0} band={plBand.band} downloadName="Packet loss" />
            <ChartNote text={plBand.caption} />
          </>
        )}
      </ChartCard>
    </div>
  );
}

function UpsOverviewTab({
  hostId,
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
  hostId: number;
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
  return (
    <div
      className="device-chart-grid"
      style={{
        display: 'grid',
        gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 360px), 1fr))',
        gap: 'var(--space-3)',
      }}
    >
      <ChartCard title="Battery Capacity %" query={battery} name="Battery %">
        {(series) => <HostChart hostId={hostId} series={series} area yAxisName="%" yMin={0} yMax={100} downloadName="Battery capacity %" />}
      </ChartCard>
      <ChartCard title="Output Load %" query={load} name="Load %">
        {(series) => <HostChart hostId={hostId} series={series} area yAxisName="%" yMin={0} yMax={100} downloadName="Output load %" />}
      </ChartCard>
      <ChartCard title="Runtime Left (min)" query={runtime} name="Runtime">
        {(series) => <HostChart hostId={hostId} series={series} area yAxisName="min" yMin={0} downloadName="Runtime left" />}
      </ChartCard>
      <ChartCard title="Input / Output Voltage (V)" query={inVolts} name="Input" second={{ query: outVolts, name: 'Output' }}>
        {(series) => <HostChart hostId={hostId} series={series} yAxisName="V" downloadName="Input and output voltage" />}
      </ChartCard>
      <ChartCard title="Input Frequency (Hz)" query={inHertz} name="Input frequency">
        {(series) => <HostChart hostId={hostId} series={series} yAxisName="Hz" downloadName="Input frequency" />}
      </ChartCard>
      <ChartCard title="Temperature (°C)" query={batteryTemp} name="Battery" second={{ query: probeTemp, name: 'Probe' }}>
        {(series) => <HostChart hostId={hostId} series={series} yAxisName="°C" downloadName="Temperature" />}
      </ChartCard>
      <ChartCard title="Response Time (ms)" query={rt} name="Response Time">
        {(series) => <HostChart hostId={hostId} series={series} area yAxisName="ms" downloadName="Response time" />}
      </ChartCard>
      <ChartCard title="Packet Loss (%)" query={pl} name="Packet Loss">
        {(series) => <HostChart hostId={hostId} series={series} area yAxisName="%" yMin={0} downloadName="Packet loss" />}
      </ChartCard>
    </div>
  );
}

/** The parts of a metric query a chart card needs to pick its state. */
interface MetricQuery {
  data?: MetricQueryResult;
  isLoading: boolean;
  error: Error | null;
  /** The period before the range, while comparing. */
  previous?: PreviousQuery<MetricQueryResult>;
}

// Matches the TimeSeriesChart default height, so a card keeps its size when
// the placeholder is replaced by the chart.
const CHART_PLACEHOLDER_HEIGHT = 240;

/** A titled chart that shows a loading, error or empty state until it has points. */
function ChartCard({
  title,
  query,
  name,
  second,
  children,
  focused = false,
}: {
  title: string;
  query: MetricQuery;
  /** The line's name in the legend and tooltip. */
  name: string;
  /** A second metric drawn on the same chart. */
  second?: { query: MetricQuery; name: string };
  children: (series: TimeSeries[]) => React.ReactNode;
  /** The chart a link opened (`?metric=`): outlined and marked current. */
  focused?: boolean;
}) {
  const { series, note } = useMetricChart(query, name, second);
  const hasPoints = series.some((s) => s.data.length > 0);
  let body: React.ReactNode;
  if (hasPoints) {
    body = children(series);
  } else {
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
    <div
      className="card-inset"
      style={{ minWidth: 0, ...(focused ? { outline: '2px solid var(--primary)' } : {}) }}
      aria-current={focused || undefined}
    >
      <div
        className="card-title"
        style={{ fontSize: 'var(--text-base)', marginBottom: 'var(--space-2)' }}
      >
        {title}
      </div>
      {body}
      <ChartNote text={note} />
    </div>
  );
}

/** A card's lines: its metric, a second one when given, and the period before while comparing. */
function useMetricChart(query: MetricQuery, name: string, second?: { query: MetricQuery; name: string }) {
  const data = query.data;
  const before = query.previous?.data;
  const failed = query.previous?.error;
  const comparing = query.previous != null;
  const secondData = second?.query.data;
  const secondBefore = second?.query.previous?.data;
  const secondFailed = second?.query.previous?.error;
  const secondName = second?.name;
  return useMemo(() => {
    const lines = (first?: MetricQueryResult, other?: MetricQueryResult) => {
      const all = [...extractSeries(first, name), ...(secondName ? extractSeries(other, secondName) : [])];
      // Most cards have no probe: leave a second metric's empty line out of the legend.
      return secondName ? all.filter((s) => s.data.length > 0) : all;
    };
    const ready = before && (!secondName || secondBefore);
    const previous = comparing
      ? {
          data: ready ? { ...before, result: [before.result, secondBefore?.result] as const } : undefined,
          error: failed || secondFailed,
        }
      : undefined;
    return compareSeries(lines(data, secondData), { data, previous }, ([first, other]) => lines(first, other));
  }, [name, secondName, data, secondData, comparing, before, secondBefore, failed, secondFailed]);
}

/** The chart of a metric a Capacity row opened that Overview does not chart itself. */
function FocusedMetricChart({
  hostId,
  label,
  unit,
  query,
  onClose,
}: {
  hostId: number;
  label: string;
  unit: string;
  query: MetricQuery;
  onClose: () => void;
}) {
  return (
    <section aria-label={`${label} chart`} className="stack stack-sm">
      <ChartCard title={label} query={query} name={label} focused>
        {(series) => <HostChart hostId={hostId} series={series} area yAxisName={unit || undefined} unit={unit || undefined} downloadName={label} />}
      </ChartCard>
      <div>
        <button type="button" className="btn btn-sm btn-ghost" onClick={onClose}>
          Close the {label} chart
        </button>
      </div>
    </section>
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
