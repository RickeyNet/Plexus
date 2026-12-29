import { useMemo, useState } from 'react';
import { Link } from 'react-router';

import { SortableTh } from '@/components/SortableTh';
import { useTableSort, type SortState } from '@/lib/useTableSort';
import { BusyButton } from '@/components/BusyButton';
import { useDialogs } from '@/components/DialogProvider-context';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { ChartNote } from '@/components/ChartNote';
import { compareSeries, type PreviousQuery } from '@/lib/compare';
import { BarChart } from '@/lib/echart';
import { HostChart } from './HostChart';
import { parseJsonArray } from '@/lib/json';
import { canWriteFeature } from '@/lib/tabGating';
import { usePendingKeys } from '@/lib/usePendingKeys';
import { useAuthStatus } from '@/api/auth';
import {
  InterfaceTimeSeriesEntry,
  InterfaceTimeSeriesResult,
  MonitoringPoll,
  PollIfDetail,
} from '@/api/deviceDetail';
import {
  useCriticalInterfaces,
  useInterfaceChoices,
  useSetCriticalInterfaces,
  type CriticalInterfaceSource,
  type PortDownVerdict,
} from '@/api/monitoring';
import { useCanWriteHost } from '@/pages/Configuration/scopeGating';

import {
  CRITICAL_READ_ONLY_REASON,
  LINK_CRITICAL_REASON,
  NOT_CLASSIFIED_REASON,
  criticalSources,
  missingCritical,
  nextManualNames,
  portDownText,
  portVerdicts,
} from './criticalInterfaces';
import {
  formatRate,
  formatSpeed,
  isLoopback,
  isMgmt,
  isPortChannel,
  isTunnel,
  isVlan,
} from './format';
import { MuteBar, MuteButton, MuteTickTd } from './InterfaceMuteControls';
import { InterfacePollingCell } from './InterfacePollingCell';
import { interfaceRows, trafficSeries } from './interfaceTraffic';
import { interfaceTrends, trendScale } from './interfaceTrend';
import { TrendCell } from './TrendCell';
import { typeLabel, withChoices, type ListedInterface } from './interfaceChoices';
import {
  criticalTableNames,
  filterInterfaces,
  INTERFACE_COMPARATORS,
  INTERFACE_FIRST_DIR,
  INTERFACE_TIE_BREAK,
  statusCounts,
  type InterfaceColumn,
} from './interfaceTable';
import { useInterfaceMute, type InterfaceMute } from './useInterfaceMute';

interface MergedInterface extends ListedInterface {
  in_octets?: number;
  out_octets?: number;
  lacp_active_members?: number;
  lacp_members?: number;
}

/** What the tables need to show and save each row's polling choice. */
interface Polling {
  hostId: number;
  canWrite: boolean;
  /** Muting and the tickboxes; null for a user who may not change the device. */
  mute: InterfaceMute | null;
}

const SORT_OPTIONS = { firstDir: INTERFACE_FIRST_DIR, tieBreak: INTERFACE_TIE_BREAK };

/** The sort the tables share: one order for every group. */
interface TableSortProps {
  sort: SortState<InterfaceColumn>;
  onSort: (key: InterfaceColumn) => void;
}

function Th({ col, sortProps, children }: { col: InterfaceColumn; sortProps: TableSortProps; children: React.ReactNode }) {
  return (
    <SortableTh sortKey={col} sort={sortProps.sort} onSort={sortProps.onSort}>
      {children}
    </SortableTh>
  );
}

interface Props {
  ifData: InterfaceTimeSeriesResult | undefined;
  /** The period before the range, while comparing. */
  previous?: PreviousQuery<InterfaceTimeSeriesResult>;
  latestPoll: MonitoringPoll | null;
  /** The interface time series is still being fetched. */
  loading?: boolean;
  /** The device: enables the critical interface column. */
  hostId?: number | null;
  /** The link of an interface's row detail: makes each name a link to it. */
  linkFor?: (name: string) => string;
  /** The interface whose detail is open: its row is marked. */
  selected?: string | null;
}

/** What a row needs to link and mark its interface. */
interface RowLinks {
  linkFor?: (name: string) => string;
  selected?: string | null;
  /** Names of the common interface type numbers (from the polling choices). */
  typeNames?: Record<string, string>;
}

/** The critical interface state and actions the tables share. */
interface CriticalControl {
  sources: Map<string, CriticalInterfaceSource>;
  /** Whether each port counts when it is down; null unless only links between network devices do. */
  ports: Map<string, PortDownVerdict> | null;
  /** The user may change the critical interfaces of this device. */
  canWrite: boolean;
  isSaving: (name: string) => boolean;
  /** A save is in flight: the other controls wait, since each PUT sends the whole list. */
  anySaving: boolean;
  setCritical: (name: string, critical: boolean) => void;
}

