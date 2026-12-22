import { Fragment, FormEvent, type ReactNode, useEffect, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { useSearchParams } from 'react-router';

import { BusyButton } from '@/components/BusyButton';
import { useDialogs } from '@/components/DialogProvider-context';
import { Modal } from '@/components/Modal';
import { PageHelp } from '@/components/PageHelp';
import { QueryError } from '@/components/QueryError';
import { SegmentedControl } from '@/components/SegmentedControl';
import { StatGrid, StatTile } from '@/components/StatTile';
import { TabBar } from '@/components/TabBar';
import {
  MacEntry,
  MacHostRollup,
  MacMoveEvent,
  useAcknowledgeAllMacMoves,
  useAcknowledgeMacMove,
  useMacCollectionJob,
  useMacHistory,
  useMacMoveEventHistory,
  useMacMoveEvents,
  useMacMoveSummary,
  useMacSearch,
  useMacTrackingByHost,
  useMacTrackingStats,
  useStartFleetMacCollection,
  useTriggerMacCollection,
} from '@/api/networkTools';
import { useAuthStatus } from '@/api/auth';

import { ShowMoreButton } from '@/components/ShowMoreButton';
import { useShowMore } from '@/lib/useShowMore';
import { formatBackendDateTime } from '@/lib/datetime';
import { usePendingKeys } from '@/lib/usePendingKeys';
import { canWriteFeature } from '@/lib/tabGating';
import { MAC_PARAM, MAC_VIEW_PARAM } from '@/lib/endpointPaths';

import { FreePorts } from './FreePorts';
import { MacWatchList } from './MacWatchList';
import { NewAddressRules } from './NewAddressRules';


type Tab = 'search' | 'moves' | 'watch' | 'new' | 'ports' | 'hosts';

const TABS: { key: Tab; label: string }[] = [
  { key: 'search', label: 'Search' },
  { key: 'moves', label: 'Moves' },
  { key: 'watch', label: 'Watch List' },
  { key: 'new', label: 'New Addresses' },
  { key: 'ports', label: 'Free Ports' },
  { key: 'hosts', label: 'By Host' },
];

export function MacTracking() {
  // An alert about an address opens its search (`?mac=`) or a tab (`?view=`).
  const [params] = useSearchParams();
  const linkedMac = params.get(MAC_PARAM) ?? '';
  const linkedTab = TABS.find((t) => t.key === params.get(MAC_VIEW_PARAM))?.key ?? 'search';
  const [tab, setTab] = useState<Tab>(linkedTab);
  const [fleetJobId, setFleetJobId] = useState<string | null>(null);
  const startFleet = useStartFleetMacCollection();
  const fleetJob = useMacCollectionJob(fleetJobId);
  const qc = useQueryClient();
  // Collecting logs in to switches with the service credential, so
  // POST /api/mac-tracking/collect (fleet and per host) needs inventory.write.
  const canCollect = canWriteFeature('inventory', useAuthStatus().data);

  const jobStatus = fleetJob.data?.status;
  const isCollecting = startFleet.isPending || jobStatus === 'running';
  const result = jobStatus && jobStatus !== 'running' ? fleetJob.data?.result : null;

  // Newly-collected entries should appear on the next search once the
  // background job finishes.
  useEffect(() => {
    if (jobStatus && jobStatus !== 'running') {
      qc.invalidateQueries({ queryKey: ['mac-tracking'] });
    }
  }, [jobStatus, qc]);

  return (
    <>
      {/* Rendered inside Network Tools, which owns the page header. */}
      {canCollect && (
        <div className="toolbar" style={{ justifyContent: 'flex-end' }}>
          <button
            type="button"
            className="btn btn-primary"
            onClick={() =>
              startFleet.mutate(undefined, {
                onSuccess: (d) => setFleetJobId(d.job_id),
              })
            }
            disabled={isCollecting}
          >
            {isCollecting ? 'Collecting…' : 'Collect Now'}
          </button>
        </div>
      )}

      <PageHelp
        guide="Network-Tools"
        pageKey="mac-tracking"
        title="MAC & ARP Table Tracking"
        text="Search and browse MAC address and ARP tables collected from network devices, including the clients of Meraki devices (refreshed by each Meraki collection on the Topology page). Track where hosts are connected and trace MAC-to-IP mappings across the network. The Moves tab records every time a MAC relocates (switch, port, VLAN or IP binding change) so you can review and acknowledge them like config drift. Watch List alerts when a chosen address appears or moves, New Addresses alerts on an address never seen before, and Free Ports lists the unused ports of each switch."
      />

      {/* Status cards, the view tabs and the tab body share one vertical rhythm. */}
      <div className="stack">
        {jobStatus === 'running' && (
          <div className="glass-card card">
            <span className="badge">
              Collecting… {fleetJob.data?.progress.hosts_done ?? 0}/
              {fleetJob.data?.progress.hosts_total ?? '?'} hosts walked
              {' · '}
              {fleetJob.data?.progress.macs_found ?? 0} MACs,{' '}
              {fleetJob.data?.progress.arps_found ?? 0} ARPs so far
            </span>
          </div>
        )}
        {result && (
          <div
            className="glass-card card"
            style={{
              borderColor: result.errors?.length
                ? 'var(--warning)'
                : 'var(--success)',
            }}
          >
            <span
              className={`badge ${
                result.errors?.length ? 'badge-warning' : 'badge-success'
              }`}
            >
              Collected {result.macs_found} MACs, {result.arps_found} ARPs from{' '}
              {result.hosts_collected} host(s)
            </span>
            {!!result.errors?.length && (
              <details style={{ marginTop: '0.5rem' }}>
                <summary style={{ cursor: 'pointer', fontSize: '0.85em' }}>
                  {result.errors.length} diagnostic
                  {result.errors.length === 1 ? '' : 's'} — some hosts
                  returned partial or no data
                </summary>
                <ul
                  style={{
                    margin: '0.35rem 0 0',
                    paddingLeft: '1.25rem',
                    fontSize: '0.85em',
                  }}
                >
                  {result.errors.map((err, idx) => (
                    <li key={idx} style={{ color: 'var(--warning)' }}>
                      {err}
                    </li>
                  ))}
                </ul>
              </details>
            )}
          </div>
        )}
        {(startFleet.isError || jobStatus === 'failed' || fleetJob.isError) && (
          <div
            className="glass-card card"
            style={{ borderColor: 'var(--danger)' }}
          >
            <strong>MAC collection failed:</strong>{' '}
            {startFleet.error?.message ??
              fleetJob.data?.error ??
              fleetJob.error?.message ??
              'Unknown error'}
          </div>
        )}

        <TabBar tabs={TABS} active={tab} onChange={setTab} size="sm" aria-label="MAC tracking views" />

        {tab === 'search' && <SearchTab key={linkedMac} canCollect={canCollect} initialQuery={linkedMac} />}
        {tab === 'moves' && <MovesTab />}
        {tab === 'watch' && <MacWatchList canWrite={canCollect} />}
        {tab === 'new' && <NewAddressRules canWrite={canCollect} />}
        {tab === 'ports' && <FreePorts />}
        {tab === 'hosts' && <HostsTab canCollect={canCollect} />}
      </div>
    </>
  );
}

function SearchTab({ canCollect, initialQuery }: { canCollect: boolean; initialQuery: string }) {
  // Two pieces of state: the live input value, and the value that's been
  // submitted for search. Only the submitted value drives the network
  // request, so partial typing doesn't spam the backend.
  const [draft, setDraft] = useState(initialQuery);
  const [submitted, setSubmitted] = useState(initialQuery);
  const [historyMac, setHistoryMac] = useState<string | null>(null);

  const search = useMacSearch(submitted);
  const stats = useMacTrackingStats();

  const submit = (e?: FormEvent) => {
    e?.preventDefault();
    const trimmed = draft.trim();
    if (!trimmed) return;
    setSubmitted(trimmed);
  };

  const clear = () => {
    setDraft('');
    setSubmitted('');
  };

  return (
    <>
      <StatGrid minTileWidth={130}>
        <SummaryCard label="Total Entries" value={stats.data?.total_entries} />
        <SummaryCard
          label="Unique MACs"
          value={stats.data?.unique_macs}
          accent="success"
        />
        <SummaryCard
          label="Switches Reporting"
          value={stats.data?.switches_reporting}
        />
        {!!stats.data?.meraki_clients && (
          <SummaryCard label="Meraki Clients" value={stats.data.meraki_clients} />
        )}
        <SummaryCard
          label="Last Collected"
          textValue={formatBackendDateTime(stats.data?.last_collected_at ?? null) || '-'}
        />
      </StatGrid>

      <form onSubmit={submit} className="toolbar">
        <input
          aria-label="Search MAC tracking"
          id="mac-tracking-search"
          className="form-input form-input-sm list-control-search"
          type="search"
          placeholder="Search by MAC (any format), IP, port, or Meraki client name…"
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          style={{ flex: '1 1 22rem' }}
        />
        <button type="submit" className="btn btn-sm btn-primary">
          Search
        </button>
        {submitted && (
          <button
            type="button"
            className="btn btn-sm btn-secondary"
            onClick={clear}
          >
            Clear
          </button>
        )}
        <span
          className="badge badge-sm"
          title="Unique MAC addresses tracked across all switches and Meraki devices"
          style={{ marginLeft: 'auto' }}
        >
          {stats.data
            ? `${stats.data.unique_macs.toLocaleString()} unique MAC${stats.data.unique_macs === 1 ? '' : 's'} tracked`
            : '…'}
        </span>
      </form>

      {submitted && (
        <div style={{ fontSize: '0.8em', opacity: 0.65 }}>
          Showing matches for &ldquo;{submitted}&rdquo;. MAC formats (with or
          without <code>:</code> <code>-</code> <code>.</code>) all match.
          A missing MAC usually means the host&apos;s switch hasn&apos;t been
          polled yet{canCollect ? <> — try &ldquo;Collect Now&rdquo;</> : ''}.
        </div>
      )}

      {search.isPending && (
        <div className="skeleton" style={{ height: '200px' }} />
      )}

      {search.error && !search.data && (
        <QueryError what="MAC search results" query={search} />
      )}

      {search.data && search.data.length === 0 && (
        <div
          className="glass-card card"
          style={{ textAlign: 'center', padding: '2rem', opacity: 0.7 }}
        >
          {submitted ? (
            <>No results found for &ldquo;{submitted}&rdquo;</>
          ) : (
            <>
              No MAC/ARP entries collected yet.{' '}
              {canCollect
                ? <>Click &ldquo;Collect Now&rdquo; to gather them from your SNMP-enabled devices. </>
                : 'A user who may change the inventory gathers them from SNMP-enabled devices with Collect Now. '}
              Meraki clients are added by a Meraki collection on the Topology page.
            </>
          )}
        </div>
      )}

      {search.data && search.data.length > 0 && (
        <div className="glass-card card" style={{ overflowX: 'auto' }}>
          <ResultsTable rows={search.data} onShowHistory={setHistoryMac} />
          <div style={{ marginTop: '0.5rem', fontSize: '0.85em', opacity: 0.6 }}>
            {search.data.length} result{search.data.length === 1 ? '' : 's'}
            {!submitted && ' (most recently seen)'}
          </div>
        </div>
      )}

      <Modal
        isOpen={historyMac !== null}
        onClose={() => setHistoryMac(null)}
        title={historyMac ? `MAC History - ${historyMac}` : 'MAC History'}
      >
        <MacHistoryBody macAddress={historyMac} />
      </Modal>
    </>
  );
}

function MovesTab() {
  const [statusFilter, setStatusFilter] = useState('open');
  const [hostFilter, setHostFilter] = useState<number | null>(null);
  const [logEvent, setLogEvent] = useState<number | null>(null);
  const { alert, confirm } = useDialogs();

  const summary = useMacMoveSummary();
  // Two queries: `events` is what we display (status + switch filtered).
  // `allForOptions` is status-filtered only - it feeds the switch dropdown so
  // the available switches don't disappear when one is selected.
  const events = useMacMoveEvents(statusFilter, 500, hostFilter);
  const allForOptions = useMacMoveEvents(statusFilter, 500);
  const ack = useAcknowledgeMacMove();
  const ackAll = useAcknowledgeAllMacMoves();
  const acking = usePendingKeys<number>();

  const ackOne = (id: number) =>
    acking.run(id, async () => {
      try {
        await ack.mutateAsync(id);
      } catch (e) {
        void alert({ message: (e as Error).message, variant: 'error' });
      }
    });

  const handleAckAll = async () => {
    const count = summary.data?.open ?? 0;
    const ok = await confirm({
      title: 'Acknowledge all MAC moves',
      message: `Acknowledge all ${count} open MAC move event${count === 1 ? '' : 's'}, on every switch?`,
      confirmLabel: 'Acknowledge all',
      confirmVariant: 'primary',
    });
    if (!ok) return;
    ackAll.mutate(undefined, {
      onError: (e) => { void alert({ message: (e as Error).message, variant: 'error' }); },
    });
  };

  // Build a stable, de-duplicated switch list from every host that appears on
  // either side of a move. A move is between two switches, so both count.
  const switchOptions = (() => {
    const byId = new Map<number, string>();
    for (const e of allForOptions.data ?? []) {
      if (e.from_host_id != null)
        byId.set(e.from_host_id, e.from_hostname || `host-${e.from_host_id}`);
      if (e.to_host_id != null)
        byId.set(e.to_host_id, e.to_hostname || `host-${e.to_host_id}`);
    }
    return [...byId.entries()].sort((a, b) => a[1].localeCompare(b[1]));
  })();

  return (
    <>
      <StatGrid minTileWidth={130}>
        <SummaryCard label="Open" value={summary.data?.open} accent="warning" />
        <SummaryCard
          label="Acknowledged"
          value={summary.data?.acknowledged}
          accent="success"
        />
        <SummaryCard label="Total" value={summary.data?.total} />
      </StatGrid>

      <div className="toolbar">
        <select
          aria-label="Filter by status"
          className="form-select form-select-sm"
          value={statusFilter}
          onChange={(e) => setStatusFilter(e.target.value)}
          style={{ maxWidth: '12rem' }}
        >
          <option value="all">All statuses</option>
          <option value="open">Open</option>
          <option value="acknowledged">Acknowledged</option>
        </select>
        <select
          aria-label="Filter by switch"
          className="form-select form-select-sm"
          value={hostFilter ?? ''}
          onChange={(e) =>
            setHostFilter(e.target.value ? Number(e.target.value) : null)
          }
          style={{ maxWidth: '16rem' }}
          title="Show moves where this switch is the source or destination"
        >
          <option value="">All switches</option>
          {switchOptions.map(([id, name]) => (
            <option key={id} value={id}>
              {name}
            </option>
          ))}
        </select>
        <BusyButton
          className="btn btn-sm"
          busy={ackAll.isPending}
          busyLabel="Acknowledging…"
          onClick={() => void handleAckAll()}
          disabled={!summary.data?.open}
        >
          Acknowledge all open
        </BusyButton>
      </div>

      {events.isPending && (
        <div className="skeleton" style={{ height: '200px' }} />
      )}

      {events.error && !events.data && (
        <QueryError what="move events" query={events} />
      )}

      {events.data && events.data.length === 0 && (
        <div
          className="glass-card card"
          style={{ textAlign: 'center', padding: '2rem', opacity: 0.7 }}
        >
          No MAC move events
          {statusFilter !== 'all' ? ` with status "${statusFilter}"` : ''}
          {hostFilter != null ? ' involving the selected switch' : ''}. A move
          is recorded when a MAC changes switch, port, VLAN, or IP binding.
        </div>
      )}

      {events.data && events.data.length > 0 && (
        <div className="glass-card card" style={{ overflowX: 'auto' }}>
          <MoveEventsTable
            rows={events.data}
            onAck={(id) => void ackOne(id)}
            isAcking={acking.isPending}
            onShowLog={setLogEvent}
          />
          <div style={{ marginTop: '0.5rem', fontSize: '0.85em', opacity: 0.6 }}>
            {events.data.length} event
            {events.data.length === 1 ? '' : 's'}
          </div>
        </div>
      )}

      <Modal
        isOpen={logEvent !== null}
        onClose={() => setLogEvent(null)}
        title="MAC Move Event Log"
        size="medium"
      >
        <MoveEventLogBody eventId={logEvent} />
      </Modal>
    </>
  );
}

type CollectAttempt = {
  status: 'running' | 'ok' | 'error';
  macs?: number;
  arps?: number;
  errors?: string[];
  errorMessage?: string;
  ranAt: number;
};

function HostsTab({ canCollect }: { canCollect: boolean }) {
  // Filter state: by default show only hosts that should be returning data
  // but aren't, since that's what the diagnostic is for.
  const [filter, setFilter] = useState<'silent' | 'reporting' | 'all'>('silent');
  const [attempts, setAttempts] = useState<Record<number, CollectAttempt>>({});
  const rollup = useMacTrackingByHost();
  const collect = useTriggerMacCollection();

  const runCollect = async (hostId: number) => {
    setAttempts((prev) => ({
      ...prev,
      [hostId]: { status: 'running', ranAt: Date.now() },
    }));
    try {
      const result = await collect.mutateAsync(hostId);
      setAttempts((prev) => ({
        ...prev,
        [hostId]: {
          status: 'ok',
          macs: result.macs_found,
          arps: result.arps_found,
          errors: result.errors,
          ranAt: Date.now(),
        },
      }));
    } catch (err) {
      setAttempts((prev) => ({
        ...prev,
        [hostId]: {
          status: 'error',
          errorMessage: err instanceof Error ? err.message : String(err),
          ranAt: Date.now(),
        },
      }));
    }
  };

  const rows = rollup.data ?? [];
  const reporting = rows.filter((r) => r.mac_count > 0);
  // A "silent" host is one that *should* be returning data: SNMP is configured
  // for its group, but the FDB walk produced nothing. Hosts without SNMP
  // enabled aren't broken — they're just not in scope, so they don't count.
  const silent = rows.filter((r) => r.snmp_enabled && r.mac_count === 0);
  const noSnmp = rows.filter((r) => !r.snmp_enabled);

  const visible =
    filter === 'silent' ? silent : filter === 'reporting' ? reporting : rows;

  type HostFilter = 'silent' | 'reporting' | 'all';
  // Inactive options keep their accent colour so the counts read at a glance.
  const filterLabel = (id: HostFilter, label: string, count: number, accent?: 'warning' | 'success') =>
    filter === id || !accent ? (
      `${label} (${count})`
    ) : (
      <span style={{ color: `var(--${accent})` }}>
        {label} ({count})
      </span>
    );
  const filterOptions: { key: HostFilter; label: ReactNode }[] = [
    { key: 'silent', label: filterLabel('silent', 'Silent', silent.length, 'warning') },
    { key: 'reporting', label: filterLabel('reporting', 'Reporting', reporting.length, 'success') },
    { key: 'all', label: filterLabel('all', 'All hosts', rows.length) },
  ];

  return (
    <>
      <StatGrid minTileWidth={130}>
        <SummaryCard
          label="Reporting"
          value={reporting.length}
          accent="success"
        />
        <SummaryCard
          label="Silent (SNMP on, no MACs)"
          value={silent.length}
          accent={silent.length > 0 ? 'warning' : undefined}
        />
        <SummaryCard label="SNMP disabled" value={noSnmp.length} />
        <SummaryCard label="Hosts total" value={rows.length} />
      </StatGrid>

      <div className="toolbar">
        <SegmentedControl options={filterOptions} value={filter} onChange={setFilter} aria-label="Host filter" />
        <span style={{ marginLeft: 'auto', fontSize: '0.85em', opacity: 0.7 }}>
          {visible.length} host{visible.length === 1 ? '' : 's'} shown
        </span>
      </div>

      {rollup.isPending && (
        <div className="skeleton" style={{ height: '200px' }} />
      )}

      {rollup.error && !rollup.data && (
        <QueryError what="host rollup" query={rollup} />
      )}

      {rollup.data && visible.length === 0 && (
        <div
          className="glass-card card"
          style={{ textAlign: 'center', padding: '2rem', opacity: 0.7 }}
        >
          {filter === 'silent'
            ? 'No silent hosts — every SNMP-enabled host is returning MAC entries.'
            : filter === 'reporting'
              ? `No host has returned any MAC entries yet.${canCollect ? ' Try Collect Now.' : ''}`
              : 'No hosts found.'}
        </div>
      )}

      {rollup.data && visible.length > 0 && (
        <div className="glass-card card" style={{ overflowX: 'auto' }}>
          <HostRollupTable
            rows={visible}
            attempts={attempts}
            onCollect={canCollect ? runCollect : undefined}
          />
        </div>
      )}
    </>
  );
}

function HostRollupTable({
  rows,
  attempts,
  onCollect,
}: {
  rows: MacHostRollup[];
  attempts: Record<number, CollectAttempt>;
  /** Omitted for a user who may not start a collection (no inventory.write). */
  onCollect?: (hostId: number) => void;
}) {
  return (
    <table className="data-table">
      <thead>
        <tr>
          <th>Host</th>
          <th>IP</th>
          <th>Group</th>
          <th>SNMP</th>
          <th>MAC rows</th>
          <th>Unique MACs</th>
          <th>ARP rows</th>
          <th>Last MAC seen</th>
          <th />
        </tr>
      </thead>
      <tbody>
        {rows.map((r) => {
          const isSilent = r.snmp_enabled && r.mac_count === 0;
          const attempt = attempts[r.host_id];
          const isRunning = attempt?.status === 'running';
          return (
            <Fragment key={r.host_id}>
              <tr>
                <td>
                  {r.hostname || `host-${r.host_id}`}
                  {isSilent && (
                    <span
                      className="badge badge-sm badge-warning"
                      style={{ marginLeft: '0.5rem' }}
                      title="SNMP is configured for this host but the FDB walk returned nothing. Likely causes: not an L2 bridging device, SNMP creds wrong, ACL blocking the poller, or device requires per-VLAN v3 contexts."
                    >
                      silent
                    </span>
                  )}
                </td>
                <td>{r.ip_address}</td>
                <td>{r.group_name || '-'}</td>
                <td>
                  <span
                    className={`badge badge-sm ${
                      r.snmp_enabled ? 'badge-success' : ''
                    }`}
                  >
                    {r.snmp_enabled ? 'enabled' : 'off'}
                  </span>
                </td>
                <td>{r.mac_count.toLocaleString()}</td>
                <td>{r.unique_macs.toLocaleString()}</td>
                <td>{r.arp_count.toLocaleString()}</td>
                <td style={{ fontSize: '0.85em' }}>
                  {formatBackendDateTime(r.last_mac_seen)}
                </td>
                <td style={{ whiteSpace: 'nowrap' }}>
                  {onCollect && (
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() => onCollect(r.host_id)}
                      disabled={!r.snmp_enabled || isRunning}
                      title={
                        r.snmp_enabled
                          ? 'Trigger an immediate MAC/ARP walk against this host'
                          : 'SNMP is not enabled for this host or its group'
                      }
                    >
                      {isRunning ? 'Walking…' : 'Collect'}
                    </button>
                  )}
                </td>
              </tr>
              {attempt && (
                <tr>
                  <td colSpan={9}>
                    <CollectAttemptDetail attempt={attempt} />
                  </td>
                </tr>
              )}
            </Fragment>
          );
        })}
      </tbody>
    </table>
  );
}

