import { describe, expect, it } from 'vitest';

import {
  driftBadgeClass,
  driftLabel,
  filterSubnetsByCustomData,
  filterSubnetsBySource,
  formatSubnetPreview,
  isCollectionFed,
  overlapsOfSubnet,
  providerLabel,
  searchSubnets,
  usedByCounts,
  validateConnectionForm,
} from './helpers';

describe('formatSubnetPreview', () => {
  it('returns "No preview" when all preview lists empty', () => {
    expect(formatSubnetPreview({ subnet: '10.0.0.0/24' })).toBe('No preview');
  });

  it('joins host / cloud / external / available previews', () => {
    const out = formatSubnetPreview({
      subnet: '10.0.0.0/24',
      hostnames_preview: ['router1', 'switch1'],
      cloud_resource_names_preview: ['vpc-prod'],
      external_source_names_preview: ['NetBox'],
      available_preview: ['10.0.0.5', '10.0.0.6'],
    });
    expect(out).toContain('Hosts: router1, switch1');
    expect(out).toContain('Cloud: vpc-prod');
    expect(out).toContain('External: NetBox');
    expect(out).toContain('Available: 10.0.0.5, 10.0.0.6');
  });

  it('includes truncation suffixes', () => {
    const out = formatSubnetPreview({
      subnet: '10.0.0.0/24',
      hostnames_preview: ['a'],
      host_preview_truncated: 5,
      cloud_resource_names_preview: ['vpc'],
      cloud_preview_truncated: 3,
    });
    expect(out).toContain('Hosts: a +5');
    expect(out).toContain('Cloud: vpc +3');
  });

  it('lists the devices with an interface in the subnet first', () => {
    const out = formatSubnetPreview({
      subnet: '192.0.2.0/24',
      gateways_preview: ['core-sw-01 (Vlan10)'],
      gateway_preview_truncated: 1,
      cloud_resource_names_preview: ['vpc-prod'],
    });
    expect(out).toBe('Gateways: core-sw-01 (Vlan10) +1 | Cloud: vpc-prod');
  });

  it('lists the topology sites that hold the subnet', () => {
    const out = formatSubnetPreview({
      subnet: '192.168.10.0/24',
      topology_sites_preview: ['Branch-A (VLAN 10 Users)', 'Branch-B (VLAN 10 Users)'],
      topology_preview_truncated: 2,
    });
    expect(out).toBe('Sites: Branch-A (VLAN 10 Users), Branch-B (VLAN 10 Users) +2');
  });
});

describe('providerLabel', () => {
  it('names the topology and cloud providers', () => {
    expect(providerLabel('meraki')).toBe('Meraki');
    expect(providerLabel('fmc')).toBe('Cisco FMC');
    expect(providerLabel('panorama')).toBe('Palo Alto Panorama');
    expect(providerLabel('appgate')).toBe('Appgate SDP');
    expect(providerLabel('opnsense')).toBe('OPNsense');
    expect(providerLabel('aws')).toBe('AWS');
    expect(providerLabel('other')).toBe('other');
    expect(providerLabel(undefined)).toBe('');
  });
});

describe('isCollectionFed', () => {
  it('marks the sources an OPNsense collection fills and nothing else', () => {
    expect(isCollectionFed('opnsense')).toBe(true);
    expect(isCollectionFed(' OPNsense ')).toBe(true);
    expect(isCollectionFed('netbox')).toBe(false);
    expect(isCollectionFed('plexus')).toBe(false);
    expect(isCollectionFed(undefined)).toBe(false);
  });
});

describe('driftLabel', () => {
  it('maps known drift types', () => {
    expect(driftLabel('missing_in_ipam')).toBe('Missing in IPAM');
    expect(driftLabel('missing_in_plexus')).toBe('Missing in Plexus');
    expect(driftLabel('hostname_mismatch')).toBe('Hostname mismatch');
    expect(driftLabel('status_mismatch')).toBe('Status mismatch');
  });

  it('passes through unknown drift', () => {
    expect(driftLabel('weird')).toBe('weird');
  });
});