/** The critical interfaces of `hostId` with the flag/unflag action; null
 *  without a host. A failed save is shown in an error dialog. */
function useCriticalControl(hostId: number | null) {
  const { alert } = useDialogs();
  const query = useCriticalInterfaces(hostId);
  const save = useSetCriticalInterfaces();
  const saving = usePendingKeys<string>();
  const canWriteHost = useCanWriteHost();
  const canWrite = canWriteFeature('monitoring', useAuthStatus().data) && canWriteHost(hostId);
  const sources = useMemo(() => criticalSources(query.data), [query.data]);
  const ports = useMemo(() => portVerdicts(query.data), [query.data]);
  if (hostId == null || !query.data) return { query, control: null, canWrite };
  const control: CriticalControl = {
    sources,
    ports,
    canWrite,
    isSaving: saving.isPending,
    anySaving: saving.anyPending,
    setCritical: (name, critical) =>
      void saving.run(name, async () => {
        try {
          await save.mutateAsync({ hostId, ifNames: nextManualNames(query.data, name, critical) });
        } catch (e) {
          void alert({
            title: 'Critical interfaces not saved',
            message: `Could not ${critical ? 'mark' : 'unmark'} ${name}: ${(e as Error).message}`,
            variant: 'error',
          });
        }
      }),
  };
  return { query, control, canWrite };
}

// Narrowest column a table card may take before the grid drops to one column.
// Sized so the two-up layout only appears where both tables fit: at 1280 and
// 1024 viewports the cards stack instead of overflowing the page.
const WIDE_TABLE_MIN = 520;
const COMPACT_TABLE_MIN = 380;

// Pixel height of one bar row in the Top Interfaces chart.
const SUMMARY_BAR_HEIGHT = 24;

const formatPercent = (v: number) => `${v}%`;

