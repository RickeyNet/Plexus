import { useState, useSyncExternalStore } from 'react';
import { Link, useNavigate } from 'react-router';

import { useAuthStatus } from '@/api/auth';
import { Badge } from '@/components/Badge';
import { BusyButton } from '@/components/BusyButton';
import { useDialogs } from '@/components/DialogProvider-context';
import { DeviceLink } from '@/components/DeviceLink';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { Pager } from '@/components/Pager';
import {
  MONITORING_PAGE_SIZE,
  monitoringPollHostIds,
  monitoringPollsExportPath,
  useMonitoringPolls,
  useMonitoringSummary,
  type MonitoringMode,
  type MonitoringPoll,
} from '@/api/monitoring';
import { StatGrid, StatTile } from '@/components/StatTile';
import { clickableProps } from '@/lib/clickable';
import { formatBackendDateTime } from '@/lib/datetime';
import { countLabel, formatCount } from '@/lib/formatCount';
import { healthState, reasonLine } from '@/lib/healthReason';
import {
  MONITORED_BY_FILTERS,
  monitoredByLabel,
  showsPollMetrics,
  sourceStateBadge,
} from '@/lib/monitoringMode';
import { describePollInterval } from '@/lib/pollInterval';
import { polledByText } from '@/lib/remotePollers';
import { canWriteFeature } from '@/lib/tabGating';
import { useDebouncedValue } from '@/lib/useDebouncedValue';
import { useFilterOffsetParam } from '@/lib/useFilterOffset';
import { useParamFilter, useParamText, useSetParams } from '@/lib/useLinkedParam';
import {
  DEVICES_BY_PARAM,
  DEVICES_DOWN_PARAM,
  DEVICES_OFFSET_PARAM,
  DEVICES_PROBLEMS_PARAM,
  DEVICES_SEARCH_MAX,
  DEVICES_SEARCH_PARAM,
  DOWN_FILTER_LABELS,
  parseDownFilter,
  parseMonitoredBy,
  parseProblems,
  summaryTiles,
} from './devicesList';
import { ALERT_SOURCES, formatUptime, hostAlertsLink, reachabilityBadge } from './helpers';
import {
  dismissPollProgress,
  getPollProgress,
  startPollNow,
  subscribePollProgress,
} from './pollNowStore';
import { devicePath } from '@/lib/devicePath';
import { BulkMonitoringModeModal } from '@/pages/Inventory/BulkMonitoringModeModal';
import { KindRuleModal } from '@/pages/Monitoring/KindRuleModal';
import { canChangeKinds } from '@/pages/Monitoring/monitoringKinds';
import { CONFIGURE_BASE } from './configureTabs';
import { UndoMonitoringMenu } from './UndoMonitoringMenu';
import { useApplyMonitoringMode } from './useApplyMonitoringMode';