describe('driftBadgeClass', () => {
  it('maps drift types to badge classes', () => {
    expect(driftBadgeClass('missing_in_ipam')).toBe('badge-warning');
    expect(driftBadgeClass('missing_in_plexus')).toBe('badge-danger');
    expect(driftBadgeClass('hostname_mismatch')).toBe('badge-warning');
    expect(driftBadgeClass('status_mismatch')).toBe('badge-secondary');
    expect(driftBadgeClass('other')).toBe('badge-secondary');
  });
});

describe('validateConnectionForm', () => {
  it('accepts a complete form', () => {
    expect(
      validateConnectionForm({ provider: 'netbox', name: 'Lab', baseUrl: 'https://ipam.example.com' }),
    ).toEqual({});
  });

  it('flags each missing field', () => {
    expect(validateConnectionForm({ provider: '', name: ' ', baseUrl: '' })).toEqual({
      provider: 'Select a provider.',
      name: 'Name is required.',
      baseUrl: 'Base URL is required.',
    });
  });
});

describe('filterSubnetsByCustomData', () => {
  const core = { id: 1, name: 'core', color: 'blue' };
  const subnets = [
    { subnet: '192.0.2.0/24', tags: [core], custom_fields: { site: 'north' } },
    { subnet: '198.51.100.0/24', custom_fields: { site: 'south' } },
    { subnet: '2001:db8::/32' },
  ];
  const names = (rows: { subnet: string }[]) => rows.map((r) => r.subnet);

  it('filters by tag', () => {
    expect(names(filterSubnetsByCustomData(subnets, { tagIds: [1], fields: {} }))).toEqual(['192.0.2.0/24']);
  });

  it('filters by field value and by has-a-value', () => {
    expect(names(filterSubnetsByCustomData(subnets, { tagIds: [], fields: { site: 'south' } }))).toEqual([
      '198.51.100.0/24',
    ]);
    expect(names(filterSubnetsByCustomData(subnets, { tagIds: [], fields: { site: '*' } }))).toEqual([
      '192.0.2.0/24',
      '198.51.100.0/24',
    ]);
  });

  it('returns the input unchanged for an empty filter', () => {
    expect(filterSubnetsByCustomData(subnets, { tagIds: [], fields: {} })).toBe(subnets);
  });
});

describe('the holders of a subnet', () => {
  const subnets = [
    { subnet: '192.0.2.0/24', used_by: ['On-prem', 'Meraki'] },
    { subnet: '198.51.100.0/24', used_by: ['Meraki'] },
    { subnet: '203.0.113.0/24', used_by: ['AWS'] },
    { subnet: '2001:db8::/48' },
  ];
  const names = (rows: { subnet: string }[]) => rows.map((r) => r.subnet);

  it('counts the subnets of each holder, the most first', () => {
    expect(usedByCounts(subnets)).toEqual([
      { name: 'Meraki', count: 2 },
      { name: 'AWS', count: 1 },
      { name: 'On-prem', count: 1 },
    ]);
    expect(usedByCounts([])).toEqual([]);
  });

  it('keeps the subnets a source holds, or holds alone', () => {
    expect(filterSubnetsBySource(subnets, '')).toBe(subnets);
    expect(names(filterSubnetsBySource(subnets, 'Meraki'))).toEqual(['192.0.2.0/24', '198.51.100.0/24']);
    expect(names(filterSubnetsBySource(subnets, 'Meraki', true))).toEqual(['198.51.100.0/24']);
    expect(names(filterSubnetsBySource(subnets, 'On-prem', true))).toEqual([]);
    expect(filterSubnetsBySource(subnets, 'Azure')).toEqual([]);
  });

  it('is found by the search box', () => {
    expect(names(searchSubnets(subnets, 'aws'))).toEqual(['203.0.113.0/24']);
    expect(names(searchSubnets(subnets, 'on-prem meraki'))).toEqual(['192.0.2.0/24']);
  });
});

