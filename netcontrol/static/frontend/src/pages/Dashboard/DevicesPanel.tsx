import { useMemo, useState } from 'react';
import { Link } from 'react-router';

import type { DashboardGroup, DeviceHealth } from '@/api/dashboard';
import { SegmentedControl } from '@/components/SegmentedControl';
import { ShowMoreButton } from '@/components/ShowMoreButton';
import { SortableTh } from '@/components/SortableTh';
import { safeGet, safeSet } from '@/lib/appearance';
import { formatBackendDateTime, formatRelativeTime } from '@/lib/datetime';
import { useParamFilter } from '@/lib/useLinkedParam';
import { useShowMore } from '@/lib/useShowMore';
import { useTableSort } from '@/lib/useTableSort';

import {
  DEVICES_FILTER_PARAM,
  DEVICES_GROUP_PARAM,
  DEVICE_HEALTH_FILTERS,
  type DeviceHealthFilter,
  countDeviceHealthFilters,
  deviceHealthFilterOf,
  parseDeviceHealthFilter,
  parseGroupKey,
} from './dashboardLinks';
import { deviceWhy } from './deviceReason';
import {
  DEVICE_COLUMN_COMPARATORS,
  DEVICE_COLUMN_FIRST_DIR,
  HEALTH_COLORS,
  HEALTH_LABELS,
  SEVERITY_ORDER,
  type DeviceColumn,
  type HealthStatus,
  classifyDeviceHealth,
  deviceGroupKey,
  deviceRowKeys,
  deviceTieBreak,
  formatUptime,
  groupDevices,
} from './helpers';
import { DeviceLink } from '@/components/DeviceLink';
import { devicePath } from '@/lib/devicePath';

// 'critical' is the merged critical + down bucket.
type Filter = 'all' | DeviceHealthFilter;
type View = 'tiles' | 'table';

/** Tiles rendered before "Show more" (the table shows its first 200 rows). */
const DEVICE_TILES_SHOWN = 500;

/** The chosen view, remembered in this browser. */
const VIEW_STORAGE_KEY = 'plexus.dashboard.devicesView';
const VIEW_OPTIONS: { key: View; label: string; title: string }[] = [
  { key: 'tiles', label: 'Tiles', title: 'One tile per device, worst first' },
  { key: 'table', label: 'Table', title: 'One row per device, with CPU, memory, interfaces and response' },
];

function readSavedView(): View {
  return safeGet(VIEW_STORAGE_KEY) === 'table' ? 'table' : 'tiles';
}

interface Entry {
  device: DeviceHealth;
  status: HealthStatus;
}

/**
 * Every polled device, as tiles or as a sortable table. The health bucket
 * (`?devices=`) and the group (`?group=`) live in the URL, so the donut, the
 * Group Health tiles and the Needs attention rows link here filtered.
 */
