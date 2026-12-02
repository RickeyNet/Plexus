import { describe, expect, it } from 'vitest';

import type { DhcpPool } from '@/api/dhcpPools';

import {
  dhcpHistoryPoints,
  dhcpLevelCounts,
  dhcpLevelTone,
  dhcpPoolLabel,
  dhcpPoolWhere,
  filterDhcpPools,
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