describe('searchSubnets', () => {
  const subnets = [
    {
      subnet: '192.0.2.0/24',
      vrf_name: 'blue',
      vlan_ids: [10],
      group_names: ['Branch North'],
      hostnames_preview: ['edge-rtr1'],
      tags: [{ id: 1, name: 'core', color: 'blue' }],
    },
    { subnet: '192.0.2.128/25', topology_sites_preview: ['Lab (VLAN 20 Data)'], topology_providers: ['meraki'] },
    { subnet: '198.51.100.0/24', cloud_resource_names_preview: ['prod-vnet'] },
    { subnet: '2001:db8::/48' },
  ];
  const names = (rows: { subnet: string }[]) => rows.map((r) => r.subnet);

  it('returns the input unchanged for a blank query', () => {
    expect(searchSubnets(subnets, '  ')).toBe(subnets);
  });

  it('finds every subnet containing an address', () => {
    expect(names(searchSubnets(subnets, '192.0.2.200'))).toEqual(['192.0.2.0/24', '192.0.2.128/25']);
    expect(names(searchSubnets(subnets, '192.0.2.5'))).toEqual(['192.0.2.0/24']);
    expect(names(searchSubnets(subnets, '2001:db8::10'))).toEqual(['2001:db8::/48']);
    expect(searchSubnets(subnets, '203.0.113.1')).toEqual([]);
  });

  it('finds subnets inside or around a CIDR', () => {
    expect(names(searchSubnets(subnets, '192.0.2.0/23'))).toEqual(['192.0.2.0/24', '192.0.2.128/25']);
    expect(names(searchSubnets(subnets, '192.0.2.192/26'))).toEqual(['192.0.2.0/24', '192.0.2.128/25']);
  });

  it('matches every word against names, VRF, VLAN, groups, tags and providers', () => {
    expect(names(searchSubnets(subnets, 'EDGE-RTR'))).toEqual(['192.0.2.0/24']);
    expect(names(searchSubnets(subnets, 'vlan 10'))).toEqual(['192.0.2.0/24']);
    expect(names(searchSubnets(subnets, 'blue north'))).toEqual(['192.0.2.0/24']);
    expect(names(searchSubnets(subnets, 'core'))).toEqual(['192.0.2.0/24']);
    expect(names(searchSubnets(subnets, 'meraki lab'))).toEqual(['192.0.2.128/25']);
    expect(names(searchSubnets(subnets, 'prod'))).toEqual(['198.51.100.0/24']);
    expect(searchSubnets(subnets, 'blue south')).toEqual([]);
  });

  it('matches a partial address as text', () => {
    expect(names(searchSubnets(subnets, '198.51.'))).toEqual(['198.51.100.0/24']);
  });
});

describe('overlapsOfSubnet', () => {
  const side = (subnet: string, owner: string) => ({ subnet, owner, source: 'topology', provider: 'cato', name: '' });
  const pairs = [
    { relation: 'same' as const, vpn_conflict: false, a: side('192.0.2.0/24', 'Site A'), b: side('192.0.2.0/24', 'Site B') },
    { relation: 'contains' as const, vpn_conflict: true, a: side('198.51.100.0/24', 'Site A'), b: side('198.51.100.128/25', 'Site C') },
    { relation: 'contains' as const, vpn_conflict: false, a: side('203.0.113.0/24', 'VPC'), b: side('203.0.113.0/26', 'Site B') },
  ];

  it('keeps the pairs either side of which is the subnet', () => {
    expect(overlapsOfSubnet(pairs, '198.51.100.128/25')).toEqual([pairs[1]]);
    expect(overlapsOfSubnet(pairs, '203.0.113.0/24')).toEqual([pairs[2]]);
    expect(overlapsOfSubnet(pairs, '192.0.2.0/24')).toEqual([pairs[0]]);
  });

  it('keeps every pair without a subnet and none for a subnet in no pair', () => {
    expect(overlapsOfSubnet(pairs, null)).toBe(pairs);
    expect(overlapsOfSubnet(pairs, '2001:db8::/32')).toEqual([]);
  });
});