export function InterfaceTab({ ifData, previous, latestPoll, loading = false, hostId = null, linkFor, selected = null }: Props) {
  const critical = useCriticalControl(hostId);
  const control = critical.control;
  const choices = useInterfaceChoices(hostId);
  const links: RowLinks = { linkFor, selected, typeNames: choices.data?.type_names };
  const tsInterfaces = useMemo(
    () => ifData?.data || ifData?.interfaces || [],
    [ifData],
  );
  // No newest samples for 90d, 365d and dates in the past: the last point of
  // the range stands in, and `averageNote` says it is not a current rate.
  const hasLatest = !!ifData?.latest?.length;
  const latest = useMemo(
    () => (hasLatest ? (ifData?.latest ?? []) : lastPerInterface(tsInterfaces, polledInterfaces(latestPoll))),
    [hasLatest, ifData, tsInterfaces, latestPoll],
  );
  const averageNote = !hasLatest && latest.length > 0 && bucketLabel(ifData?.bucket_seconds);
  // Every interface once: the polled rows with their choices, then the left out and unreported ones.
  const allMerged = useMemo(
    (): MergedInterface[] =>
      withChoices(
        mergeInterfaces(latest, latestPoll),
        choices.data?.interfaces ?? [],
        new Set(polledInterfaces(latestPoll).map((i) => i.name ?? '')),
      ),
    [latest, latestPoll, choices.data],
  );
  const mute = useInterfaceMute(hostId, choices.data?.interfaces ?? []);
  const polling: Polling | null =
    hostId != null && choices.data?.interfaces.length
      ? { hostId, canWrite: critical.canWrite, mute: critical.canWrite ? mute : null }
      : null;
  const [query, setQuery] = useState('');
  const merged = useMemo(() => filterInterfaces(allMerged, query), [allMerged, query]);
  const sorting = useTableSort<MergedInterface, InterfaceColumn>(merged, INTERFACE_COMPARATORS, { key: 'name', dir: 'asc' }, SORT_OPTIONS);
  const sortProps: TableSortProps = { sort: sorting.sort, onSort: sorting.toggle };
  // One pass over the samples already loaded: the rows draw from this, none asks for its own.
  const trends = useMemo(() => interfaceTrends(tsInterfaces), [tsInterfaces]);
  const trendMax = useMemo(() => trendScale(trends.values()), [trends]);

  // Summary bar chart of top 20 interfaces by utilization. One left out or not
  // reported now still has older samples in the range, which are not current.
  const summaryData = useMemo(() => {
    const off = new Set(allMerged.filter((i) => i.off).map((i) => i.name));
    const ifMap = new Map<string, InterfaceTimeSeriesEntry>();
    latest.forEach((d) => {
      const key = d.if_name || `idx-${d.if_index}`;
      const existing = ifMap.get(key);
      // Same-format UTC timestamps, so string order is time order.
      if (!existing || d.sampled_at > existing.sampled_at) ifMap.set(key, d);
    });
    return [...ifMap.values()]
      .filter((d) => !off.has(d.if_name ?? ''))
      .sort((a, b) => (b.utilization_pct || 0) - (a.utilization_pct || 0))
      .slice(0, 20);
  }, [latest, allMerged]);

  // Per-interface time-series data, top 12 by activity. The server returns
  // rows ordered by interface then time, so each series is already sorted.
  const trafficCharts = useMemo(() => {
    const series = new Map<
      number,
      { ifIndex: number; name: string; peak: number; data: InterfaceTimeSeriesEntry[] }
    >();
    tsInterfaces.forEach((d) => {
      let entry = series.get(d.if_index);
      if (!entry) {
        entry = { ifIndex: d.if_index, name: d.if_name || `idx-${d.if_index}`, peak: 0, data: [] };
        series.set(d.if_index, entry);
      }
      entry.peak = Math.max(entry.peak, (d.in_rate_bps || 0) + (d.out_rate_bps || 0));
      entry.data.push(d);
    });
    return [...series.values()].sort((a, b) => b.peak - a.peak).slice(0, 12);
  }, [tsInterfaces]);

  if (!allMerged.length && !tsInterfaces.length) {
    if (loading || choices.isLoading) return <LoadingState text="Loading interfaces…" />;
    if (choices.isError && !choices.data) return <QueryError what="the interface choices" query={choices} />;
    if (control?.ports?.size) return <PortVerdictTable ports={[...control.ports.values()]} />;
    return (
      <EmptyState compact message="No interface data available. Ensure SNMP is configured and at least one poll has
        completed." />
    );
  }

  const physicals: MergedInterface[] = [];
  const vlans: MergedInterface[] = [];
  const portChannels: MergedInterface[] = [];
  const tunnels: MergedInterface[] = [];
  const other: MergedInterface[] = [];

  sorting.rows.forEach((i) => {
    if (isVlan(i.name)) vlans.push(i);
    else if (isPortChannel(i.name)) portChannels.push(i);
    else if (isTunnel(i.name)) tunnels.push(i);
    else if (isLoopback(i.name) || isMgmt(i.name)) other.push(i);
    else physicals.push(i);
  });

  // Critical names without a row in a table that has the critical column.
  const missing = control
    ? missingCritical(critical.query.data, criticalTableNames(allMerged))
    : [];
  // Badges describe the whole device, not the rows the search left.
  const counts = statusCounts(allMerged.filter((i) => !i.off), control ? control.sources : null);
  const unreported = allMerged.filter((i) => i.choice?.monitored === null && i.off).length;
  const leftOut = allMerged.filter((i) => i.off).length - unreported;
  const { up: upCount, down: downCount, adminDown: adminDownCount, criticalDown } = counts;

  return (
    <div className="stack">
      <div
        style={{
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center',
          flexWrap: 'wrap',
          gap: 'var(--space-2)',
        }}
      >
        <h4 style={{ margin: 0 }}>
          {merged.length === allMerged.length ? `${merged.length} Interfaces` : `${merged.length} of ${allMerged.length} Interfaces`}
        </h4>
        <div style={{ display: 'flex', gap: '0.5rem', fontSize: '0.85rem', flexWrap: 'wrap' }}>
          <span className="badge badge-success">{upCount} Up</span>
          {downCount > 0 && <span className="badge badge-danger">{downCount} Down</span>}
          {adminDownCount > 0 && (
            <span className="badge badge-secondary">{adminDownCount} Admin Down</span>
          )}
          {criticalDown > 0 && (
            <span className="badge badge-danger">{criticalDown} Critical Down</span>
          )}
          {leftOut > 0 && <span className="badge badge-secondary">{leftOut} Left out</span>}
          {unreported > 0 && <span className="badge badge-secondary">{unreported} Not reported</span>}
          <span style={{ color: 'var(--text-light)' }}>|</span>
          <span style={{ color: 'var(--text-light)' }}>{physicals.length} Physical</span>
          {portChannels.length > 0 && (
            <span style={{ color: 'var(--text-light)' }}>
              {portChannels.length} Port-Channel
            </span>
          )}
          <span style={{ color: 'var(--text-light)' }}>{vlans.length} VLAN</span>
          {tunnels.length > 0 && (
            <span style={{ color: 'var(--text-light)' }}>{tunnels.length} Tunnel</span>
          )}
          {other.length > 0 && (
            <span style={{ color: 'var(--text-light)' }}>{other.length} Other</span>
          )}
        </div>
      </div>

      <input
        type="search"
        className="form-control"
        style={{ maxWidth: 360 }}
        value={query}
        onChange={(e) => setQuery(e.target.value)}
        placeholder="Search interfaces: name, description, status…"
        aria-label="Search interfaces"
      />
      {query.trim() && merged.length === 0 && (
        <p className="text-muted" role="status" style={{ margin: 0 }}>
          No interface matches &quot;{query.trim()}&quot;.
        </p>
      )}

      {hostId != null && critical.query.isError && !critical.query.data && (
        <QueryError what="critical interfaces" query={critical.query} />
      )}
      {control && !control.canWrite && (
        <p className="text-muted" style={{ margin: 0, fontSize: '0.85rem' }}>{CRITICAL_READ_ONLY_REASON}</p>
      )}
      {control && missing.length > 0 && <MissingCritical items={missing} control={control} />}
      {choices.isError && !choices.data && <QueryError what="the interface choices" query={choices} />}
      {polling && (
        <p className="text-muted" style={{ margin: 0, fontSize: '0.85rem' }}>
          An interface left out is not polled for traffic, errors, history or alerts. Under Polling, &quot;By
          rules&quot; follows the types and name pattern in Settings &gt; Monitoring, and a bandwidth (Mbit/s) replaces
          the speed for utilization.{polling.mute && ' Mute sets "Never"; Unmute goes back to "By rules".'} Changes
          apply from the next poll.
        </p>
      )}

      {polling?.mute && <MuteBar mute={polling.mute} shown={merged.flatMap((i) => (i.choice ? [i.choice.name] : []))} />}

      {averageNote && (
        <p className="text-muted" role="note" style={{ margin: 0, fontSize: '0.85rem' }}>
          In, Out and Util are each interface&apos;s last {averageNote} average in this time range, not current rates.
          Status is from the latest poll.
        </p>
      )}

      {summaryData.length > 0 && (
        <div className="card-inset">
          <h4 style={{ margin: '0 0 var(--space-2)', fontSize: '0.95rem' }}>
            Top Interfaces by Utilization (%)
          </h4>
          <BarChart
            horizontal
            categories={summaryData.map((d) => d.if_name || `idx-${d.if_index}`)}
            values={summaryData.map((d) => Math.round((d.utilization_pct || 0) * 10) / 10)}
            valueFormatter={formatPercent}
            height={summaryData.length * SUMMARY_BAR_HEIGHT + 40}
          />
        </div>
      )}

      <div
        style={{
          display: 'grid',
          gridTemplateColumns: `repeat(auto-fit, minmax(min(100%, ${WIDE_TABLE_MIN}px), 1fr))`,
          gap: 'var(--space-4)',
        }}
      >
        <SectionCard title={`Physical Interfaces (${physicals.length})`}>
          <FullInterfaceTable polling={polling} interfaces={physicals} critical={control} links={links} sortProps={sortProps} trends={trends} trendMax={trendMax} />
        </SectionCard>
        <SectionCard title={`VLANs (${vlans.length})`}>
          <VlanTable polling={polling} interfaces={vlans} links={links} sortProps={sortProps} />
        </SectionCard>
      </div>

      {(portChannels.length || tunnels.length || other.length) > 0 && (
        <div
          style={{
            display: 'grid',
            gridTemplateColumns: `repeat(auto-fit, minmax(min(100%, ${COMPACT_TABLE_MIN}px), 1fr))`,
            gap: 'var(--space-4)',
          }}
        >
          {portChannels.length > 0 && (
            <SectionCard title={`Port-Channels (${portChannels.length})`}>
              <CompactInterfaceTable polling={polling} interfaces={portChannels} critical={control} links={links} sortProps={sortProps} trends={trends} trendMax={trendMax} />
            </SectionCard>
          )}
          {tunnels.length > 0 && (
            <SectionCard title={`Tunnels (${tunnels.length})`}>
              <CompactInterfaceTable polling={polling} interfaces={tunnels} critical={control} links={links} sortProps={sortProps} trends={trends} trendMax={trendMax} />
            </SectionCard>
          )}
          {other.length > 0 && (
            <SectionCard title={`Loopback / Management / Other (${other.length})`}>
              <CompactInterfaceTable polling={polling} interfaces={other} links={links} sortProps={sortProps} trends={trends} trendMax={trendMax} />
            </SectionCard>
          )}
        </div>
      )}

      {trafficCharts.length > 0 ? (
        <div>
          <h4 style={{ margin: '0 0 var(--space-2)' }}>Traffic Charts (Top 12 by Activity)</h4>
          <div
            style={{
              display: 'grid',
              gridTemplateColumns: 'repeat(auto-fill, minmax(min(100%, 360px), 1fr))',
              gap: 'var(--space-3)',
            }}
          >
            {trafficCharts.map(({ ifIndex, name, data }) => {
              const { series, note } = compareSeries(trafficSeries(data), { data: tsInterfaces, previous }, (before) =>
                trafficSeries(interfaceRows(before, ifIndex)),
              );
              return (
                <div key={ifIndex} className="card-inset">
                  <div
                    className="card-title"
                    style={{ fontSize: 'var(--text-base)', marginBottom: 'var(--space-2)' }}
                  >
                    {name}
                  </div>
                  <HostChart hostId={hostId} height={180} area yAxisName="bps" series={series} downloadName={`Traffic ${name}`} />
                  <ChartNote text={note} />
                </div>
              );
            })}
          </div>
        </div>
      ) : loading ? (
        <LoadingState text="Loading traffic charts…" />
      ) : (
        <p className="text-muted" style={{ margin: 0 }}>
          Traffic charts will appear after two or more polling cycles collect rate data.
        </p>
      )}
    </div>
  );
}