export function DevicesPanel({ devices, groups }: { devices: DeviceHealth[]; groups: DashboardGroup[] }) {
  const [linkedHealth, setHealth] = useParamFilter(DEVICES_FILTER_PARAM, parseDeviceHealthFilter);
  const [linkedGroup, setGroup] = useParamFilter(DEVICES_GROUP_PARAM, parseGroupKey);
  const [view, setViewState] = useState<View>(readSavedView);
  const setView = (next: View) => {
    safeSet(VIEW_STORAGE_KEY, next);
    setViewState(next);
  };
  const filter: Filter = linkedHealth ?? 'all';

  // Every group a device can be in (Ungrouped too), so a linked group always has its option.
  const groupOptions = useMemo(() => groupDevices(groups, devices), [groups, devices]);
  // A group this list does not have (deleted, or a bad link) is ignored.
  const groupFilter = linkedGroup && groupOptions.some((g) => g.key === linkedGroup) ? linkedGroup : '';

  const inGroup = useMemo(
    () => (groupFilter ? devices.filter((d) => deviceGroupKey(d) === groupFilter) : devices),
    [devices, groupFilter],
  );
  const filtered = useMemo(
    () => (filter === 'all' ? inGroup : inGroup.filter((d) => deviceHealthFilterOf(classifyDeviceHealth(d)) === filter)),
    [inGroup, filter],
  );

  // Each chip carries its count within the selected group, so the panel needs no legend.
  const chips = useMemo<{ key: Filter; label: string }[]>(() => {
    const counts = countDeviceHealthFilters(inGroup);
    return [
      { key: 'all', label: `All ${inGroup.length}` },
      ...DEVICE_HEALTH_FILTERS.map((f) => ({ key: f.key, label: `${f.label} ${counts[f.key]}` })),
    ];
  }, [inGroup]);

  const filtersSet = filter !== 'all' || groupFilter !== '';
  const clearFilters = () => {
    setHealth(null);
    setGroup(null);
  };

  return (
    <div className="glass-card card dashboard-overview-card stack">
      <div className="toolbar">
        <h3 className="dashboard-overview-title" style={{ margin: 0 }}>
          Devices
        </h3>
        <SegmentedControl
          options={chips}
          value={filter}
          onChange={(next) => setHealth(next === 'all' ? null : next)}
          size="xs"
          aria-label="Filter by health"
        />
        <span className="toolbar-spacer" />
        <select
          className="form-select form-select-sm"
          style={{ minWidth: '160px' }}
          aria-label="Filter by group"
          value={groupFilter}
          onChange={(e) => setGroup(e.target.value || null)}
        >
          <option value="">All Groups</option>
          {groupOptions.map((g) => (
            <option key={g.key} value={g.key}>
              {g.name}
            </option>
          ))}
        </select>
        <SegmentedControl options={VIEW_OPTIONS} value={view} onChange={setView} size="xs" aria-label="View" />
      </div>

      {devices.length === 0 ? (
        <div className="empty-state">
          <p>No monitored devices yet.</p>
        </div>
      ) : filtered.length === 0 ? (
        <div className="empty-state">
          <p>No devices match these filters.</p>
          {filtersSet && (
            <button type="button" className="btn btn-sm btn-secondary" onClick={clearFilters}>
              Clear filters
            </button>
          )}
        </div>
      ) : view === 'table' ? (
        <div className="device-health-table-wrap">
          <DeviceTable devices={filtered} />
        </div>
      ) : (
        <DeviceTiles devices={filtered} />
      )}
    </div>
  );
}

function DeviceTiles({ devices }: { devices: DeviceHealth[] }) {
  // Worst first so problems jump out at the top-left of the grid.
  const sorted = useMemo<Entry[]>(
    () =>
      devices
        .map((device) => ({ device, status: classifyDeviceHealth(device) }))
        .sort((a, b) => SEVERITY_ORDER[a.status] - SEVERITY_ORDER[b.status]),
    [devices],
  );
  // A large fleet would render thousands of tiles at once: the worst first
  // and the rest on demand.
  const showMore = useShowMore(sorted, DEVICE_TILES_SHOWN);
  const keys = deviceRowKeys(showMore.visible.map((e) => e.device));
  return (
    <>
      <div className="dashboard-devices-grid">
        {showMore.visible.map((e, i) => (
          <DeviceTile key={keys[i]} device={e.device} status={e.status} />
        ))}
      </div>
      <ShowMoreButton hiddenCount={showMore.hiddenCount} onClick={showMore.showMore} style={{ marginTop: '0.5rem' }} />
    </>
  );
}

function DeviceTile({ device, status }: Entry) {
  const label = (device.hostname ?? device.ip_address ?? '?').slice(0, 2).toUpperCase();
  const tooltip = [
    device.hostname ?? device.ip_address ?? 'unknown',
    HEALTH_LABELS[status],
    // Why it is not healthy (rule 2).
    deviceWhy(device) || null,
    device.cpu_percent != null ? `CPU ${Math.round(device.cpu_percent)}%` : null,
    device.memory_percent != null ? `Mem ${Math.round(device.memory_percent)}%` : null,
  ]
    .filter(Boolean)
    .join(' · ');

  const tile = (
    <div className="dashboard-devices-tile" style={{ background: HEALTH_COLORS[status] }} title={tooltip} aria-label={tooltip}>
      <span>{label}</span>
    </div>
  );

  return device.host_id != null ? (
    <Link to={devicePath(device.host_id)} className="dashboard-devices-tile-link">
      {tile}
    </Link>
  ) : (
    tile
  );
}

