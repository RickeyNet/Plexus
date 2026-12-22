import { describe, expect, it } from 'vitest';

import { ipamExportUrl, ipamHistoryPath, ipamSubnetDetailPath, ipamUtilizationPath } from './ipam';

describe('ipamSubnetDetailPath', () => {
  it('always sends the VRF, empty for the global table', () => {
    expect(ipamSubnetDetailPath('192.0.2.0/24', '')).toBe('/ipam/subnets/192.0.2.0%2F24?vrf=');
    expect(ipamSubnetDetailPath('2001:db8::/64', 'blue')).toBe('/ipam/subnets/2001%3Adb8%3A%3A%2F64?vrf=blue');
  });

  it('carries the inventory group and a cloud filter', () => {
    expect(ipamSubnetDetailPath('192.0.2.0/24', 'blue', 7, false)).toBe(
      '/ipam/subnets/192.0.2.0%2F24?vrf=blue&group_id=7&include_cloud=false',
    );
  });
});

describe('ipamHistoryPath', () => {
  it('always sends the VRF, empty for none', () => {
    expect(ipamHistoryPath('192.0.2.20', '')).toBe('/ipam/history/192.0.2.20?vrf=');
    expect(ipamHistoryPath('192.0.2.20', 'blue')).toBe('/ipam/history/192.0.2.20?vrf=blue');
  });

  it('asks who held it at a time', () => {
    expect(ipamHistoryPath('2001:db8::1', '', '2026-07-07T12:00:00.000Z')).toBe(
      '/ipam/history/2001%3Adb8%3A%3A1/at?when=2026-07-07T12%3A00%3A00.000Z&vrf=',
    );
  });
});

describe('ipamUtilizationPath', () => {
  it('reads the snapshots of one subnet and VRF, empty VRF included', () => {
    expect(ipamUtilizationPath('192.0.2.0/24', '')).toBe('/ipam/utilization?subnet=192.0.2.0%2F24&vrf=&limit=500');
    expect(ipamUtilizationPath('198.51.100.0/24', 'blue')).toBe(
      '/ipam/utilization?subnet=198.51.100.0%2F24&vrf=blue&limit=500',
    );
  });

  it('takes a snapshot of the subnet and VRF', () => {
    expect(ipamUtilizationPath('192.0.2.0/24', '', true)).toBe('/ipam/utilization/snapshot?subnet=192.0.2.0%2F24&vrf=');
  });
});

describe('ipamExportUrl', () => {
  it('asks for every subnet by default', () => {
    expect(ipamExportUrl()).toBe('/api/ipam/export');
    expect(ipamExportUrl(null, true, true)).toBe('/api/ipam/export');
  });

  it('carries the inventory group and the sources left out', () => {
    expect(ipamExportUrl(7, false, false)).toBe('/api/ipam/export?group_id=7&include_cloud=false&include_topology=false');
    expect(ipamExportUrl(null, true, false)).toBe('/api/ipam/export?include_topology=false');
    expect(ipamExportUrl(null, true, true, true)).toBe('/api/ipam/export?include_inferred=true');
  });

  it('carries the source picked', () => {
    expect(ipamExportUrl(null, true, true, false, 'Meraki')).toBe('/api/ipam/export?used_by=Meraki');
    expect(ipamExportUrl(null, true, false, false, 'On-prem', true)).toBe(
      '/api/ipam/export?include_topology=false&used_by=On-prem&used_by_only=true',
    );
  });
});