function CollectAttemptDetail({ attempt }: { attempt: CollectAttempt }) {
  if (attempt.status === 'running') {
    return (
      <div style={{ fontSize: '0.85em', opacity: 0.75 }}>
        Walking SNMP… (this can take several seconds per OID on a slow device)
      </div>
    );
  }
  if (attempt.status === 'error') {
    return (
      <div
        style={{
          fontSize: '0.85em',
          color: 'var(--danger)',
          padding: '0.5rem',
          border: '1px solid var(--danger)',
          borderRadius: '4px',
        }}
      >
        <strong>Request failed:</strong> {attempt.errorMessage || 'Unknown error'}
      </div>
    );
  }
  const had = (attempt.macs ?? 0) > 0 || (attempt.arps ?? 0) > 0;
  const hasErrors = !!attempt.errors?.length;
  // Result with no rows AND no error rows is the worst-case silent failure —
  // give it a distinct treatment so the user knows the walk completed but
  // produced literally nothing actionable.
  return (
    <div
      style={{
        fontSize: '0.85em',
        padding: '0.5rem',
        border: `1px solid var(--${hasErrors ? 'warning' : had ? 'success' : 'border'})`,
        borderRadius: '4px',
      }}
    >
      <div>
        <strong>Collected:</strong> {attempt.macs ?? 0} MACs,{' '}
        {attempt.arps ?? 0} ARPs
      </div>
      {hasErrors && (
        <ul style={{ margin: '0.35rem 0 0', paddingLeft: '1.25rem' }}>
          {attempt.errors!.map((err, idx) => (
            <li key={idx} style={{ color: 'var(--warning)' }}>
              {err}
            </li>
          ))}
        </ul>
      )}
      {!had && !hasErrors && (
        <div style={{ marginTop: '0.25rem', opacity: 0.7 }}>
          Walk completed but returned nothing. Device may not bridge / may not
          expose the FDB to this credential.
        </div>
      )}
    </div>
  );
}

