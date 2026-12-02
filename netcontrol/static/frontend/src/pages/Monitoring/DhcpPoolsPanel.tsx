import { useId, useMemo, useState } from 'react';

import { type DhcpPool, type DhcpPoolLevel, useDhcpPoolHistory, useDhcpPools } from '@/api/dhcpPools';
import { Badge } from '@/components/Badge';
import { DataTable } from '@/components/DataTable';
import { EmptyState } from '@/components/EmptyState';
import { LoadingState } from '@/components/LoadingState';
import { ProgressBar } from '@/components/ProgressBar';
import { QueryError } from '@/components/QueryError';
import { clickableProps } from '@/lib/clickable';
import { formatBackendDateTime } from '@/lib/datetime';
import { TimeSeriesChart } from '@/lib/echart';

import {
  DHCP_LEVEL_LABELS,
  dhcpHistoryPoints,
  dhcpLevelCounts,
  dhcpLevelTone,
  dhcpPoolLabel,
  dhcpPoolWhere,
  filterDhcpPools,
} from './dhcpPools';

const HISTORY_RANGES = [
  { hours: 24, label: '24 hours' },
  { hours: 168, label: '7 days' },
  { hours: 720, label: '30 days' },
];

/**
 * The DHCP pools, most used first, each with its level; a selected pool's
 * utilization history below. `hostId`: only that inventory host's pools (the
 * device page), rendering nothing when it has none.
 */
export function DhcpPoolsPanel({ hostId = null }: { hostId?: number | null }) {
  const fid = useId();
  const query = useDhcpPools(hostId);
  const [text, setText] = useState('');
  const [level, setLevel] = useState<DhcpPoolLevel | ''>('');
  const [selected, setSelected] = useState<number | null>(null);
  const pools = useMemo(() => query.data?.pools ?? [], [query.data]);
  const shown = useMemo(() => filterDhcpPools(pools, text, level), [pools, text, level]);
  const counts = useMemo(() => dhcpLevelCounts(pools), [pools]);
  const onDevice = hostId != null;

  if (onDevice && (!query.data || pools.length === 0)) return null;
  const thresholds = query.data?.thresholds;
  const current = pools.find((p) => p.id === selected) ?? null;

  return (
    <div className="card">
      <div style={{ fontWeight: 600 }}>DHCP Pools</div>
      <div className="text-muted" style={{ fontSize: 'var(--text-sm)', marginBottom: 'var(--space-2)' }}>
        {thresholds
          ? `Warning at ${thresholds.warning_pct}%, critical at ${thresholds.critical_pct}%` +
            (thresholds.min_free > 0 ? ` or under ${thresholds.min_free} free addresses` : '') +
            '. Select a pool for its history.'
          : 'Pool size and use from Cisco IOS DHCP servers, Meraki appliances and IPAM DHCP servers.'}
      </div>

      {!onDevice && (
        <div className="toolbar">
          <label className="text-muted" htmlFor={`${fid}-search`}>Search:</label>
          <input
            id={`${fid}-search`}
            className="form-input"
            type="search"
            value={text}
            placeholder="Pool, subnet, device"
            onChange={(e) => setText(e.target.value)}
          />
          <label className="text-muted" htmlFor={`${fid}-level`}>Level:</label>
          <select
            id={`${fid}-level`}
            className="form-select"
            value={level}
            onChange={(e) => setLevel(e.target.value as DhcpPoolLevel | '')}
          >
            <option value="">All ({pools.length})</option>
            <option value="critical">Critical ({counts.critical})</option>
            <option value="warning">Warning ({counts.warning})</option>
            <option value="ok">OK ({counts.ok})</option>
          </select>
        </div>
      )}

      {query.error && !query.data ? (
        <QueryError what="DHCP pools" query={query} />
      ) : query.isPending ? (
        <LoadingState />
      ) : pools.length === 0 ? (
        <EmptyState
          compact
          message="No DHCP pools yet"
          description="Pools appear after a poll of a Cisco IOS / IOS XE DHCP server, a Meraki collection or an IPAM DHCP server sync."
        />
      ) : shown.length === 0 ? (
        <EmptyState compact message="No pool matches the filter." />
      ) : (
        <DataTable compact aria-label="DHCP pools" maxHeight={480} stickyHeader>
          <thead>
            <tr>
              <th>Pool</th>
              {!onDevice && <th>Device</th>}
              <th>Source</th>
              <th>VLAN</th>
              <th style={{ textAlign: 'right' }}>Used / Size</th>
              <th style={{ textAlign: 'right' }}>Free</th>
              <th style={{ minWidth: '8rem' }}>Utilization</th>
              <th>Level</th>
              <th>Last Read</th>
            </tr>
          </thead>
          <tbody>
            {shown.map((p) => (
              <PoolRow
                key={p.id}
                pool={p}
                onDevice={onDevice}
                selected={p.id === selected}
                onSelect={() => setSelected(p.id === selected ? null : p.id)}
              />
            ))}
          </tbody>
        </DataTable>
      )}

      {current && <PoolHistory pool={current} warning={thresholds?.warning_pct} />}
    </div>
  );
}

