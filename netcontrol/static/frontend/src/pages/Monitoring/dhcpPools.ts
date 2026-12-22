import type { DhcpPool, DhcpPoolLevel, DhcpPoolSample, DhcpPoolThresholds } from '@/api/dhcpPools';
import { formatBackendDateTime } from '@/lib/datetime';
import type { TimeSeriesPoint } from '@/lib/echart';
import type { Tone } from '@/lib/severity';

export const DHCP_LEVEL_LABELS: Record<DhcpPoolLevel, string> = {
  ok: 'OK',
  warning: 'Warning',
  critical: 'Critical',
};

/** The badge tone of a pool's alert level. */
export function dhcpLevelTone(level: string): Exclude<Tone, 'neutral'> {
  if (level === 'critical') return 'danger';
  if (level === 'warning') return 'warning';
  return 'success';
}

/** The pool's name, with its subnet when the name is not the subnet. */
export function dhcpPoolLabel(pool: Pick<DhcpPool, 'pool_name' | 'subnet'>): string {
  if (!pool.subnet || pool.subnet === pool.pool_name) return pool.pool_name || pool.subnet;
  return `${pool.pool_name} (${pool.subnet})`;
}

/** Where the pool is served: the inventory host, else the device or server, and its site. */
export function dhcpPoolWhere(pool: Pick<DhcpPool, 'hostname' | 'device_name' | 'site'>): string {
  const device = pool.hostname || pool.device_name;
  if (pool.site && pool.site !== device) return device ? `${device} · ${pool.site}` : pool.site;
  return device;
}

/**
 * Why a pool is at its level (monitoring-ux rule 2), empty for an OK pool:
 * what was measured against which threshold, and since when. A pool held at
 * a level by the hysteresis, or under the minimum size, says so.
 */
export function dhcpPoolReason(
  pool: Pick<DhcpPool, 'level' | 'utilization_pct' | 'free' | 'size' | 'level_since'>,
  thresholds: Pick<DhcpPoolThresholds, 'warning_pct' | 'critical_pct' | 'min_free' | 'min_size'> | undefined,
): string {
  if (pool.level !== 'warning' && pool.level !== 'critical') return '';
  const pct = `${pool.utilization_pct.toFixed(1)}% used`;
  const since = pool.level_since ? ` since ${formatBackendDateTime(pool.level_since)}` : '';
  if (!thresholds) return `${pct}${since}`;
  let why: string;
  if (pool.size < Math.max(1, thresholds.min_size)) {
    why = `no free address in a pool under the ${thresholds.min_size}-address minimum size`;
  } else if (pool.level === 'critical' && pool.utilization_pct >= thresholds.critical_pct) {
    why = `${pct}, at or over the critical ${thresholds.critical_pct}%`;
  } else if (pool.level === 'critical' && thresholds.min_free > 0 && pool.free < thresholds.min_free) {
    why = `${pool.free} free, under the minimum of ${thresholds.min_free} free`;
  } else if (pool.level === 'warning' && pool.utilization_pct >= thresholds.warning_pct) {
    why = `${pct}, at or over the warning ${thresholds.warning_pct}%`;
  } else {
    // Back under the threshold but not yet past the hysteresis.
    const bar = pool.level === 'critical' ? thresholds.critical_pct : thresholds.warning_pct;
    why = `${pct}, held at ${pool.level} until it falls well under ${bar}%`;
  }
  return `${why}${since}`;
}

/** The level of a `?dhcp_level=` link, or null when it names none. */
export function parseDhcpLevel(value: string | null): DhcpPoolLevel | null {
  return value === 'ok' || value === 'warning' || value === 'critical' ? value : null;
}

/** The pool id of a `?pool=` link, or null when it is not one. */
export function parsePoolId(value: string | null): number | null {
  if (!value || !/^\d{1,12}$/.test(value)) return null;
  return Number(value);
}

/** The pools whose name, subnet, VLAN, device or site holds `text`, at `level` ('' for any). */
export function filterDhcpPools(pools: DhcpPool[], text: string, level: DhcpPoolLevel | ''): DhcpPool[] {
  const needle = text.trim().toLowerCase();
  return pools.filter((p) => {
    if (level && p.level !== level) return false;
    if (!needle) return true;
    return [p.pool_name, p.subnet, p.vlan, p.hostname, p.device_name, p.site, p.source_label].some((v) =>
      (v ?? '').toLowerCase().includes(needle),
    );
  });
}

/** How many pools are at each level. */
export function dhcpLevelCounts(pools: DhcpPool[]): Record<DhcpPoolLevel, number> {
  const counts: Record<DhcpPoolLevel, number> = { ok: 0, warning: 0, critical: 0 };
  for (const p of pools) counts[p.level in counts ? p.level : 'ok'] += 1;
  return counts;
}

/** The utilization history of a pool as a chart series. */
export function dhcpHistoryPoints(samples: DhcpPoolSample[]): TimeSeriesPoint[] {
  return samples.map((s) => ({ time: s.at, value: s.utilization_pct }));
}
