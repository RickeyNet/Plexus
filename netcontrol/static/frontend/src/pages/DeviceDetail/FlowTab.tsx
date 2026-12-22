import { useMemo, useState } from 'react';
import { Link } from 'react-router';

import { Callout } from '@/components/Callout';
import { LoadingState } from '@/components/LoadingState';
import { SegmentedControl } from '@/components/SegmentedControl';
import { TabBar } from '@/components/TabBar';
import { ClampedRangeHint } from '@/components/TimeRangeBar';
import { formatBackendDateTime } from '@/lib/datetime';
import { BarChart, TimeSeriesChart } from '@/lib/echart';
import type { TimeRange } from '@/lib/timeRange-context';
import { devicePath } from '@/lib/devicePath';
import { clampPreset, toHours } from '@/lib/timeRangeMap';
import { useParamFilter, useSetParams } from '@/lib/useLinkedParam';
import { FlowAsnAttribution, FlowTalkerAddress } from '@/pages/NetworkTools/FlowAsnDetails';
import { FlowApplicationsTable } from '@/pages/NetworkTools/FlowApplicationsTable';
import { flowInterfaceLabel, formatBytes } from '@/pages/NetworkTools/formatting';
import { useDeviceName } from './useDeviceName';
import {
  FLOW_RANGES,
  FlowConversation,
  FlowDirection,
  FlowExporter,
  FlowInterface,
  FlowTalker,
  FlowTimelinePoint,
  flowBucketMinutes,
  useFlowExporters,
  useFlowInterface,
  useFlowTimeline,
  useFlowTopApplications,
  useFlowTopConversations,
  useFlowTopInterfaces,
  useFlowViewTalkers,
} from '@/api/networkTools';

import {
  DEFAULT_FLOW_VIEW,
  FLOW_VIEWS,
  FLOW_WINDOW_OPTIONS,
  type FlowView,
  type FlowWindow,
  flowWindowCut,
  parseFlowIfIndex,
  parseFlowIfName,
  parseFlowView,
  parseFlowWindow,
} from './flowView';

interface Props {
  hostId: number;
  range: TimeRange;
}

/** What every flow view of the tab reads: the device, the window and the interface it is cut to. */
interface FlowScope {
  hostId: number;
  hours: number;
  ifName: string | null;
  ifIndex: number | null;
}

const DIRECTION_OPTIONS: { key: FlowDirection; label: string }[] = [
  { key: 'src', label: 'Sources' },
  { key: 'dst', label: 'Destinations' },
];

/**
 * The device Flow tab. The view (`?view=`), the window (`?window=`, else
 * the page's range) and the interface the views are cut to (`?if=<name>`
 * or `?if_index=<n>`) live in the URL (`flowView.ts`), so an interface
 * alert, an interface's detail or Capacity opens its top talkers.
 */
export function FlowTab({ hostId, range }: Props) {
  const setParams = useSetParams();
  const [viewParam] = useParamFilter('view', parseFlowView);
  const [windowParam] = useParamFilter('window', parseFlowWindow);
  const [ifName] = useParamFilter('if', parseFlowIfName);
  const [ifIndexParam] = useParamFilter('if_index', parseFlowIfIndex);
  const sub = viewParam ?? DEFAULT_FLOW_VIEW;
  const flowRange: FlowWindow = windowParam ?? clampPreset(range, FLOW_RANGES);
  const scope: FlowScope = {
    hostId,
    hours: toHours(flowRange),
    ifName,
    ifIndex: ifName ? null : ifIndexParam,
  };
  const linkFor = (query: { if?: string; if_index?: string }) =>
    devicePath(hostId, 'flow', { ...query, window: windowParam ?? undefined });

  return (
    <div className="stack stack-sm">
      <ExporterStatus hostId={hostId} />

      <TabBar
        tabs={FLOW_VIEWS}
        active={sub}
        onChange={(next: FlowView) => setParams({ view: next === DEFAULT_FLOW_VIEW ? null : next })}
        size="sm"
        aria-label="Flow views"
        trailing={
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: 'var(--space-2)' }}>
            {!windowParam && flowRange !== range && <ClampedRangeHint requested={range} shown={flowRange} />}
            <SegmentedControl
              options={FLOW_WINDOW_OPTIONS}
              value={flowRange}
              onChange={(next) => setParams({ window: next })}
              aria-label="Flow window"
            />
          </span>
        }
      />

      {(scope.ifName || scope.ifIndex != null) && (
        <InterfaceScope scope={scope} clearTo={devicePath(hostId, 'flow', { view: viewParam ?? undefined, window: windowParam ?? undefined })} />
      )}

      {sub === 'talkers' && <TalkersView scope={scope} />}
      {sub === 'applications' && <ApplicationsView scope={scope} />}
      {sub === 'conversations' && <ConversationsView scope={scope} />}
      {sub === 'interfaces' && <InterfacesView scope={scope} linkFor={linkFor} />}
      {sub === 'timeline' && <TimelineView scope={scope} />}
    </div>
  );
}