function StatusBadge({ status }: { status: string }) {
  if (status === 'up') return <span className="badge badge-success">Up</span>;
  if (status === 'admin_down')
    return <span className="badge badge-secondary">Admin Down</span>;
  return <span className="badge badge-danger">Down</span>;
}

/** The status, or the mark of an interface that is left out or not reported. */
function StatusCell({ row }: { row: MergedInterface }) {
  if (row.off) return <span className="badge badge-secondary">{row.off}</span>;
  return <StatusBadge status={row.status} />;
}

/** The row's polling choice; a dash for one the choices do not list. */
function PollingTd({ row, polling }: { row: MergedInterface; polling: Polling | null }) {
  if (!polling) return null;
  const choice = row.choice;
  return (
    // data-name: on a phone the name column scrolls out of view, so the style
    // sheet repeats the name above the control.
    <td className="polling-cell" data-name={choice ? row.name : undefined}>
      {choice ? (
        <div style={{ display: 'flex', alignItems: 'flex-start', gap: '0.3rem' }}>
          {polling.mute && <MuteButton choice={choice} mute={polling.mute} />}
          <div>
            <InterfacePollingCell
              key={`${choice.name}:${choice.setting_monitored}:${choice.in_bandwidth_mbps}:${choice.out_bandwidth_mbps}`}
              hostId={polling.hostId}
              row={choice}
              canWrite={polling.canWrite}
            />
          </div>
        </div>
      ) : (
        <span className="text-muted">-</span>
      )}
    </td>
  );
}

