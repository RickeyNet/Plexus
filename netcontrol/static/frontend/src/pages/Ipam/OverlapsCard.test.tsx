import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';

import type { IpamCloudRange, IpamOverlap, IpamOverlapSide, IpamRangeGroup } from '@/api/ipam';

import { OverlapsCard } from './OverlapsCard';

const side = (owner: string, reach: IpamOverlapSide['reach'], subnet: string, extra: Partial<IpamOverlapSide> = {}) => ({
  subnet,
  owner,
  source: 'topology',
  provider: 'meraki',
  name: 'VLAN 10 Data',
  owner_key: `topology:1:${owner}`,
  reach,
  reach_source: 'discovered' as const,
  nat_subnet: '',
  rule_disagrees: false,
  ...extra,
});

const group = (subnet: string, kind: IpamRangeGroup['kind'], owners: IpamOverlapSide[]): IpamRangeGroup => ({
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

const SHADOWED = group('198.51.100.0/26', 'shadowed', [
  side('Branch-09', 'routed', '198.51.100.0/26'),
  side('Branch-01', 'local', '198.51.100.0/26'),
  side('Branch-02', 'nat', '198.51.100.0/26', { nat_subnet: '203.0.113.0/26' }),
]);
const SHARED = group('192.0.2.0/26', 'shared_local', [
  side('Branch-01', 'local', '192.0.2.0/26'),
  side('Branch-02', 'local', '192.0.2.0/26'),
]);
const NESTED: IpamOverlap = {
  relation: 'contains',
  kind: 'vpn_conflict',
  vpn_conflict: true,
  a: side('Hub', 'routed', '203.0.113.0/24'),
  b: side('Branch-05', 'routed', '203.0.113.128/25'),
};

const VNET = side('hub (Example Sub)', 'unknown', '198.51.100.0/24', {
  source: 'cloud',
  provider: 'azure',
  name: 'vnet',
  owner_key: 'cloud:azure:azure:vnet:sub-1:rg-net:hub',
});
const VPC = side('core (Example Account)', 'unknown', '192.0.2.0/24', {
  source: 'cloud',
  provider: 'aws',
  name: 'vpc',
  owner_key: 'cloud:aws:aws:vpc:vpc-0c0re',
});
const IN_VNET: IpamCloudRange = {
  kind: 'cloud_network',
  site: side('vSocket-Hub', 'routed', '198.51.100.0/26', { provider: 'cato' }),
  network: VNET,
  cloud_subnet: { subnet: '198.51.100.0/26', name: 'app' },
};
const UNUSED: IpamCloudRange = {
  kind: 'cloud_space',
  site: side('Branch-03', 'routed', '192.0.2.128/26'),
  network: VPC,
  cloud_subnet: null,
};
const ON_SUBNET: IpamOverlap = {
  relation: 'contains',
  kind: 'overlap',
  vpn_conflict: false,
  a: VNET,
  b: side('Branch-04', 'local', '198.51.100.64/27'),
  cloud_subnet: { subnet: '198.51.100.64/26', name: 'data' },
};

function render(props: Partial<Parameters<typeof OverlapsCard>[0]> = {}) {
  return renderToStaticMarkup(
    <OverlapsCard
      overlaps={[NESTED]}
      groups={[SHADOWED, SHARED]}
      total={2}
      vpnTotal={1}
      shadowedTotal={1}
      includeTopology
      subnet={null}
      onShowAll={() => {}}
      {...props}
    />,
  );
}

describe('OverlapsCard', () => {
  it('lists the findings, then the shared local ranges apart', () => {
    const html = render();
    expect(html).toContain('2 findings, 1 VPN conflict, 1 shadowed');
    expect(html).toContain('Shadowed');
    expect(html).toContain('VPN conflict');
    expect(html).toContain("Advertised into the VPN at Branch-09; sites that keep it local can&#x27;t reach it there.");
    expect(html).toContain('local at 1 · VPN NAT at 1 · routed at 1');
    expect(html).toContain('VPN NAT as 203.0.113.0/26');
    // The shared local ranges: one collapsed section, not a finding.
    expect(html).toContain('Shared local ranges (1)');
    expect(html).toContain('Not a finding');
    expect(html.indexOf('198.51.100.0/26')).toBeLessThan(html.indexOf('203.0.113.0/24'));
    expect(html.indexOf('203.0.113.0/24')).toBeLessThan(html.indexOf('Shared local ranges'));
    expect(html).not.toMatch(/<details class="disclosure" open/);
  });

  it("narrows to one subnet's group and opens it", () => {
    const html = render({ subnet: '192.0.2.0/26' });
    expect(html).toContain('0 findings with');
    expect(html).toMatch(/<details class="disclosure" open/);
    expect(html).not.toContain('198.51.100.0/26');
    expect(html).not.toContain('203.0.113.0/24');
  });

  it('says when the only shared ranges are local everywhere', () => {
    const html = render({ overlaps: [], groups: [SHARED], total: 0, vpnTotal: 0, shadowedTotal: 0 });
    expect(html).toContain('No range conflicts');
    expect(html).toContain('Shared local ranges (1)');
  });

  it('says when nothing overlaps, or topology is left out', () => {
    expect(render({ overlaps: [], groups: [], total: 0 })).toContain('No range is held by two sites or cloud networks.');
    expect(render({ overlaps: [], groups: [], total: 0, includeTopology: false })).toContain('Topology subnets are excluded');
  });

  it('says when only the first nested ranges are listed', () => {
    expect(render({ total: 600 })).toContain('(first 1 nested ranges shown)');
  });

  it('lists the ranges inside cloud networks apart, closed, and names the cloud subnet a finding uses', () => {
    const html = render({ overlaps: [NESTED, ON_SUBNET], cloudRanges: [UNUSED, IN_VNET], total: 3 });
    expect(html).toContain('Ranges inside cloud networks (2)');
    expect(html).toContain('at vSocket-Hub sits in VNet hub (Example Sub) · cloud subnet app');
    expect(html).toContain(
      'at Branch-03 lies in the address space of VPC core (Example Account); no subnet of it uses these addresses',
    );
    expect(html).toContain('Uses the addresses of cloud subnet data (198.51.100.64/26) of VNet hub (Example Sub).');
    expect(html.indexOf('Shared local ranges')).toBeLessThan(html.indexOf('Ranges inside cloud networks'));
    expect(html).not.toMatch(/<details class="disclosure" open/);
    // Not shown without them.
    expect(render()).not.toContain('Ranges inside cloud networks');
  });

  it("narrows the cloud ranges to the clicked subnet's and opens them", () => {
    const html = render({ cloudRanges: [UNUSED, IN_VNET], subnet: '198.51.100.0/24' });
    expect(html).toContain('Ranges inside cloud networks (1)');
    expect(html).toContain('vSocket-Hub');
    expect(html).not.toContain('Branch-03');
    expect(html).toMatch(/<details class="disclosure" open/);
  });

  it('lists the cloud ranges when nothing else overlaps', () => {
    const html = render({ overlaps: [], groups: [], cloudRanges: [IN_VNET], total: 0, vpnTotal: 0, shadowedTotal: 0 });
    expect(html).toContain('No range conflicts.');
    expect(html).toContain('Ranges inside cloud networks (1)');
    expect(html).not.toContain('No range is held by two sites or cloud networks.');
  });
});