function UsageBar({ pct }: { pct: number | null | undefined }) {
  if (pct == null) return <span className="text-muted">N/A</span>;
  const clamped = Math.min(Math.max(pct, 0), 100);
  const level = clamped >= 90 ? 'high' : clamped >= 70 ? 'medium' : 'low';
  return (
    <div className="usage-bar-wrap">
      <div className="usage-bar">
        <div className={`usage-bar-fill ${level}`} style={{ width: `${clamped}%` }} />
      </div>
      <span className="usage-bar-pct">{Math.round(clamped)}%</span>
    </div>
  );
}

const COLUMNS: { key: DeviceColumn; label: string; title?: string }[] = [
  { key: 'status', label: 'Status' },
  { key: 'hostname', label: 'Hostname' },
  { key: 'ip', label: 'IP Address' },
  { key: 'group', label: 'Group' },
  { key: 'model', label: 'Model' },
  { key: 'cpu', label: 'CPU' },
  { key: 'memory', label: 'Memory' },
  { key: 'interfaces', label: 'Interfaces', title: 'Sorts by interfaces down' },
  { key: 'response', label: 'Response' },
  { key: 'uptime', label: 'Uptime' },
  { key: 'polled', label: 'Last Poll' },
];

const SORT_OPTIONS = { firstDir: DEVICE_COLUMN_FIRST_DIR, tieBreak: deviceTieBreak };

function DeviceTable({ devices }: { devices: DeviceHealth[] }) {
  const { rows, sort, toggle } = useTableSort<DeviceHealth, DeviceColumn>(
    devices,
    DEVICE_COLUMN_COMPARATORS,
    { key: 'status', dir: 'asc' },
    SORT_OPTIONS,
  );
  // A large fleet would render thousands of rows at once: the first 200 in
  // the chosen order, the rest on demand.
  const showMore = useShowMore(rows);
  const rowKeys = deviceRowKeys(showMore.visible);

  return (
    <>
      <table className="data-table table-sticky">
        <thead>
          <tr>
            {COLUMNS.map((c) => (
              <SortableTh key={c.key} sortKey={c.key} sort={sort} onSort={toggle} title={c.title}>
                {c.label}
              </SortableTh>
            ))}
          </tr>
        </thead>
        <tbody>
          {showMore.visible.map((d, i) => {
            const health = classifyDeviceHealth(d);
            const statusClass = health === 'healthy' ? 'up' : health;
            const name = d.hostname ?? d.ip_address ?? '-';
            const why = deviceWhy(d);
            return (
              <tr key={rowKeys[i]}>
                <td>
                  <div className={`device-health-status status-${statusClass}`}>
                    <span className={`status-dot ${statusClass}`} />
                    {HEALTH_LABELS[health]}
                  </div>
                </td>
                <td>
                  <strong><DeviceLink hostId={d.host_id}>{name}</DeviceLink></strong>
                  {why && <div className="text-muted dashboard-device-why">{why}</div>}
                </td>
                <td>{d.ip_address ?? '-'}</td>
                <td>{d.group_name ?? '-'}</td>
                <td>{d.model ?? d.device_type ?? '-'}</td>
                <td>
                  <UsageBar pct={d.cpu_percent} />
                </td>
                <td>
                  <UsageBar pct={d.memory_percent} />
                </td>
                <td>
                  {d.if_up_count != null ? (
                    <>
                      <span style={{ color: 'var(--success)' }}>{d.if_up_count}▲</span>
                      {' / '}
                      <span style={{ color: 'var(--danger)' }}>{d.if_down_count ?? 0}▼</span>
                    </>
                  ) : (
                    '-'
                  )}
                </td>
                <td>{d.response_time_ms != null ? `${Math.round(d.response_time_ms)}ms` : '-'}</td>
                <td>{formatUptime(d.uptime_seconds)}</td>
                <td title={d.polled_at ? formatBackendDateTime(d.polled_at) : undefined}>
                  {formatRelativeTime(d.polled_at)}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
      <ShowMoreButton hiddenCount={showMore.hiddenCount} onClick={showMore.showMore} style={{ marginTop: '0.5rem' }} />
    </>
  );
}
