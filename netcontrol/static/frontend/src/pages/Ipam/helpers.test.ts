import { describe, expect, it } from 'vitest';

import type { IpamCloudRange, IpamOverlapSide, IpamRangeGroup } from '@/api/ipam';

import {
  cloudRangesOfSubnet,
  cloudRangeText,
  cloudSubnetUse,
  connectionAuthConfig,
  addressSighting,
  drilldownFilterFor,
  filterAllocations,
  driftBadgeClass,
  driftLabel,
  filterSubnetsByCustomData,
  filterSubnetsByKind,
  filterSubnetsByReach,
  filterSubnetsBySource,
  formatSubnetPreview,
  isCollectionFed,
  leaseHolderLabel,
  overlapKindBadge,
  overlapsOfSubnet,
  pairExplanation,
  pairKind,
  cloudResourceLabel,
  providerLabel,
  rangeGroupExplanation,
  rangeGroupsOfSubnet,
  reachHolderCount,
  reachSplit,
  reachSubnetCounts,
  sideReachText,
  searchSubnets,
  soleReach,
  subnetCapacity,
  usedByCounts,
  validateConnectionForm,
  vlanLink,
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

describe('cloudResourceLabel', () => {
  it('names the provider, the kind of resource, its name and its account', () => {
    expect(
      cloudResourceLabel({ provider: 'aws', resource_type: 'vpc', name: 'core', account_name: 'Example Account' }),
    ).toBe('AWS VPC core (Example Account)');
    expect(cloudResourceLabel({ provider: 'azure', resource_type: 'vnet', name: 'hub' })).toBe('Azure VNet hub');
    expect(cloudResourceLabel({ provider: 'gcp', resource_type: 'subnet', name: 'db' })).toBe('GCP subnet db');
    expect(cloudResourceLabel({})).toBe('Cloud');
  });
});

describe('isCollectionFed', () => {
  it('marks the sources a topology collection fills and nothing else', () => {
    expect(isCollectionFed('opnsense')).toBe(true);
    expect(isCollectionFed(' OPNsense ')).toBe(true);
    expect(isCollectionFed('cato')).toBe(true);
    for (const provider of ['appgate', 'fmc', 'panorama', 'meraki']) {
      expect(isCollectionFed(provider)).toBe(true);
    }
    expect(isCollectionFed('kea')).toBe(false);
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

describe('connectionAuthConfig', () => {
  it('sends nothing for a blank secret, so the stored credentials stay', () => {
    expect(connectionAuthConfig('token', '', '')).toBeUndefined();
    expect(connectionAuthConfig('basic', '', 'svc-ipam')).toBeUndefined();
  });

  it('sends the token, or the username with the password', () => {
    expect(connectionAuthConfig('token', 's3cret', 'ignored')).toEqual({ token: 's3cret' });
    expect(connectionAuthConfig('basic', 'pw', ' svc-ipam ')).toEqual({ username: 'svc-ipam', password: 'pw' });
  });
});

describe('validateConnectionForm', () => {
  it('accepts a complete form', () => {
    expect(
      validateConnectionForm({ provider: 'netbox', name: 'Lab', baseUrl: 'https://ipam.example.com' }),
    ).toEqual({});
  });

  it('asks for the password when Basic Auth has a username without one', () => {
    const base = { provider: 'netbox', name: 'Lab', baseUrl: 'https://ipam.example.com', authType: 'basic' };
    expect(validateConnectionForm({ ...base, username: 'svc-ipam', secret: '' })).toEqual({
      secret: 'Enter the password too: the username is saved with it.',
    });
    expect(validateConnectionForm({ ...base, username: 'svc-ipam', secret: 'pw' })).toEqual({});
    expect(validateConnectionForm({ ...base, username: '', secret: '' })).toEqual({});
    expect(validateConnectionForm({ ...base, authType: 'token', username: 'svc-ipam', secret: '' })).toEqual({});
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
    expect(names(searchSubnets(subnets, '51.100'))).toEqual(['198.51.100.0/24']);
  });

  it('finds the subnet around a part of it named by leading octets or a first-last run', () => {
    const pool = [{ subnet: '198.51.0.0/16' }, { subnet: '203.0.113.0/24' }];
    expect(names(searchSubnets(pool, '198.51.7'))).toEqual(['198.51.0.0/16']);
    expect(names(searchSubnets(pool, '198.51.7.'))).toEqual(['198.51.0.0/16']);
    expect(names(searchSubnets(pool, '198.51.7.10-198.51.7.60'))).toEqual(['198.51.0.0/16']);
    expect(names(searchSubnets(pool, '198.51.7.10-60'))).toEqual(['198.51.0.0/16']);
    expect(searchSubnets(pool, '192.0.2.10-60')).toEqual([]);
  });
});

describe('filterAllocations', () => {
  const now = Date.parse('2026-01-02T00:00:00Z');
  const rows = [
    { ip_address: '198.51.7.20', hostname: 'laptop-7', last_seen: '2026-01-01T22:00:00Z', lease: { provider: 'cato', server_name: 'Example (Cato)', source: 'remote_user', client_id: 'alex@example.com' } },
    { ip_address: '198.51.7.200', hostname: 'printer-2', description: 'Floor 2' },
    { ip_address: '198.51.70.5', hostname: 'laptop-9' },
  ] as Parameters<typeof filterAllocations>[0];
  const ips = (query: string) => filterAllocations(rows, query, now).map((r) => r.ip_address);

  it('returns the input unchanged for a blank filter', () => {
    expect(filterAllocations(rows, ' ')).toBe(rows);
  });

  it('keeps the addresses inside an address, network, run or leading octets', () => {
    expect(ips('198.51.7.20')).toEqual(['198.51.7.20']);
    expect(ips('198.51.7.0/25')).toEqual(['198.51.7.20']);
    expect(ips('198.51.7.10-198.51.7.60')).toEqual(['198.51.7.20']);
    expect(ips('198.51.7.150-250')).toEqual(['198.51.7.200']);
    // Leading octets are a range here, not text: 198.51.70.5 does not begin 198.51.7.
    expect(ips('198.51.7')).toEqual(['198.51.7.20', '198.51.7.200']);
    expect(ips('203.0.113.0/24')).toEqual([]);
  });

  it('matches other words against names, description and the Seen line', () => {
    expect(ips('LAPTOP')).toEqual(['198.51.7.20', '198.51.70.5']);
    expect(ips('floor printer')).toEqual(['198.51.7.200']);
    expect(ips('alex@example.com')).toEqual(['198.51.7.20']);
  });
});

describe('drilldownFilterFor', () => {
  it('is the search when it names a part of the subnet, else nothing', () => {
    expect(drilldownFilterFor(' 198.51.7.0/24 ', '198.51.0.0/16')).toBe('198.51.7.0/24');
    expect(drilldownFilterFor('198.51.7.10-60', '198.51.0.0/16')).toBe('198.51.7.10-60');
    expect(drilldownFilterFor('198.51.7.20', '198.51.0.0/16')).toBe('198.51.7.20');
    expect(drilldownFilterFor('198.51.0.0/16', '198.51.0.0/16')).toBe('');
    expect(drilldownFilterFor('198.0.0.0/8', '198.51.0.0/16')).toBe('');
    expect(drilldownFilterFor('cato', '198.51.0.0/16')).toBe('');
    expect(drilldownFilterFor('', '198.51.0.0/16')).toBe('');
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

describe('range groups and reach', () => {
  const owner = (name: string, reach: IpamOverlapSide['reach'], extra: Partial<IpamOverlapSide> = {}): IpamOverlapSide => ({
    subnet: '198.51.100.0/24',
    owner: name,
    source: 'topology',
    provider: 'meraki',
    name: 'VLAN 10 Data',
    reach,
    reach_source: reach === 'unknown' ? '' : 'discovered',
    ...extra,
  });
  const group = (kind: IpamRangeGroup['kind'], owners: IpamOverlapSide[], subnet = '198.51.100.0/24'): IpamRangeGroup => ({
    subnet,
    kind,
    owner_count: owners.length,
    reach_counts: {
      routed: owners.filter((o) => o.reach === 'routed').length,
      local: owners.filter((o) => o.reach === 'local').length,
      nat: owners.filter((o) => o.reach === 'nat').length,
      unknown: owners.filter((o) => o.reach === 'unknown').length,
    },
    owners,
    owners_truncated: 0,
  });

  it('keeps the group of a subnet, or every group', () => {
    const groups = [group('shared_local', []), group('vpn_conflict', [], '203.0.113.0/24')];
    expect(rangeGroupsOfSubnet(groups, '203.0.113.0/24')).toEqual([groups[1]]);
    expect(rangeGroupsOfSubnet(groups, null)).toBe(groups);
    expect(rangeGroupsOfSubnet(groups, '192.0.2.0/24')).toEqual([]);
  });

  it('says how the holders of a range reach it', () => {
    expect(reachSplit({ routed: 2, local: 38, nat: 0, unknown: 0 })).toBe('local at 38 · routed at 2');
    expect(reachSplit({ nat: 1, unknown: 3 })).toBe('VPN NAT at 1 · unknown at 3');
    expect(reachSplit(undefined)).toBe('');
    expect(reachHolderCount({ routed: 2, local: 38, nat: 1, unknown: 0 })).toBe(41);
    expect(reachHolderCount(undefined)).toBe(0);
  });

  it('colours a VPN conflict red, a shadowed range or an overlap yellow, a shared local range neutral', () => {
    expect(overlapKindBadge('vpn_conflict')).toBe('badge-danger');
    expect(overlapKindBadge('shadowed')).toBe('badge-warning');
    expect(overlapKindBadge('overlap')).toBe('badge-warning');
    expect(overlapKindBadge('shared_local')).toBe('badge-secondary');
  });

  it('explains each kind of group by its holders', () => {
    const shadowed = group('shadowed', [owner('Branch-07', 'routed'), owner('Branch-01', 'local')]);
    expect(rangeGroupExplanation(shadowed)).toBe(
      "Advertised into the VPN at Branch-07; sites that keep it local can't reach it there.",
    );
    const conflict = group('vpn_conflict', ['A', 'B', 'C', 'D', 'E'].map((n) => owner(`Branch-${n}`, 'routed')));
    expect(rangeGroupExplanation(conflict)).toBe(
      'Advertised into the VPN at Branch-A, Branch-B, Branch-C and 2 more: traffic for it reaches only one of them.',
    );
    const unknown = group('overlap', [owner('Branch-01', 'unknown'), owner('Branch-02', 'local')]);
    expect(rangeGroupExplanation(unknown)).toBe('Whether Branch-01 advertises it into the VPN is not known.');
    expect(rangeGroupExplanation(group('shared_local', [owner('Branch-01', 'local')]))).toMatch(/site template/);
  });

  it("names each side's reach, a rule's and a translated range", () => {
    expect(sideReachText(owner('Branch-01', 'routed'))).toBe('in VPN');
    expect(sideReachText(owner('Branch-01', 'local', { reach_source: 'rule' }))).toBe('local (reach rule)');
    expect(sideReachText(owner('Branch-01', 'nat', { nat_subnet: '203.0.113.0/24' }))).toBe('VPN NAT as 203.0.113.0/24');
    expect(sideReachText(owner('Branch-01', 'unknown'))).toBe('reach unknown');
    expect(sideReachText(owner('Branch-01', 'routed', { rule_disagrees: true }))).toBe(
      'in VPN · a reach rule says otherwise',
    );
    // A server from before reach: only in_vpn.
    expect(sideReachText({ subnet: '192.0.2.0/24', owner: 'A', source: 'topology', in_vpn: true })).toBe('in VPN');
    expect(sideReachText({ subnet: '192.0.2.0/24', owner: 'A', source: 'topology', in_vpn: null })).toBe('');
  });

  it('gives a nested pair its kind, from vpn_conflict on an older server', () => {
    const a = owner('Branch-01', 'routed');
    const b = owner('Branch-02', 'local', { subnet: '198.51.100.0/25' });
    expect(pairKind({ relation: 'contains', kind: 'shadowed', vpn_conflict: false, a, b })).toBe('shadowed');
    expect(pairKind({ relation: 'contains', vpn_conflict: true, a, b })).toBe('vpn_conflict');
    expect(pairKind({ relation: 'same', vpn_conflict: false, a, b })).toBe('overlap');
    expect(pairExplanation({ relation: 'contains', kind: 'shadowed', vpn_conflict: false, a, b })).toMatch(/kept local/);
  });
});

describe('ranges inside cloud networks', () => {
  const side = (subnet: string, owner: string, extra: Partial<IpamOverlapSide> = {}): IpamOverlapSide => ({
    subnet,
    owner,
    source: 'topology',
    provider: 'cato',
    name: '',
    ...extra,
  });
  const vnet = side('198.51.100.0/24', 'hub (Example Sub)', { source: 'cloud', provider: 'azure', name: 'vnet' });
  const vpc = side('192.0.2.0/24', 'core', { source: 'cloud', provider: 'aws', name: 'vpc' });
  const app = { subnet: '198.51.100.0/26', name: 'app' };
  const inVnet: IpamCloudRange = { kind: 'cloud_network', site: side('198.51.100.0/26', 'Site A'), network: vnet, cloud_subnet: app };
  const unused: IpamCloudRange = { kind: 'cloud_space', site: side('192.0.2.128/26', 'Branch-01'), network: vpc, cloud_subnet: null };

  it("says why a range in a VPC or VNet is not a finding, in the provider's words", () => {
    expect(cloudRangeText(inVnet)).toBe('at Site A sits in VNet hub (Example Sub) · cloud subnet app');
    expect(cloudRangeText(unused)).toBe(
      'at Branch-01 lies in the address space of VPC core; no subnet of it uses these addresses',
    );
    // A cloud subnet that is not the range itself, one without a name, or none.
    const wide = { ...inVnet, site: side('198.51.100.0/24', 'Site A') };
    expect(cloudRangeText(wide)).toBe('at Site A sits in VNet hub (Example Sub) · cloud subnet app (198.51.100.0/26)');
    expect(cloudRangeText({ ...wide, cloud_subnet: { subnet: '198.51.100.0/26', name: '' } })).toBe(
      'at Site A sits in VNet hub (Example Sub) · cloud subnet 198.51.100.0/26',
    );
    expect(cloudRangeText({ ...inVnet, cloud_subnet: null })).toBe('at Site A sits in VNet hub (Example Sub)');
  });

  it('names the cloud subnet a finding uses the addresses of', () => {
    expect(cloudSubnetUse(app, vnet)).toBe('Uses the addresses of cloud subnet app (198.51.100.0/26) of VNet hub (Example Sub).');
    expect(cloudSubnetUse({ subnet: '192.0.2.0/26', name: '' })).toBe('Uses the addresses of cloud subnet 192.0.2.0/26.');
    expect(cloudSubnetUse(null, vnet)).toBe('');
    expect(cloudSubnetUse(undefined)).toBe('');
  });

  it("keeps a subnet's entries by the site's range or the network's", () => {
    const entries = [inVnet, unused];
    expect(cloudRangesOfSubnet(entries, null)).toBe(entries);
    expect(cloudRangesOfSubnet(entries, '198.51.100.0/26')).toEqual([inVnet]);
    expect(cloudRangesOfSubnet(entries, '192.0.2.0/24')).toEqual([unused]);
    expect(cloudRangesOfSubnet(entries, '203.0.113.0/24')).toEqual([]);
  });
});

describe('the reach of the subnets in the list', () => {
  const none = { routed: 0, local: 0, nat: 0, unknown: 0 };
  const subnets = [
    { subnet: '192.0.2.0/26', reach_counts: { ...none, routed: 1 } },
    { subnet: '192.0.2.64/26', reach_counts: { ...none, local: 38, routed: 2 } },
    { subnet: '192.0.2.128/26', reach_counts: { ...none, local: 1 } },
    { subnet: '198.51.100.0/24', reach_counts: { ...none, nat: 1 } },
    { subnet: '203.0.113.0/24', reach_counts: { ...none, unknown: 1 } },
    { subnet: '203.0.113.128/25', reach_counts: none },
    { subnet: '2001:db8::/64' },
  ];
  const names = (rows: Array<{ subnet: string }>) => rows.map((r) => r.subnet);

  it('names the reach of a range one site or VPC holds', () => {
    expect(subnets.map((s) => soleReach(s.reach_counts))).toEqual([
      'routed',
      null,
      'local',
      'nat',
      'unknown',
      null,
      null,
    ]);
  });

  it('returns the list unchanged with no reach', () => {
    expect(filterSubnetsByReach(subnets, '')).toBe(subnets);
  });

  it('keeps the subnets some holder has with the reach', () => {
    expect(names(filterSubnetsByReach(subnets, 'routed'))).toEqual(['192.0.2.0/26', '192.0.2.64/26']);
    expect(names(filterSubnetsByReach(subnets, 'local'))).toEqual(['192.0.2.64/26', '192.0.2.128/26']);
    expect(names(filterSubnetsByReach(subnets, 'nat'))).toEqual(['198.51.100.0/24']);
    expect(names(filterSubnetsByReach(subnets, 'unknown'))).toEqual(['203.0.113.0/24']);
  });

  it('counts the subnets each reach keeps', () => {
    expect(reachSubnetCounts(subnets)).toEqual({ routed: 2, local: 2, nat: 1, unknown: 1 });
    expect(reachSubnetCounts([])).toEqual(none);
  });
});

describe('filterSubnetsByKind', () => {
  const subnets = [
    { subnet: '192.0.2.0/24', source_types: ['inventory', 'cloud'] },
    { subnet: '198.51.100.0/24', source_types: ['cloud'], inventory_host_count: 2 },
    { subnet: '203.0.113.0/24', source_types: ['cloud'], vrf_name: 'blue', inventory_host_count: 1 },
    { subnet: '203.0.113.128/25', source_types: ['topology', 'external'], external_allocation_count: 3 },
  ];
  const names = (rows: Array<{ subnet: string }>) => rows.map((r) => r.subnet);

  it('returns the list unchanged with no kind', () => {
    expect(filterSubnetsByKind(subnets, '')).toBe(subnets);
  });

  it('narrows to a source type', () => {
    expect(names(filterSubnetsByKind(subnets, 'cloud'))).toEqual(['192.0.2.0/24', '198.51.100.0/24', '203.0.113.0/24']);
    expect(names(filterSubnetsByKind(subnets, 'external'))).toEqual(['203.0.113.128/25']);
    expect(filterSubnetsByKind(subnets, 'local')).toEqual([]);
  });

  it('narrows to subnets with external allocations', () => {
    expect(names(filterSubnetsByKind(subnets, 'external-allocations'))).toEqual(['203.0.113.128/25']);
  });

  it('counts inventory / cloud overlaps as the summary does: cloud, no VRF, on-prem too or holding hosts', () => {
    expect(names(filterSubnetsByKind(subnets, 'inventory-cloud'))).toEqual(['192.0.2.0/24', '198.51.100.0/24']);
  });
});

describe('vlanLink', () => {
  it('opens the VLAN on the VLANs tab', () => {
    expect(vlanLink(10)).toBe('/ipam/vlans?vid=10');
    expect(vlanLink('10 a')).toBe('/ipam/vlans?vid=10%20a');
  });
});

describe('subnetCapacity', () => {
  it('shows in use with what it is made of, and the share used', () => {
    const out = subnetCapacity({
      subnet: '192.0.2.0/24',
      in_use_address_count: 12,
      available_address_count: 240,
      allocated_address_count: 9,
      seen_address_count: 7,
      unrecorded_address_count: 3,
      reserved_address_count: 2,
      utilization_pct: 4.7,
    });
    expect(out.inUse).toBe('12 in use · 240 available');
    expect(out.breakdown).toBe('9 allocated · 7 seen · 3 unrecorded · 2 reserved');
    expect(out.pct).toBe(4.7);
  });

  it('falls back to the allocated count from a server without seen addresses', () => {
    const out = subnetCapacity({ subnet: '192.0.2.0/24', allocated_address_count: 5, available_address_count: 249 });
    expect(out.inUse).toBe('5 in use · 249 available');
    expect(out.breakdown).toBe('5 allocated · 0 seen · 0 unrecorded · 0 reserved');
    expect(out.pct).toBe(0);
  });
});

describe('addressSighting', () => {
  const now = Date.parse('2026-07-07T12:00:00Z');

  it('is null for an address not seen live', () => {
    expect(addressSighting({ ip_address: '192.0.2.10', last_seen: null })).toBeNull();
    expect(addressSighting({ ip_address: '192.0.2.10' })).toBeNull();
  });

  it('says when, with which MAC and on which switch port', () => {
    const out = addressSighting(
      {
        ip_address: '192.0.2.10',
        last_seen: '2026-07-07 10:00:00',
        seen_via: ['arp'],
        mac_address: '00:00:5e:00:53:01',
        location: { host_id: 1, hostname: 'access-sw-01', port_name: 'Gi1/0/5', vlan: 10, last_seen: null },
      },
      now,
    );
    expect(out).toBe('Seen 2h ago · MAC 00:00:5e:00:53:01 · On access-sw-01 Gi1/0/5 (VLAN 10)');
  });

  it('names a DHCP lease and leaves out a MAC the caller may not see', () => {
    const out = addressSighting(
      { ip_address: '192.0.2.11', last_seen: '2026-07-06 12:00:00', seen_via: ['dhcp'], mac_address: '' },
      now,
    );
    expect(out).toBe('Seen 1d ago (DHCP lease)');
  });

  it('names the holder a topology collection reported, whatever else saw the address', () => {
    const lease = {
      provider: 'cato',
      server_name: 'Example (Cato)',
      source: 'remote_user',
      client_id: 'alex@example.com',
    };
    const seen = { ip_address: '192.0.2.12', last_seen: '2026-07-07 10:00:00', mac_address: '' };
    expect(addressSighting({ ...seen, seen_via: ['dhcp'], lease }, now)).toBe(
      'Seen 2h ago (Cato remote user alex@example.com)',
    );
    const knownHost = { ...lease, source: 'known_host', client_id: '' };
    expect(addressSighting({ ...seen, seen_via: ['arp', 'dhcp'], lease: knownHost }, now)).toBe(
      'Seen 2h ago (Cato known host)',
    );
  });

  it('says "Meraki client" when only a Meraki client list saw the address', () => {
    const seen = { ip_address: '192.0.2.14', last_seen: '2026-07-07 10:00:00', mac_address: '' };
    expect(addressSighting({ ...seen, seen_via: ['meraki'] }, now)).toBe('Seen 2h ago (Meraki client)');
    // Nothing extra when an ARP table or a lease saw it too.
    expect(addressSighting({ ...seen, seen_via: ['arp', 'meraki'] }, now)).toBe('Seen 2h ago');
    expect(addressSighting({ ...seen, seen_via: ['dhcp', 'meraki'] }, now)).toBe('Seen 2h ago');
    // A lease that names its holder still wins.
    const lease = { provider: 'meraki', server_name: 'Example (Meraki)', source: 'remote_user', client_id: 'dana' };
    expect(addressSighting({ ...seen, seen_via: ['dhcp', 'meraki'], lease }, now)).toBe(
      'Seen 2h ago (Meraki remote user dana)',
    );
  });

  it('names the Meraki device and port a Meraki client was seen on', () => {
    const seen = {
      ip_address: '192.0.2.15',
      last_seen: '2026-07-07 10:00:00',
      seen_via: ['meraki'],
      mac_address: '00:00:5e:00:53:a0',
    };
    const wired = { host_id: null, hostname: 'branch-ms-01', port_name: '5', vlan: 10, last_seen: null };
    expect(addressSighting({ ...seen, location: wired }, now)).toBe(
      'Seen 2h ago (Meraki client) · MAC 00:00:5e:00:53:a0 · On branch-ms-01 port 5 (VLAN 10)',
    );
    const wireless = { ...wired, hostname: 'office-ap', port_name: 'SSID Example-Guest', vlan: 0 };
    expect(addressSighting({ ...seen, location: wireless }, now)).toBe(
      'Seen 2h ago (Meraki client) · MAC 00:00:5e:00:53:a0 · On office-ap SSID Example-Guest',
    );
  });

  it('keeps "DHCP lease" for a lease that names no kind of holder', () => {
    const lease = { provider: 'opnsense', server_name: 'fw-01 (OPNsense)', source: '', client_id: '' };
    const seen = { ip_address: '192.0.2.13', last_seen: '2026-07-07 10:00:00', mac_address: '' };
    expect(addressSighting({ ...seen, seen_via: ['dhcp'], lease }, now)).toBe('Seen 2h ago (DHCP lease)');
    expect(addressSighting({ ...seen, seen_via: ['arp', 'dhcp'], lease }, now)).toBe('Seen 2h ago');
    expect(leaseHolderLabel(lease)).toBeNull();
    expect(leaseHolderLabel(null)).toBeNull();
  });

  it('names the cloud resource that holds the address', () => {
    const seen = { ip_address: '192.0.2.16', last_seen: '2026-07-07 10:00:00', seen_via: ['cloud'], mac_address: '' };
    const aws = { provider: 'aws', resource_type: 'instance', name: 'web-01', account_name: 'Example AWS' };
    expect(addressSighting({ ...seen, cloud: aws }, now)).toBe('Seen 2h ago (AWS instance web-01)');
    expect(addressSighting({ ...seen, cloud: { ...aws, provider: 'azure', resource_type: 'vm', name: 'app-01' } }, now)).toBe(
      'Seen 2h ago (Azure VM app-01)',
    );
    expect(addressSighting({ ...seen, cloud: { ...aws, provider: 'gcp', name: 'db-01' } }, now)).toBe(
      'Seen 2h ago (GCP instance db-01)',
    );
    const eni = { ...aws, resource_type: 'network_interface', name: 'eni-0abc' };
    expect(addressSighting({ ...seen, cloud: eni }, now)).toBe('Seen 2h ago (AWS network interface eni-0abc)');
    // Another type reads as the provider names it.
    const msk = { ...aws, resource_type: 'msk_cluster', name: 'events-1' };
    expect(addressSighting({ ...seen, cloud: msk }, now)).toBe('Seen 2h ago (AWS MSK cluster events-1)');
    // Seen in an ARP table too: still named, with the ARP MAC.
    expect(
      addressSighting({ ...seen, seen_via: ['arp', 'cloud'], mac_address: '00:00:5e:00:53:d0', cloud: aws }, now),
    ).toBe('Seen 2h ago (AWS instance web-01) · MAC 00:00:5e:00:53:d0');
    // A lease that names its holder still wins.
    const lease = { provider: 'cato', server_name: 'Example (Cato)', source: 'known_host', client_id: '' };
    expect(addressSighting({ ...seen, seen_via: ['dhcp', 'cloud'], lease, cloud: aws }, now)).toBe(
      'Seen 2h ago (Cato known host)',
    );
  });
});