function SummaryCard({
  label,
  value,
  textValue,
  accent,
}: {
  label: string;
  value?: number | undefined;
  textValue?: string;
  accent?: 'warning' | 'success';
}) {
  const display =
    textValue !== undefined
      ? textValue
      : value !== undefined
        ? value.toLocaleString()
        : '-';
  return <StatTile center compact={textValue !== undefined} label={label} value={display} tone={accent} />;
}

function loc(
  hostname: string | null,
  hostId: number | null,
  port: string,
  vlan: number,
  ip: string,
): string {
  const sw = hostname || (hostId != null ? `host-${hostId}` : '?');
  const parts = [`${sw}:${port || '-'}`, `vlan ${vlan}`];
  if (ip) parts.push(ip);
  return parts.join(' · ');
}

function MoveEventsTable({
  rows,
  onAck,
  isAcking,
  onShowLog,
}: {
  rows: MacMoveEvent[];
  onAck: (id: number) => void;
  isAcking: (id: number) => boolean;
  onShowLog: (id: number) => void;
}) {
  const { visible, hiddenCount, showMore } = useShowMore(rows);
  return (
    <>
    <table className="data-table">
      <thead>
        <tr>
          <th>MAC Address</th>
          <th>Changed</th>
          <th>From</th>
          <th>To</th>
          <th>Detected</th>
          <th>Status</th>
          <th />
        </tr>
      </thead>
      <tbody>
        {visible.map((r) => (
          <tr key={r.id}>
            <td>
              <code style={{ fontSize: '0.85em' }}>{r.mac_address}</code>
            </td>
            <td>
              <span className="badge badge-sm">{r.change_kind || '-'}</span>
            </td>
            <td style={{ fontSize: '0.85em' }}>
              {loc(
                r.from_hostname,
                r.from_host_id,
                r.from_port,
                r.from_vlan,
                r.from_ip,
              )}
            </td>
            <td style={{ fontSize: '0.85em' }}>
              {loc(r.to_hostname, r.to_host_id, r.to_port, r.to_vlan, r.to_ip)}
            </td>
            <td style={{ fontSize: '0.85em' }}>
              {formatBackendDateTime(r.detected_at)}
            </td>
            <td>
              <span
                className={`badge badge-sm ${
                  r.status === 'open' ? 'badge-warning' : 'badge-success'
                }`}
              >
                {r.status}
              </span>
            </td>
            <td style={{ whiteSpace: 'nowrap' }}>
              {r.status === 'open' && (
                <BusyButton
                  className="btn btn-sm"
                  busy={isAcking(r.id)}
                  onClick={() => onAck(r.id)}
                >
                  Acknowledge
                </BusyButton>
              )}{' '}
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => onShowLog(r.id)}
              >
                Log
              </button>
            </td>
          </tr>
        ))}
      </tbody>
    </table>
    <ShowMoreButton hiddenCount={hiddenCount} onClick={showMore} style={{ marginTop: '0.5rem' }} />
    </>
  );
}