// Monitoring > Devices > Devices: every inventory device with its state, the
// line saying why it is flagged and its open alerts; a card opens the device
// page. Search, filters and page live in the URL (devicesList.ts), so Back
// from a device page returns to the same list.
export function DevicesTab() {
  const navigate = useNavigate();
  // The server searches hostname and IP address over the whole fleet and
  // sends one page; a new search or filter starts again on the first page.
  const [query, setQueryText] = useParamText(DEVICES_SEARCH_PARAM, DEVICES_SEARCH_MAX);
  const search = useDebouncedValue(query.trim());
  // Every inventory host once, also those not polled (monitoring mode source or off).
  const [monitoredByParam] = useParamFilter(DEVICES_BY_PARAM, parseMonitoredBy);
  const [problemsParam] = useParamFilter(DEVICES_PROBLEMS_PARAM, parseProblems);
  const [down] = useParamFilter(DEVICES_DOWN_PARAM, parseDownFilter);
  const setParams = useSetParams();
  const monitoredBy = monitoredByParam ?? '';
  const problems = problemsParam === true;
  const [offset, setOffset] = useFilterOffsetParam({ search, monitoredBy, problems, down }, DEVICES_OFFSET_PARAM);
  const polls = useMonitoringPolls({
    q: search,
    offset,
    all_hosts: true,
    monitored_by: monitoredBy || null,
    down,
    problems: problems || null,
  });
  const progress = useSyncExternalStore(subscribePollProgress, getPollProgress, getPollProgress);

  const rows = polls.data?.polls ?? [];
  const total = polls.data?.total ?? 0;
  const filtered = Boolean(search || monitoredBy || problems || down);

  /** A filter change: written to the URL with the page back at the first. */
  function setFilter(name: string, value: string | null) {
    setParams({ [name]: value, [DEVICES_OFFSET_PARAM]: null });
  }

  function setQuery(text: string) {
    setQueryText(text);
    if (offset) setParams({ [DEVICES_OFFSET_PARAM]: null });
  }

  // Write controls only for a user who may change monitoring (the server refuses the rest).
  const canWrite = canWriteFeature('monitoring', useAuthStatus().data);

  function pollNow() {
    void startPollNow();
  }

  // Setting the monitoring mode of many devices is an inventory change.
  const canSetMode = canWriteFeature('inventory', useAuthStatus().data);
  const canStopKind = canChangeKinds(useAuthStatus().data);
  const [stoppingKind, setStoppingKind] = useState(false);
  // The ticked devices (kept across pages), or `all`: every device the search
  // and filters match. A new search or filter starts over.
  const filters = JSON.stringify([search, monitoredBy, problems, down]);
  const [picked, setPicked] = useState({ filters, ids: new Set<number>(), all: false });
  const current = picked.filters === filters;
  const ticked = current ? picked.ids : new Set<number>();
  const allMatching = current && picked.all;
  const selectedCount = allMatching ? total : ticked.size;
  const pageTicked = rows.length > 0 && rows.every((p) => ticked.has(p.host_id));
  const select = (ids: Set<number>, all = false) => setPicked({ filters, ids, all });

  function toggle(ids: number[], on: boolean) {
    const next = new Set(ticked);
    for (const id of ids) {
      if (on) next.add(id);
      else next.delete(id);
    }
    select(next);
  }

  const { alert } = useDialogs();
  const applyModeChange = useApplyMonitoringMode();
  const [choosing, setChoosing] = useState<number[] | null>(null);
  const [busy, setBusy] = useState(false);

  // The devices are fixed here, so the count confirmed is what is changed.
  async function chooseMode() {
    setBusy(true);
    try {
      const ids = allMatching
        ? (await monitoringPollHostIds({ q: search, monitored_by: monitoredBy || null, down, problems })).host_ids
        : [...ticked];
      if (ids.length) setChoosing(ids);
      else void alert({ title: 'Nothing to change', message: 'No device matches the search and filter.' });
    } catch (e) {
      void alert({ message: (e as Error).message, variant: 'error' });
    } finally {
      setBusy(false);
    }
  }

  async function applyMode(ids: number[], mode: MonitoringMode | null) {
    setChoosing(null);
    setBusy(true);
    if (await applyModeChange(ids, mode)) select(new Set());
    setBusy(false);
  }

  const showProgress = progress.active || (progress.startedAt != null && (progress.completed > 0 || progress.failed || progress.title));

  return (
    <div className="stack stack-sm">
      <SummaryCards />

      <div className="toolbar">
        <input
          className="form-input"
          placeholder="Search devices…"
          aria-label="Search devices"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          maxLength={200}
          style={{ flex: 1, minWidth: 200 }}
        />
        <select
          className="form-select"
          aria-label="Monitored by"
          value={monitoredBy}
          onChange={(e) => setFilter(DEVICES_BY_PARAM, e.target.value || null)}
          style={{ width: 'auto' }}
        >
          {MONITORED_BY_FILTERS.map((f) => (
            <option key={f.value} value={f.value}>
              {f.label}
            </option>
          ))}
        </select>
        <label style={{ display: 'flex', alignItems: 'center', gap: '0.35rem', whiteSpace: 'nowrap' }}>
          <input
            type="checkbox"
            checked={problems}
            onChange={(e) => setFilter(DEVICES_PROBLEMS_PARAM, e.target.checked ? '1' : null)}
          />
          Problems only
        </label>
        {down && (
          <Badge
            tone="primary"
            pressed
            onClick={() => setFilter(DEVICES_DOWN_PARAM, null)}
            title="Clear this filter"
          >
            {DOWN_FILTER_LABELS[down]} ×
          </Badge>
        )}
        {canStopKind && (
          <button type="button" className="btn" onClick={() => setStoppingKind(true)}>
            Stop monitoring a kind…
          </button>
        )}
        {stoppingKind && <KindRuleModal onClose={() => setStoppingKind(false)} />}
        {canSetMode && <UndoMonitoringMenu />}
        <a
          className="btn"
          href={monitoringPollsExportPath({ q: search, all_hosts: true, monitored_by: monitoredBy || null, down, problems: problems || null })}
          download="devices.csv"
          title="Download every device matching the search and filters (all pages) as a CSV file"
        >
          Export CSV
        </a>
        {canWrite && (
          <button className="btn btn-primary" onClick={pollNow} disabled={progress.active}>
            {progress.active ? 'Polling…' : 'Poll Now'}
          </button>
        )}
      </div>

      {showProgress && (
        <div className="card card-sm">
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '0.5rem', gap: '0.5rem' }}>
            <strong>{progress.title}</strong>
            <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem' }}>
              <span className="text-muted" style={{ fontSize: '0.85em' }}>{progress.completed} / {progress.total}</span>
              {!progress.active && (
                <button
                  type="button"
                  className="btn btn-sm btn-ghost"
                  onClick={dismissPollProgress}
                  aria-label="Dismiss poll progress"
                  title="Dismiss"
                >
                  ×
                </button>
              )}
            </div>
          </div>
          <div style={{ background: 'var(--bg-secondary)', borderRadius: 4, height: 6, overflow: 'hidden' }}>
            <div
              style={{
                width: `${progress.total ? Math.min((progress.completed / progress.total) * 100, 100) : 0}%`,
                height: '100%',
                background: progress.failed ? 'var(--danger)' : 'var(--primary)',
                transition: 'width 0.2s',
              }}
            />
          </div>
          {progress.log.length > 0 && (
            <div style={{ marginTop: '0.5rem', maxHeight: 180, overflow: 'auto', fontSize: '0.85em', fontFamily: 'monospace' }}>
              {(progress.logDropped ?? 0) > 0 && (
                <div className="text-muted">
                  Showing the last {progress.log.length.toLocaleString()} devices; {progress.logDropped?.toLocaleString()} earlier devices are not shown.
                </div>
              )}
              {progress.log.map((l, i) => (
                <div key={i}>
                  <span style={{ color: l.ok ? 'var(--success)' : 'var(--danger)' }}>{l.ok ? '✓' : '✗'}</span>{' '}
                  {l.hostname}{l.detail ? ` - ${l.detail}` : ''}
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      {polls.error && !polls.data ? (
        <QueryError what="poll results" query={polls} />
      ) : (
        polls.isPending && <LoadingState />
      )}
      {polls.data && rows.length === 0 && (
        <EmptyState
          message={
            problems && !search && !monitoredBy && !down
              ? 'No device has a problem open.'
              : filtered
                ? 'No device matches the search and filter.'
                : 'No inventory devices yet - add them in Inventory.'
          }
        />
      )}

      {canSetMode && rows.length > 0 && (
        <div className="toolbar">
          <label style={{ display: 'flex', alignItems: 'center', gap: '0.35rem' }}>
            <input
              type="checkbox"
              checked={allMatching || pageTicked}
              disabled={allMatching || busy}
              onChange={(e) => toggle(rows.map((p) => p.host_id), e.target.checked)}
            />
            Select page
          </label>
          {total > rows.length && !allMatching && (
            <button type="button" className="btn btn-sm btn-ghost" onClick={() => select(new Set(), true)}>
              Select all matching ({formatCount(total)})
            </button>
          )}
          {selectedCount > 0 && (
            <>
              <span className="text-muted">
                {allMatching ? `All ${formatCount(total)} matching selected` : `${formatCount(selectedCount)} selected`}
              </span>
              <BusyButton className="btn btn-sm btn-primary" busy={busy} onClick={() => void chooseMode()}>
                Set monitoring
              </BusyButton>
              <button type="button" className="btn btn-sm btn-ghost" onClick={() => select(new Set())}>
                Clear selection
              </button>
            </>
          )}
        </div>
      )}
      {choosing && (
        <BulkMonitoringModeModal
          hostIds={choosing}
          onClose={() => setChoosing(null)}
          onChoose={(mode) => void applyMode(choosing, mode)}
        />
      )}

      <div style={{ display: 'flex', flexDirection: 'column', gap: '0.5rem' }}>
        {rows.map((p) => (
          <PollRow
            key={p.host_id}
            poll={p}
            onOpen={() => void navigate(devicePath(p.host_id))}
            selection={
              canSetMode
                ? {
                    checked: allMatching || ticked.has(p.host_id),
                    disabled: allMatching,
                    onChange: (on) => toggle([p.host_id], on),
                  }
                : null
            }
          />
        ))}
      </div>
      <Pager
        offset={offset}
        pageSize={MONITORING_PAGE_SIZE}
        total={total}
        onChange={setOffset}
        previousLabel="Previous"
        nextLabel="Next"
      />
    </div>
  );
}

// Each count opens the rows it counts (monitoring-ux rule 5): the list
// filtered here, or the open alerts.
function SummaryCards() {
  const navigate = useNavigate();
  const { data: s } = useMonitoringSummary();
  return (
    <StatGrid compact minTileWidth={110}>
      {summaryTiles(s).map((it) => {
        const to = it.to;
        return (
          <StatTile
            key={it.label}
            center
            label={it.label}
            value={it.value}
            tone={it.tone}
            title={it.title}
            onClick={to ? () => void navigate(to) : undefined}
          />
        );
      })}
    </StatGrid>
  );
}

interface RowSelection {
  checked: boolean;
  disabled: boolean;
  onChange: (on: boolean) => void;
}

function PollRow({ poll, onOpen, selection }: { poll: MonitoringPoll; onOpen: () => void; selection: RowSelection | null }) {
  const cpuColor = poll.cpu_percent == null ? 'text-muted' : poll.cpu_percent >= 90 ? 'danger' : poll.cpu_percent >= 70 ? 'warning' : 'success';
  const memColor = poll.memory_percent == null ? 'text-muted' : poll.memory_percent >= 90 ? 'danger' : poll.memory_percent >= 70 ? 'warning' : 'success';
  const polled = showsPollMetrics(poll);
  const statusDot =
    poll.poll_status === 'error' ? 'danger' : poll.poll_status === 'ok' ? 'success' : 'text-muted';
  const sourceBadge = sourceStateBadge(poll);
  const monitoredBy = monitoredByLabel(poll);
  const cpuVal = poll.cpu_percent != null ? `${poll.cpu_percent}%` : 'N/A';
  const memVal = poll.memory_percent != null ? `${poll.memory_percent}%` : 'N/A';
  const reach = reachabilityBadge(poll);
  const interval = describePollInterval(poll.poll_interval_seconds, poll.poll_interval_source);
  const remote = polledByText(poll.poller);
  const health = poll.health;
  const state = health ? healthState(health.state) : null;
  const top = health?.top_reason ?? null;
  const more = health ? health.reason_count - (top ? 1 : 0) : 0;
  const openAlerts = health ? health.alerts_open + health.alerts_acked : 0;
  return (
    // The whole card opens the device page; the links inside open their own
    // target (stopPropagation keeps the card from opening it too).
    <div className="card card-clickable" aria-label={`Open device page of ${poll.hostname || poll.ip_address || `device ${poll.host_id}`}`} {...clickableProps(onOpen)}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '0.5rem' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', flexWrap: 'wrap' }}>
          {selection && (
            <input
              type="checkbox"
              aria-label={`Select ${poll.hostname || poll.ip_address || `device ${poll.host_id}`}`}
              checked={selection.checked}
              disabled={selection.disabled}
              onClick={(e) => e.stopPropagation()}
              onChange={(e) => selection.onChange(e.target.checked)}
            />
          )}
          <span style={{ width: 8, height: 8, borderRadius: '50%', background: `var(--${statusDot})`, display: 'inline-block' }} />
          <strong onClick={(e) => e.stopPropagation()}>
            <DeviceLink hostId={poll.host_id} name={poll.hostname} address={poll.ip_address} />
          </strong>
          <span className="text-muted" style={{ fontSize: '0.85em' }}>{poll.ip_address}</span>
          <span className="text-muted" style={{ fontSize: '0.8em' }}>{poll.device_type}</span>
          {state && <Badge tone={state.tone} size="sm">{state.label}</Badge>}
          {!state && reach && (
            <Badge
              tone={reach.tone}
              size="sm"
              title={poll.down_since ? `Down since ${formatBackendDateTime(poll.down_since)}` : undefined}
            >
              {reach.label}
            </Badge>
          )}
          {sourceBadge && (
            <Badge tone={sourceBadge.tone} size="sm" title={poll.source?.raw_status || undefined}>
              {sourceBadge.label}
            </Badge>
          )}
        </div>
        {openAlerts > 0 && (
          <Link to={hostAlertsLink(poll.host_id)} onClick={(e) => e.stopPropagation()} style={{ fontSize: '0.85em' }}>
            {countLabel(openAlerts, 'open alert', 'open alerts')}
          </Link>
        )}
      </div>
      {top && (
        <div style={{ marginTop: '0.4rem', fontSize: '0.9em' }}>
          {reasonLine(top, { sources: ALERT_SOURCES })}
          {more > 0 && <span className="text-muted">{` · ${countLabel(more, 'more reason', 'more reasons')}`}</span>}
        </div>
      )}
      {polled && (
      <div style={{ display: 'flex', gap: '1.5rem', marginTop: '0.75rem', flexWrap: 'wrap', fontSize: '0.9em' }}>
        <div><span className="text-muted">CPU:</span> <span style={{ color: `var(--${cpuColor})`, fontWeight: 600 }}>{cpuVal}</span></div>
        <div>
          <span className="text-muted">Memory:</span>{' '}
          <span style={{ color: `var(--${memColor})`, fontWeight: 600 }}>{memVal}</span>
          {poll.memory_used_mb != null && poll.memory_total_mb != null && (
            <span className="text-muted" style={{ fontSize: '0.85em' }}> ({poll.memory_used_mb}/{poll.memory_total_mb} MB)</span>
          )}
        </div>
        <div>
          <span className="text-muted">Interfaces:</span>{' '}
          <span style={{ color: 'var(--success)' }}>{poll.if_up_count} up</span>
          {poll.if_down_count > 0 && <> / <span style={{ color: 'var(--danger)' }}>{poll.if_down_count} down</span></>}
          {poll.if_admin_down > 0 && <> / <span className="text-muted">{poll.if_admin_down} admin-down</span></>}
        </div>
        <div>
          <span className="text-muted">VPN:</span>{' '}
          <span style={{ color: 'var(--success)' }}>{poll.vpn_tunnels_up} up</span>
          {poll.vpn_tunnels_down > 0 && <> / <span style={{ color: 'var(--danger)' }}>{poll.vpn_tunnels_down} down</span></>}
        </div>
        <div><span className="text-muted">Routes:</span> {poll.route_count}</div>
        <div><span className="text-muted">Uptime:</span> {formatUptime(poll.uptime_seconds)}</div>
      </div>
      )}
      <div className="text-muted" style={{ marginTop: '0.4rem', fontSize: '0.8em' }}>
        Monitored by: {monitoredBy}
        {poll.monitoring_mode_source === 'kind' && (
          // A choice for the whole kind wins over Set monitoring: it is undone there.
          <>
            {' · '}
            <Link to={`${CONFIGURE_BASE}/not-monitored`} onClick={(e) => e.stopPropagation()}>
              Off for its kind: change under Not monitored
            </Link>
          </>
        )}
        {poll.monitored_by === 'source' ? (
          poll.source && <> · Last collection: {formatBackendDateTime(poll.source.last_collected_at)}</>
        ) : poll.monitored_by === 'off' ? null : (
          <>
            {' · '}Last poll: {poll.polled_at ? formatBackendDateTime(poll.polled_at) : 'not polled yet'}
            {interval && <> · Polled {interval}</>}
          </>
        )}
        {/* "Monitored by" names the poller already; repeat it only to say it is offline, new or failed over. */}
        {remote && (poll.poller?.failover || !(poll.monitored_by === 'remote' && poll.poller?.state !== 'offline' && poll.poller?.state !== 'never')) && (
          <>
            {' · '}
            <span style={poll.poller?.state === 'offline' || poll.poller?.failover ? { color: 'var(--warning)' } : undefined}>{remote}</span>
          </>
        )}
      </div>
    </div>
  );
}
