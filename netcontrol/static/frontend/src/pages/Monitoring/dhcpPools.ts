import type { DhcpPool, DhcpPoolLevel, DhcpPoolSample } from '@/api/dhcpPools';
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