function MoveEventLogBody({ eventId }: { eventId: number | null }) {
  const { data, isPending, error, refetch, isFetching } = useMacMoveEventHistory(eventId, 500);

  if (error && !data)
    return <QueryError what="event log" error={error} onRetry={() => void refetch()} isRetrying={isFetching} />;
  if (isPending)
    return <div className="skeleton" style={{ height: '120px' }} />;
  if (!data || data.length === 0)
    return <p style={{ opacity: 0.7 }}>No log entries recorded yet.</p>;

  return (
    // No height cap here: the modal body is the one scroll container.
    <div className="stack stack-sm">
      {data.map((item) => (
        <div key={item.id} className="card card-sm">
          <div
            style={{
              display: 'flex',
              justifyContent: 'space-between',
              gap: '0.5rem',
              flexWrap: 'wrap',
            }}
          >
            <strong>{item.action}</strong>
            <span style={{ fontSize: '0.85em', color: 'var(--text-muted)' }}>
              {formatBackendDateTime(item.created_at) || '-'}
            </span>
          </div>
          <div
            style={{
              marginTop: '0.35rem',
              fontSize: '0.85em',
              color: 'var(--text-muted)',
            }}
          >
            Actor: {item.actor || 'system'} • Status: {item.from_status || '-'}{' '}
            → {item.to_status || '-'}
          </div>
          {item.details && (
            <div style={{ marginTop: '0.35rem', fontSize: '0.85em' }}>
              {item.details}
            </div>
          )}
        </div>
      ))}
    </div>
  );
}