function PoolRow({
  pool,
  onDevice,
  selected,
  onSelect,
}: {
  pool: DhcpPool;
  onDevice: boolean;
  selected: boolean;
  onSelect: () => void;
}) {
  const tone = dhcpLevelTone(pool.level);
  return (
    <tr
      {...clickableProps(onSelect, { role: null })}
      aria-selected={selected}
      style={{ cursor: 'pointer', background: selected ? 'var(--bg-secondary)' : undefined }}
    >
      <td title={pool.address_range || undefined}>{dhcpPoolLabel(pool)}</td>
      {!onDevice && <td>{dhcpPoolWhere(pool) || '-'}</td>}
      <td>{pool.source_label}</td>
      <td>{pool.vlan || '-'}</td>
      <td style={{ textAlign: 'right' }}>
        {pool.used} / {pool.size}
      </td>
      <td style={{ textAlign: 'right' }}>{pool.free}</td>
      <td>
        <div style={{ display: 'flex', alignItems: 'center', gap: 'var(--space-2)' }}>
          <ProgressBar value={pool.utilization_pct} tone={tone} size="sm" style={{ flex: 1 }} />
          <span style={{ minWidth: '3.5rem', textAlign: 'right' }}>{pool.utilization_pct.toFixed(1)}%</span>
        </div>
      </td>
      <td>
        <Badge tone={tone} solid={pool.level === 'critical'} size="sm">
          {DHCP_LEVEL_LABELS[pool.level] ?? pool.level}
        </Badge>
      </td>
      <td>{formatBackendDateTime(pool.last_seen_at)}</td>
    </tr>
  );
}

function PoolHistory({ pool, warning }: { pool: DhcpPool; warning?: number }) {
  const fid = useId();
  const [hours, setHours] = useState(168);
  const history = useDhcpPoolHistory(pool.id, hours);
  const points = useMemo(() => dhcpHistoryPoints(history.data?.samples ?? []), [history.data]);
  const series = useMemo(() => [{ name: 'Utilization', data: points, color: 'var(--primary)' }], [points]);
  const threshold = useMemo(
    () => (warning != null ? { value: warning, label: `Warning ${warning}%` } : undefined),
    [warning],
  );

  return (
    <div className="card-inset" style={{ marginTop: 'var(--space-3)' }}>
      <div className="toolbar">
        <div style={{ fontWeight: 600 }}>
          {dhcpPoolLabel(pool)}
          {dhcpPoolWhere(pool) ? ` on ${dhcpPoolWhere(pool)}` : ''}
        </div>
        <label className="text-muted" htmlFor={`${fid}-range`}>History:</label>
        <select
          id={`${fid}-range`}
          className="form-select"
          value={hours}
          onChange={(e) => setHours(parseInt(e.target.value, 10))}
        >
          {HISTORY_RANGES.map((r) => (
            <option key={r.hours} value={r.hours}>{r.label}</option>
          ))}
        </select>
      </div>
      {history.error && !history.data ? (
        <QueryError what="pool history" query={history} />
      ) : history.isPending ? (
        <LoadingState />
      ) : points.length === 0 ? (
        <EmptyState compact message="No reads in this window." />
      ) : (
        <TimeSeriesChart series={series} unit="%" yMin={0} yMax={100} height={220} threshold={threshold} />
      )}
    </div>
  );
}
