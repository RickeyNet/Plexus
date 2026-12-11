import { useState, useSyncExternalStore } from 'react';
import { useNavigate } from 'react-router';

import { Badge } from '@/components/Badge';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { Modal } from '@/components/Modal';
import { Pager } from '@/components/Pager';
import {
  MONITORING_PAGE_SIZE,
  useMonitoringPollHistory,
  useMonitoringPolls,
  useMonitoringSummary,
  type MonitoredBy,
  type MonitoringPoll,
} from '@/api/monitoring';
import { StatGrid, StatTile } from '@/components/StatTile';
import { formatBackendDateTime } from '@/lib/datetime';
import {
  MONITORED_BY_FILTERS,
  monitoredByLabel,
  showsPollMetrics,
  sourceStateBadge,
} from '@/lib/monitoringMode';
import { describePollInterval } from '@/lib/pollInterval';
import { polledByText } from '@/lib/remotePollers';
import { useDebouncedValue } from '@/lib/useDebouncedValue';
import { useFilterOffset } from '@/lib/useFilterOffset';
import { formatUptime, reachabilityBadge } from './helpers';
import {
  dismissPollProgress,
  getPollProgress,
  startPollNow,
  subscribePollProgress,
} from './pollNowStore';

export function DevicesTab() {
  const navigate = useNavigate();
  const [query, setQuery] = useState('');
  // The server searches hostname and IP address over the whole fleet and
  // sends one page; a new search starts again on the first page.
  const search = useDebouncedValue(query.trim());
  // Every inventory host once, also those not polled (monitoring mode source or off).
  const [monitoredBy, setMonitoredBy] = useState<MonitoredBy | ''>('');
  const [offset, setOffset] = useFilterOffset({ search, monitoredBy });
  const polls = useMonitoringPolls({ q: search, offset, all_hosts: true, monitored_by: monitoredBy || null });
  const [historyHost, setHistoryHost] = useState<{ id: number; hostname: string } | null>(null);
  const progress = useSyncExternalStore(subscribePollProgress, getPollProgress, getPollProgress);

  const rows = polls.data?.polls ?? [];
  const total = polls.data?.total ?? 0;

  function pollNow() {
    void startPollNow();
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
          onChange={(e) => setMonitoredBy(e.target.value as MonitoredBy | '')}
          style={{ width: 'auto' }}
        >
          {MONITORED_BY_FILTERS.map((f) => (
            <option key={f.value} value={f.value}>
              {f.label}
            </option>
          ))}
        </select>
        <button className="btn btn-primary" onClick={pollNow} disabled={progress.active}>
          {progress.active ? 'Polling…' : 'Poll Now'}
        </button>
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
            search || monitoredBy
              ? 'No device matches the search and filter.'
              : 'No inventory devices yet - add them in Inventory.'
          }
        />
      )}

      <div style={{ display: 'flex', flexDirection: 'column', gap: '0.5rem' }}>
        {rows.map((p) => (
          <PollRow
            key={p.host_id}
            poll={p}
            onDetail={() => navigate(`/devices/${p.host_id}`)}
            onHistory={() => setHistoryHost({ id: p.host_id, hostname: p.hostname ?? '' })}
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

      {historyHost && (
        <HostHistoryModal
          hostId={historyHost.id}
          hostname={historyHost.hostname}
          onClose={() => setHistoryHost(null)}
        />
      )}
    </div>
  );
}

function SummaryCards() {
  const { data: s } = useMonitoringSummary();
  const items = [
    { label: 'Devices', value: s?.monitored_hosts ?? '-' },
    { label: 'Avg CPU', value: s?.avg_cpu != null ? `${s.avg_cpu}%` : '-', danger: s?.avg_cpu != null && s.avg_cpu >= 80 },
    { label: 'Avg Mem', value: s?.avg_memory != null ? `${s.avg_memory}%` : '-', danger: s?.avg_memory != null && s.avg_memory >= 80 },
    { label: 'IF Up', value: s?.interfaces_up ?? '-' },
    { label: 'IF Down', value: s?.interfaces_down ?? '-', warning: (s?.interfaces_down ?? 0) > 0 },
    { label: 'VPN Up', value: s?.vpn_tunnels_up ?? '-' },
    { label: 'VPN Down', value: s?.vpn_tunnels_down ?? '-', warning: (s?.vpn_tunnels_down ?? 0) > 0 },
    { label: 'Routes', value: s?.total_routes ?? '-' },
    { label: 'Open Alerts', value: s?.open_alerts ?? '-', danger: (s?.open_alerts ?? 0) > 0 },
  ];
  return (
    <StatGrid compact minTileWidth={110}>
      {items.map((it) => (
        <StatTile
          key={it.label}
          center
          label={it.label}
          value={it.value}
          tone={it.danger ? 'danger' : it.warning ? 'warning' : undefined}
        />
      ))}
    </StatGrid>
  );
}

function PollRow({ poll, onDetail, onHistory }: { poll: MonitoringPoll; onDetail: () => void; onHistory: () => void }) {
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
  return (
    <div className="card">
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '0.5rem' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem' }}>
          <span style={{ width: 8, height: 8, borderRadius: '50%', background: `var(--${statusDot})`, display: 'inline-block' }} />
          <strong>{poll.hostname || 'Unknown'}</strong>
          <span className="text-muted" style={{ fontSize: '0.85em' }}>{poll.ip_address}</span>
          <span className="text-muted" style={{ fontSize: '0.8em' }}>{poll.device_type}</span>
          {reach && (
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
        <div style={{ display: 'flex', gap: '0.4rem' }}>
          <button className="btn btn-sm btn-secondary" onClick={onDetail}>Detail</button>
          <button className="btn btn-sm btn-secondary" onClick={onHistory}>History</button>
        </div>
      </div>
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

function HostHistoryModal({ hostId, hostname, onClose }: { hostId: number; hostname: string; onClose: () => void }) {
  const history = useMonitoringPollHistory(hostId, 50);
  return (
    <Modal isOpen onClose={onClose} title={`${hostname} - Poll History`} size="medium">
      {history.error && !history.data ? (
        <QueryError what="poll history" query={history} />
      ) : (
        history.isPending && <LoadingState />
      )}
      {history.data && (history.data.length === 0 ? (
        <EmptyState message="No history available" />
      ) : (
        <div style={{ maxHeight: 400, overflow: 'auto' }}>
          <table className="data-table table-sm">
            <thead>
              <tr>
                <th>Time</th>
                <th style={{ textAlign: 'right' }}>CPU</th>
                <th style={{ textAlign: 'right' }}>Memory</th>
                <th style={{ textAlign: 'center' }}>IF Up/Down</th>
                <th style={{ textAlign: 'center' }}>VPN Up/Down</th>
                <th style={{ textAlign: 'right' }}>Routes</th>
                <th style={{ textAlign: 'center' }}>Status</th>
              </tr>
            </thead>
            <tbody>
              {history.data.map((p, idx) => (
                <tr key={idx}>
                  <td>{formatBackendDateTime(p.polled_at)}</td>
                  <td style={{ textAlign: 'right' }}>{p.cpu_percent != null ? `${p.cpu_percent}%` : '-'}</td>
                  <td style={{ textAlign: 'right' }}>{p.memory_percent != null ? `${p.memory_percent}%` : '-'}</td>
                  <td style={{ textAlign: 'center' }}>{p.if_up_count}/{p.if_down_count}</td>
                  <td style={{ textAlign: 'center' }}>{p.vpn_tunnels_up}/{p.vpn_tunnels_down}</td>
                  <td style={{ textAlign: 'right' }}>{p.route_count}</td>
                  <td style={{ textAlign: 'center', color: p.poll_status === 'error' ? 'var(--danger)' : 'var(--success)' }}>
                    {p.poll_status === 'error' ? 'err' : 'ok'}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ))}
    </Modal>
  );
}