function ResultsTable({
  rows,
  onShowHistory,
}: {
  rows: MacEntry[];
  onShowHistory: (mac: string) => void;
}) {
  const { visible, hiddenCount, showMore } = useShowMore(rows);
  return (
    <>
    <table className="data-table">
      <thead>
        <tr>
          <th>MAC Address</th>
          <th>IP Address</th>
          <th>Seen On</th>
          <th>Port</th>
          <th>VLAN</th>
          <th>Type</th>
          <th>First Seen</th>
          <th>Last Seen</th>
          <th />
        </tr>
      </thead>
      <tbody>
        {visible.map((r, idx) => (
          <tr key={`${r.mac_address}-${idx}`}>
            <td>
              <code style={{ fontSize: '0.85em' }}>{r.mac_address || '-'}</code>
              {(r.description || r.manufacturer) && (
                <div style={{ fontSize: '0.8em', opacity: 0.7 }}>
                  {[r.description, r.manufacturer].filter(Boolean).join(' · ')}
                </div>
              )}
            </td>
            <td>{r.ip_address || '-'}</td>
            <td>
              {r.hostname || (r.host_id != null ? `host-${r.host_id}` : '-')}
              {r.source === 'meraki' && (
                <>
                  <span
                    className="badge badge-sm"
                    style={{ marginLeft: '0.5rem' }}
                    title={`Client reported by Meraki${r.org_name ? ` (${r.org_name})` : ''}`}
                  >
                    Meraki
                  </span>
                  {r.network_name && (
                    <div style={{ fontSize: '0.8em', opacity: 0.7 }}>{r.network_name}</div>
                  )}
                </>
              )}
            </td>
            <td>{r.port_name || (r.ssid ? `SSID ${r.ssid}` : '-')}</td>
            <td>{r.vlan || '-'}</td>
            <td>
              <span className="badge badge-sm">{r.entry_type || 'dynamic'}</span>
            </td>
            <td style={{ fontSize: '0.85em' }}>{formatBackendDateTime(r.first_seen)}</td>
            <td style={{ fontSize: '0.85em' }}>{formatBackendDateTime(r.last_seen)}</td>
            <td>
              {r.source !== 'meraki' && (
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() => onShowHistory(r.mac_address)}
                >
                  History
                </button>
              )}
            </td>
          </tr>
        ))}
      </tbody>
    </table>
    <ShowMoreButton hiddenCount={hiddenCount} onClick={showMore} style={{ marginTop: '0.5rem' }} />
    </>
  );
}