// ── Interface the views are cut to ──────────────────────────────────────────

function InterfaceScope({ scope, clearTo }: { scope: FlowScope; clearTo: string }) {
  const q = useFlowInterface(scope);
  const asked = scope.ifName ?? `index ${scope.ifIndex}`;
  const shown = q.data?.interface;
  const label = shown?.if_name || asked;
  return (
    <div
      className="card-inset"
      role="status"
      style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', justifyContent: 'space-between', gap: 'var(--space-2)' }}
    >
      <span style={{ fontSize: '0.85rem' }}>
        {q.error ? (
          <span style={{ color: 'var(--danger)' }}>
            Interface {asked}: {q.error.message}
          </span>
        ) : (
          <>
            Interface <strong>{label}</strong>: only the flows that entered or left on it.
            {flowWindowCut(scope.hours, q.data?.hours) && (
              <span className="text-muted">
                {' '}
                Flows are kept per interface for the last {q.data?.hours} hours only, so that is the window shown.
              </span>
            )}
          </>
        )}
      </span>
      <Link className="btn btn-sm btn-ghost" to={clearTo}>
        Show all interfaces
      </Link>
    </div>
  );
}

// ── Exporter status ─────────────────────────────────────────────────────────

function ExporterStatus({ hostId }: { hostId: number }) {
  const exporters = useFlowExporters();
  const rows = useMemo<FlowExporter[]>(
    () => (exporters.data?.exporters ?? []).filter((e) => e.host_id === hostId),
    [exporters.data, hostId],
  );

  if (exporters.isPending) {
    return <LoadingState text="Loading exporter status…" />;
  }
  if (exporters.error) {
    return (
      <Callout tone="danger">
        Failed to load exporter status: {(exporters.error as Error).message}
      </Callout>
    );
  }
  if (rows.length === 0) {
    return (
      <div className="card-inset">
        <span className="text-muted" style={{ fontSize: '0.85rem' }}>
          This device has not been seen as a flow exporter. Configure NetFlow v5/v9/IPFIX
          export to UDP/2055 or sFlow v5 to UDP/6343 on the device.
        </span>
      </div>
    );
  }

  return (
    <div className="card-inset">
      <div
        className="card-body"
        style={{
          display: 'grid',
          gridTemplateColumns: 'repeat(auto-fit, minmax(160px, 1fr))',
          gap: 'var(--space-2)',
        }}
      >
        {rows.map((r) => (
          <Item key={r.id} label={`${r.flow_type} from ${r.exporter_ip}`}>
            <div style={{ display: 'flex', flexDirection: 'column', gap: '0.1rem' }}>
              <span>
                <strong>{r.packets_received.toLocaleString()}</strong> packets
              </span>
              <span style={{ fontSize: '0.78rem', color: 'var(--text-muted)' }}>
                Sampling: {r.sampling_rate ? `1:${r.sampling_rate}` : '-'}
              </span>
              <span style={{ fontSize: '0.78rem', color: 'var(--text-muted)' }}>
                Last record: {formatBackendDateTime(r.last_record_at ?? r.last_seen)}
              </span>
            </div>
          </Item>
        ))}
      </div>
    </div>
  );
}

function Item({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div style={{ display: 'flex', flexDirection: 'column' }}>
      <span style={{ color: 'var(--text-muted)', fontSize: '0.75rem' }}>{label}</span>
      {children}
    </div>
  );
}

// ── Top talkers ─────────────────────────────────────────────────────────────

function TalkersView({ scope }: { scope: FlowScope }) {
  const [direction, setDirection] = useState<FlowDirection>('src');
  const q = useFlowViewTalkers({ ...scope, direction });

  return (
    <div className="card-inset">
      <div className="toolbar" style={{ justifyContent: 'space-between' }}>
        <h4 style={{ margin: 0, fontSize: '0.95rem' }}>
          Top {direction === 'src' ? 'Sources' : 'Destinations'}
        </h4>
        <SegmentedControl
          options={DIRECTION_OPTIONS}
          value={direction}
          onChange={setDirection}
          aria-label="Talker direction"
        />
      </div>
      <TalkersBody query={q} />
    </div>
  );
}

interface QueryShape<T> {
  data?: T[];
  error: Error | null;
  isPending: boolean;
}