/** Whether a port counts when it is down, and why. */
function CountsCell({ verdict }: { verdict: PortDownVerdict | undefined }) {
  if (!verdict) return <span className="text-muted">-</span>;
  return (
    <span
      className={verdict.counts ? undefined : 'text-muted'}
      title={verdict.reason === 'unknown' ? NOT_CLASSIFIED_REASON : undefined}
    >
      {portDownText(verdict)}
    </span>
  );
}

/** The ports of a Meraki switch watched through its source: it has no interface table. */
function PortVerdictTable({ ports }: { ports: PortDownVerdict[] }) {
  return (
    <SectionCard title={`Switch Ports (${ports.length})`}>
      <div style={{ overflowX: 'auto' }}>
        <table className="data-table table-sm">
          <thead>
            <tr>
              <th>Port</th>
              <th>Counts when down</th>
            </tr>
          </thead>
          <tbody>
            {ports.map((p) => (
              <tr key={p.if_name}>
                <td>
                  <strong>{p.if_name}</strong>
                </td>
                <td>
                  <CountsCell verdict={p} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </SectionCard>
  );
}

function UtilBar({ pct }: { pct: number | null }) {
  if (pct == null) return <span className="text-muted">-</span>;
  const color =
    pct > 80 ? 'var(--danger)' : pct > 50 ? 'var(--warning)' : 'var(--success)';
  return (
    <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem' }}>
      <div
        style={{
          flex: 1,
          maxWidth: 80,
          height: 6,
          background: 'var(--border)',
          borderRadius: 3,
          overflow: 'hidden',
        }}
      >
        <div
          style={{
            width: `${Math.min(pct, 100)}%`,
            height: '100%',
            background: color,
            borderRadius: 3,
          }}
        />
      </div>
      <span>{pct.toFixed(1)}%</span>
    </div>
  );
}

/** What stands for a missing description: the device has none, or Plexus does not know. */
function noDescription(aliasRead: boolean | undefined): string {
  return aliasRead ? 'No description' : 'Not read';
}

/** An interface's name: a link to its row detail when the tab has them. */
function InterfaceName({
  name,
  links,
  description,
  ifType,
}: {
  name: string;
  links: RowLinks;
  /** For a table with no Description column: the row whose description goes under the name. */
  description?: { alias?: string; alias_read?: boolean };
  ifType?: number | null;
}) {
  // The interface description and type under the name.
  const text = description && (description.alias?.trim() || noDescription(description.alias_read));
  const meta = [text, typeLabel(ifType, links.typeNames)].filter(Boolean).join(' · ');
  const label = !links.linkFor ? (
    <strong>{name}</strong>
  ) : (
    <Link to={links.linkFor(name)} title={`Open the detail of ${name}`}>
      <strong>{name}</strong>
    </Link>
  );
  if (!meta) return label;
  return (
    <>
      {label}
      <div className="text-muted" style={{ fontSize: '0.8rem' }}>
        {meta}
      </div>
    </>
  );
}

const rowStyle = (links: RowLinks, name: string) =>
  links.selected === name ? { background: 'var(--bg-secondary)' } : undefined;

function SectionCard({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    // minWidth 0: a grid item defaults to its content width, so a wide table
    // would push the card past its column instead of scrolling inside it.
    <div className="card-inset" style={{ minWidth: 0 }}>
      <h4 style={{ margin: '0 0 var(--space-2)', fontSize: '0.95rem' }}>{title}</h4>
      {children}
    </div>
  );
}

function FullInterfaceTable({
  polling,
  interfaces,
  critical,
  links,
  sortProps,
  trends,
  trendMax,
}: {
  polling: Polling | null;
  interfaces: MergedInterface[];
  critical: CriticalControl | null;
  links: RowLinks;
  sortProps: TableSortProps;
  trends: Map<number, number[]>;
  trendMax: number;
}) {
  if (!interfaces.length)
    return (
      <p className="text-muted" style={{ padding: '0.5rem' }}>
        None
      </p>
    );
  return (
    <div style={{ overflowX: 'auto' }}>
      <table className="data-table table-sm">
        <thead>
          <tr>
            {polling?.mute && <th aria-label="Select" />}
            <Th col="name" sortProps={sortProps}>Name</Th>
            <Th col="alias" sortProps={sortProps}>Description</Th>
            <Th col="status" sortProps={sortProps}>Status</Th>
            {critical && <th>Critical</th>}
            {critical?.ports && <th>Counts when down</th>}
            <Th col="speed" sortProps={sortProps}>Speed</Th>
            <Th col="in" sortProps={sortProps}>In</Th>
            <Th col="out" sortProps={sortProps}>Out</Th>
            <Th col="util" sortProps={sortProps}>Util</Th>
            <th>Trend</th>
            {polling && <th>Polling</th>}
          </tr>
        </thead>
        <tbody>
          {interfaces.map((i) => (
            <tr key={`${i.if_index}:${i.name}`} aria-current={links.selected === i.name ? 'true' : undefined} style={rowStyle(links, i.name)}>
              {polling?.mute && <MuteTickTd choice={i.choice} mute={polling.mute} />}
              <td>
                <InterfaceName name={i.name} links={links} ifType={i.if_type} />
              </td>
              <td>
                {i.alias?.trim() || (
                  <span className="text-muted">{noDescription(i.alias_read)}</span>
                )}
              </td>
              <td>
                <StatusCell row={i} />
              </td>
              {critical && (
                <td>
                  <CriticalCell name={i.name} status={i.status} off={!!i.off} control={critical} />
                </td>
              )}
              {critical?.ports && (
                <td>
                  <CountsCell verdict={i.off ? undefined : critical.ports.get(i.name)} />
                </td>
              )}
              <td>{formatSpeed(i.speed_mbps)}</td>
              <td>{formatRate(i.in_rate_bps)}</td>
              <td>{formatRate(i.out_rate_bps)}</td>
              <td>
                <UtilBar pct={i.utilization_pct} />
              </td>
              <td>
                <TrendCell trend={i.off ? undefined : trends.get(i.if_index)} scale={trendMax} />
              </td>
              <PollingTd row={i} polling={polling} />
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function VlanTable({
  polling,
  interfaces,
  links,
  sortProps,
}: {
  polling: Polling | null;
  interfaces: MergedInterface[];
  links: RowLinks;
  sortProps: TableSortProps;
}) {
  if (!interfaces.length)
    return (
      <p className="text-muted" style={{ padding: '0.5rem' }}>
        No VLANs detected
      </p>
    );
  const monitored = interfaces.filter((i) => !i.off);
  const vlanUp = monitored.filter((i) => i.status === 'up').length;
  const vlanDown = monitored.length - vlanUp;
  return (
    <>
      <div
        style={{
          marginBottom: '0.5rem',
          fontSize: '0.8rem',
          display: 'flex',
          gap: '0.5rem',
        }}
      >
        <span className="badge badge-success">{vlanUp} up</span>
        {vlanDown > 0 && <span className="badge badge-danger">{vlanDown} down</span>}
      </div>
      <div style={{ overflow: 'auto', maxHeight: 400 }}>
        <table className="data-table table-sm">
          <thead>
            <tr>
              {polling?.mute && <th aria-label="Select" />}
              <Th col="name" sortProps={sortProps}>VLAN</Th>
              <Th col="status" sortProps={sortProps}>Status</Th>
              <Th col="in" sortProps={sortProps}>In</Th>
              <Th col="out" sortProps={sortProps}>Out</Th>
              {polling && <th>Polling</th>}
            </tr>
          </thead>
          <tbody>
            {interfaces.map((i) => (
              <tr key={`${i.if_index}:${i.name}`} aria-current={links.selected === i.name ? 'true' : undefined} style={rowStyle(links, i.name)}>
                {polling?.mute && <MuteTickTd choice={i.choice} mute={polling.mute} />}
                <td>
                  <InterfaceName name={i.name} links={links} description={i} ifType={i.if_type} />
                </td>
                <td>
                  <StatusCell row={i} />
                </td>
                <td style={{ fontSize: '0.78rem' }}>{formatRate(i.in_rate_bps)}</td>
                <td style={{ fontSize: '0.78rem' }}>{formatRate(i.out_rate_bps)}</td>
                <PollingTd row={i} polling={polling} />
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}

function CompactInterfaceTable({
  polling,
  interfaces,
  critical = null,
  links,
  sortProps,
  trends,
  trendMax,
}: {
  polling: Polling | null;
  interfaces: MergedInterface[];
  critical?: CriticalControl | null;
  links: RowLinks;
  sortProps: TableSortProps;
  trends: Map<number, number[]>;
  trendMax: number;
}) {
  if (!interfaces.length) return null;
  return (
    <div style={{ overflowX: 'auto' }}>
      <table className="data-table table-sm">
        <thead>
          <tr>
            {polling?.mute && <th aria-label="Select" />}
            <Th col="name" sortProps={sortProps}>Name</Th>
            <Th col="status" sortProps={sortProps}>Status</Th>
            {critical && <th>Critical</th>}
            {critical?.ports && <th>Counts when down</th>}
            <Th col="speed" sortProps={sortProps}>Speed</Th>
            <Th col="in" sortProps={sortProps}>In</Th>
            <Th col="out" sortProps={sortProps}>Out</Th>
            <th>Trend</th>
            {polling && <th>Polling</th>}
          </tr>
        </thead>
        <tbody>
          {interfaces.map((i) => (
            <tr key={`${i.if_index}:${i.name}`} aria-current={links.selected === i.name ? 'true' : undefined} style={rowStyle(links, i.name)}>
              {polling?.mute && <MuteTickTd choice={i.choice} mute={polling.mute} />}
              <td>
                <InterfaceName name={i.name} links={links} description={i} ifType={i.if_type} />
              </td>
              <td>
                <StatusCell row={i} />
                {i.lacp_members != null && (
                  <span className="text-muted" style={{ marginLeft: '0.4rem', fontSize: '0.78rem', whiteSpace: 'nowrap' }}>
                    {i.lacp_active_members ?? 0} of {i.lacp_members} members
                  </span>
                )}
              </td>
              {critical && (
                <td>
                  <CriticalCell name={i.name} status={i.status} off={!!i.off} control={critical} />
                </td>
              )}
              {critical?.ports && (
                <td>
                  <CountsCell verdict={i.off ? undefined : critical.ports.get(i.name)} />
                </td>
              )}
              <td>{formatSpeed(i.speed_mbps)}</td>
              <td>{formatRate(i.in_rate_bps)}</td>
              <td>{formatRate(i.out_rate_bps)}</td>
              <td>
                <TrendCell trend={i.off ? undefined : trends.get(i.if_index)} scale={trendMax} />
              </td>
              <PollingTd row={i} polling={polling} />
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** "Linked": an interface critical through a discovered link, with the reason it cannot be unmarked here. */
function LinkedNote({ name }: { name: string }) {
  return (
    <span className="text-muted" role="note" title={LINK_CRITICAL_REASON} aria-label={`${name}: ${LINK_CRITICAL_REASON}`}>
      Linked
    </span>
  );
}

/** Whether an interface is critical, and the control to mark or unmark it. One
 *  that is not monitored can only be unmarked. */
function CriticalCell({ name, status, off, control }: { name: string; status: string; off: boolean; control: CriticalControl }) {
  const source = control.sources.get(name);
  const badge = source && (
    <span className={`badge ${status === 'down' ? 'badge-danger' : 'badge-warning'}`}>
      {status === 'down' ? 'Critical, down' : 'Critical'}
    </span>
  );
  let action = null;
  if (source === 'link') action = <LinkedNote name={name} />;
  else if (control.canWrite && (source || !off))
    action = (
      <BusyButton
        className="btn btn-sm btn-secondary"
        busy={control.isSaving(name)}
        busyLabel="Saving…"
        disabled={control.anySaving}
        aria-label={source ? `Unmark ${name} as critical` : `Mark ${name} as critical`}
        onClick={() => control.setCritical(name, !source)}
      >
        {source ? 'Unmark' : 'Mark critical'}
      </BusyButton>
    );
  else if (!source) return <span className="text-muted">{off ? '-' : 'No'}</span>;
  return (
    <span style={{ display: 'inline-flex', alignItems: 'center', gap: '0.3rem', whiteSpace: 'nowrap' }}>
      {badge}
      {action}
    </span>
  );
}

/** Critical interfaces without a row in the tables (renamed or removed), so
 *  they can still be unmarked. */
function MissingCritical({
  items,
  control,
}: {
  items: { if_name: string; source: CriticalInterfaceSource }[];
  control: CriticalControl;
}) {
  return (
    <div className="card-inset" style={{ minWidth: 0 }}>
      <h4 style={{ margin: '0 0 var(--space-1)', fontSize: '0.95rem' }}>Other critical interfaces</h4>
      <p className="text-muted" style={{ margin: '0 0 var(--space-2)', fontSize: '0.85rem' }}>
        Not in the Physical, Port-Channel or Tunnel tables, for example renamed or removed.
      </p>
      <ul style={{ margin: 0, paddingLeft: '1.2rem', display: 'flex', flexDirection: 'column', gap: '0.3rem' }}>
        {items.map((i) => (
          <li key={i.if_name}>
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: '0.4rem', flexWrap: 'wrap' }}>
              <strong style={{ overflowWrap: 'anywhere' }}>{i.if_name}</strong>
              {i.source === 'link' ? (
                <LinkedNote name={i.if_name} />
              ) : (
                control.canWrite && (
                  <BusyButton
                    className="btn btn-sm btn-secondary"
                    busy={control.isSaving(i.if_name)}
                    busyLabel="Saving…"
                    disabled={control.anySaving}
                    aria-label={`Unmark ${i.if_name} as critical`}
                    onClick={() => control.setCritical(i.if_name, false)}
                  >
                    Unmark
                  </BusyButton>
                )
              )}
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}

/** The last row of each interface in time-ordered rows (a response without `latest`). */
/** The last row of each interface. One the latest poll no longer lists is left
 *  out: an old range still holds removed interfaces, which have no status. */
function lastPerInterface(rows: InterfaceTimeSeriesEntry[], polled: PollIfDetail[]): InterfaceTimeSeriesEntry[] {
  const known = new Set(polled.map((i) => i.if_index));
  const byIndex = new Map<number, InterfaceTimeSeriesEntry>();
  rows.forEach((d) => {
    if (!known.size || known.has(d.if_index)) byIndex.set(d.if_index, d);
  });
  return [...byIndex.values()];
}

/** "6-hour", "5-minute": the width of a bucket average; '' for raw samples. */
function bucketLabel(seconds = 0): string {
  if (!seconds) return '';
  return seconds % 3600 ? `${seconds / 60}-minute` : `${seconds / 3600}-hour`;
}

/** The interfaces of a poll: stored as JSON text or sent parsed; anything but a list reads as none. */
function polledInterfaces(poll: MonitoringPoll | null): PollIfDetail[] {
  const details = poll?.if_details;
  if (typeof details === 'string') return parseJsonArray<PollIfDetail>(details);
  return Array.isArray(details) ? details : [];
}

function mergeInterfaces(
  latest: InterfaceTimeSeriesEntry[],
  latestPoll: MonitoringPoll | null,
): MergedInterface[] {
  const ifMap = new Map<string, MergedInterface>();
  polledInterfaces(latestPoll).forEach((iface) => {
    const idx = String(iface.if_index);
    ifMap.set(idx, {
      if_index: iface.if_index,
      name: iface.name || `ifIndex-${iface.if_index}`,
      status: iface.status || 'unknown',
      speed_mbps: iface.speed_mbps || 0,
      in_octets: iface.in_octets || 0,
      out_octets: iface.out_octets || 0,
      in_rate_bps: null,
      out_rate_bps: null,
      utilization_pct: null,
      lacp_active_members: iface.lacp_active_members,
      lacp_members: iface.lacp_members,
      alias: iface.alias,
      alias_read: iface.alias_read,
      if_type: iface.if_type,
    });
  });

  const polledNames = new Set([...ifMap.values()].map((i) => i.name));
  latest.forEach((d) => {
    const idx = String(d.if_index);
    // An older sample under a former index of a polled interface: not a second interface.
    if (!ifMap.has(idx) && d.if_name && polledNames.has(d.if_name)) return;
    const existing =
      ifMap.get(idx) ||
      ({
        if_index: parseInt(idx, 10),
        name: d.if_name || `ifIndex-${idx}`,
        status: 'unknown',
        speed_mbps: d.if_speed_mbps || 0,
        in_rate_bps: null,
        out_rate_bps: null,
        utilization_pct: null,
      } as MergedInterface);
    existing.in_rate_bps = d.in_rate_bps ?? null;
    existing.out_rate_bps = d.out_rate_bps ?? null;
    existing.utilization_pct = d.utilization_pct ?? null;
    if (d.if_name) existing.name = d.if_name;
    ifMap.set(idx, existing);
  });

  return [...ifMap.values()].sort((a, b) => a.if_index - b.if_index);
}