function MacHistoryBody({ macAddress }: { macAddress: string | null }) {
  const { data, isPending, error, refetch, isFetching } = useMacHistory(macAddress);

  if (error && !data) {
    return <QueryError what="MAC history" error={error} onRetry={() => void refetch()} isRetrying={isFetching} />;
  }
  if (isPending) return <div className="skeleton" style={{ height: '120px' }} />;
  if (!data || data.length === 0) {
    return <p style={{ opacity: 0.7 }}>No movement history found for this MAC.</p>;
  }

  return (
    // Only horizontal overflow is handled here; the modal body scrolls vertically.
    <div style={{ overflowX: 'auto' }}>
      <table className="data-table">
        <thead>
          <tr>
            <th>Time</th>
            <th>Switch</th>
            <th>Port</th>
            <th>VLAN</th>
            <th>IP</th>
          </tr>
        </thead>
        <tbody>
          {data.map((h, idx) => (
            <tr key={`${h.seen_at}-${idx}`}>
              <td style={{ fontSize: '0.85em' }}>{formatBackendDateTime(h.seen_at)}</td>
              <td>{h.hostname || `host-${h.host_id}`}</td>
              <td>{h.port_name || '-'}</td>
              <td>{h.vlan ?? '-'}</td>
              <td>{h.ip_address || '-'}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
