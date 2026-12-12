import { describe, expect, it } from 'vitest';

import type { DhcpPool } from '@/api/dhcpPools';

import {
  dhcpHistoryPoints,
  dhcpLevelCounts,
  dhcpLevelTone,
  dhcpPoolLabel,
  dhcpPoolReason,
  dhcpPoolWhere,
  filterDhcpPools,
  parseDhcpLevel,
  parsePoolId,
} from './dhcpPools';

function pool(overrides: Partial<DhcpPool>): DhcpPool {
  return {
    id: 1,
    source: 'cisco_ios',
    source_label: 'Cisco IOS',
    host_id: 1,
    hostname: 'branch-rtr-1',
    dhcp_server_id: null,
    device_name: 'branch-rtr-1',
    site: '',
    pool_name: 'DATA',
    subnet: '192.0.2.0/24',
    address_range: '192.0.2.1 - 192.0.2.254',
    vlan: '',
    size: 244,
    used: 230,
    free: 14,
    utilization_pct: 94.3,
    level: 'warning',
    level_since: null,
    first_seen_at: null,
    last_seen_at: null,
    ...overrides,
  };
}

describe('dhcpPools', () => {
  it('maps levels to tones', () => {
    expect(dhcpLevelTone('critical')).toBe('danger');
    expect(dhcpLevelTone('warning')).toBe('warning');
    expect(dhcpLevelTone('ok')).toBe('success');
  });

  it('labels a pool by name and subnet', () => {
    expect(dhcpPoolLabel(pool({}))).toBe('DATA (192.0.2.0/24)');
    expect(dhcpPoolLabel(pool({ pool_name: '198.51.100.0/24', subnet: '198.51.100.0/24' }))).toBe('198.51.100.0/24');
    expect(dhcpPoolLabel(pool({ subnet: '' }))).toBe('DATA');
  });

  it('names where a pool is served', () => {
    expect(dhcpPoolWhere(pool({}))).toBe('branch-rtr-1');
    expect(dhcpPoolWhere(pool({ hostname: '', device_name: 'branch-mx', site: 'Branch 2' }))).toBe('branch-mx · Branch 2');
    expect(dhcpPoolWhere(pool({ hostname: '', device_name: '', site: 'Branch 2' }))).toBe('Branch 2');
  });

  it('filters by text and level and counts levels', () => {
    const pools = [
      pool({ id: 1 }),
      pool({ id: 2, pool_name: 'GUEST', subnet: '203.0.113.0/24', level: 'ok', vlan: '30' }),
      pool({ id: 3, hostname: '', device_name: 'dhcp-core', source_label: 'Kea', level: 'critical' }),
    ];
    expect(filterDhcpPools(pools, '', '').map((p) => p.id)).toEqual([1, 2, 3]);
    expect(filterDhcpPools(pools, '203.0.113', '').map((p) => p.id)).toEqual([2]);
    expect(filterDhcpPools(pools, 'kea', '').map((p) => p.id)).toEqual([3]);
    expect(filterDhcpPools(pools, '', 'critical').map((p) => p.id)).toEqual([3]);
    expect(dhcpLevelCounts(pools)).toEqual({ ok: 1, warning: 1, critical: 1 });
  });

  it('turns samples into chart points', () => {
    expect(dhcpHistoryPoints([{ at: '2026-11-30T10:00:00Z', size: 100, used: 81, utilization_pct: 81 }])).toEqual([
      { time: '2026-11-30T10:00:00Z', value: 81 },
    ]);
  });
});

describe('dhcpPoolReason', () => {
  const t = { warning_pct: 80, critical_pct: 90, min_free: 5, min_size: 4 };

  it('is empty for an OK pool', () => {
    expect(dhcpPoolReason(pool({ level: 'ok' }), t)).toBe('');
  });

  it('names the threshold crossed and since when', () => {
    expect(
      dhcpPoolReason(pool({ level: 'critical', utilization_pct: 95, size: 200, free: 10, level_since: null }), t),
    ).toBe('95.0% used, at or over the critical 90%');
    expect(dhcpPoolReason(pool({ level: 'warning', utilization_pct: 82.5, size: 200, free: 35 }), t)).toContain(
      '82.5% used, at or over the warning 80%',
    );
    expect(
      dhcpPoolReason(pool({ level: 'warning', utilization_pct: 82.5, size: 200, free: 35, level_since: '2026-12-01 10:00:00' }), t),
    ).toMatch(/ since /);
  });

  it('names the free-address minimum when that raised it', () => {
    expect(dhcpPoolReason(pool({ level: 'critical', utilization_pct: 70, size: 10, free: 3 }), t)).toBe(
      '3 free, under the minimum of 5 free',
    );
  });

  it('says a pool is held at its level by the hysteresis', () => {
    expect(dhcpPoolReason(pool({ level: 'warning', utilization_pct: 78, size: 200, free: 44 }), t)).toBe(
      '78.0% used, held at warning until it falls well under 80%',
    );
  });

  it('says a full pool is under the minimum size', () => {
    expect(dhcpPoolReason(pool({ level: 'warning', utilization_pct: 100, size: 2, free: 0 }), t)).toContain(
      'under the 4-address minimum size',
    );
  });
});

describe('pool links', () => {
  it('parses a pool id and a level from the URL', () => {
    expect(parsePoolId('12')).toBe(12);
    expect(parsePoolId('x')).toBeNull();
    expect(parseDhcpLevel('critical')).toBe('critical');
    expect(parseDhcpLevel('bad')).toBeNull();
  });
});