function TalkersBody({ query }: { query: QueryShape<FlowTalker> }) {
  if (query.isPending) return <Skeleton />;
  if (query.error) return <ErrorRow message={query.error.message} />;
  const rows = (query.data ?? []).slice(0, 15);
  if (rows.length === 0) return <NoData />;

  return (
    <>
      <BarChart
        categories={rows.map((r) => r.ip)}
        values={rows.map((r) => r.total_bytes)}
        valueFormatter={formatBytes}
        rotateLabels={45}
        height={220}
      />
      <table
        className="data-table"
        style={{ fontSize: '0.85em', marginTop: '0.5rem' }}
      >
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

// ── Applications ────────────────────────────────────────────────────────────

function ApplicationsView({ scope }: { scope: FlowScope }) {
  const apps = useFlowTopApplications(scope);

  if (apps.isPending) return <Skeleton />;
  if (apps.error) return <ErrorRow message={apps.error.message} />;
  const rows = (apps.data ?? []).slice(0, 15);
  if (rows.length === 0) return <NoData />;

  return (
    <div className="card-inset">
      <h4 style={{ margin: '0 0 0.5rem', fontSize: '0.95rem' }}>
        Top Applications
      </h4>
      <FlowApplicationsTable rows={rows} height={240} />
    </div>
  );
}

// ── Conversations ───────────────────────────────────────────────────────────

function ConversationsView({ scope }: { scope: FlowScope }) {
  const convos = useFlowTopConversations(scope);

  if (convos.isPending) return <Skeleton />;
  if (convos.error) return <ErrorRow message={convos.error.message} />;
  const rows = (convos.data ?? []).slice(0, 20);
  if (rows.length === 0) return <NoData />;

  return (
    <div className="card-inset">
      <h4 style={{ margin: '0 0 0.5rem', fontSize: '0.95rem' }}>Top Conversations</h4>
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
          {rows.map((r: FlowConversation, i) => (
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

// ── Interfaces ──────────────────────────────────────────────────────────────

function InterfacesView({
  scope,
  linkFor,
}: {
  scope: FlowScope;
  /** The Flow tab cut to one interface (its talkers). */
  linkFor: (query: { if?: string; if_index?: string }) => string;
}) {
  const q = useFlowTopInterfaces(scope);

  if (q.isPending) return <Skeleton />;
  if (q.error) return <ErrorRow message={q.error.message} />;
  const rows = (q.data ?? []).slice(0, 15);
  if (rows.length === 0) return <NoData />;

  return (
    <div className="card-inset">
      <h4 style={{ margin: '0 0 0.5rem', fontSize: '0.95rem' }}>Top Interfaces</h4>
      <table className="data-table table-sm">
        <thead>
          <tr>
            <th>Interface</th>
            <th style={{ textAlign: 'right' }}>Index</th>
            <th style={{ textAlign: 'right' }}>In</th>
            <th style={{ textAlign: 'right' }}>Out</th>
            <th style={{ textAlign: 'right' }}>Flows</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r: FlowInterface) => (
            <tr key={`${r.exporter_ip}-${r.if_index}`}>
              <td>
                <Link
                  to={linkFor(r.if_name ? { if: r.if_name } : { if_index: String(r.if_index) })}
                  title={`Top talkers on ${flowInterfaceLabel(r)}`}
                >
                  {flowInterfaceLabel(r)}
                </Link>
              </td>
              <td style={{ textAlign: 'right' }}>{r.if_index}</td>
              <td style={{ textAlign: 'right' }}>{formatBytes(r.in_bytes)}</td>
              <td style={{ textAlign: 'right' }}>{formatBytes(r.out_bytes)}</td>
              <td style={{ textAlign: 'right' }}>{r.flow_count}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <div className="text-muted" style={{ fontSize: '0.78rem', marginTop: '0.25rem' }}>
        In: flows that entered on the interface; out: flows that left on it. Names come from
        SNMP polling or the device&apos;s OPNsense collection; without them the index is shown. Select an
        interface for its top talkers.
      </div>
    </div>
  );
}

// ── Timeline ────────────────────────────────────────────────────────────────

function TimelineView({ scope }: { scope: FlowScope }) {
  const deviceName = useDeviceName(scope.hostId);
  const timeline = useFlowTimeline(scope);
  const hours = scope.hours;

  if (timeline.isPending) return <Skeleton />;
  if (timeline.error) return <ErrorRow message={timeline.error.message} />;
  const points = timeline.data ?? [];
  if (points.length === 0) return <NoData />;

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
    <div className="card-inset">
      <h4 style={{ margin: '0 0 0.5rem', fontSize: '0.95rem' }}>Traffic over time</h4>
      <TimeSeriesChart
        series={series}
        downloadName={`Flow traffic ${deviceName}${scope.ifName ? ` ${scope.ifName}` : ''}`}
        area
        yAxisName="bps"
        height={300}
      />
      <div className="text-muted" style={{ fontSize: '0.78rem', marginTop: '0.25rem' }}>
        Bucket size: {bucketMinutes} min. Bytes are normalised to bps assuming a full bucket
        - the last bucket may underestimate if it hasn't closed yet.
      </div>
    </div>
  );
}

// ── Shared helpers ──────────────────────────────────────────────────────────

function NoData() {
  return (
    <p className="text-muted" style={{ padding: '0.5rem' }}>
      No flow data for this device in this window.
    </p>
  );
}

function ErrorRow({ message }: { message: string }) {
  return (
    <div style={{ color: 'var(--danger)', padding: '0.5rem' }}>
      Failed to load: {message}
    </div>
  );
}

function Skeleton() {
  return <div className="skeleton" style={{ height: '240px' }} />;
}

