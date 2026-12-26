import { describe, expect, it } from 'vitest';

import type { MerakiSubnet } from '@/api/meraki';
import type { TopologyNode } from '@/api/topology';

import { pathTraceQuery, uncheckedTraceNote } from './pathTrace';
import { addressPick, appPick, connectPicks, isAddress, ownedSubnetPick, parseTraffic, subnetKey, subnetOptionLabel } from './paths';
import { openTrace, traceUrlOf, type TraceMap } from './traceUrl';

const subnet = (cidr: string, node: string, over: Partial<MerakiSubnet> = {}): MerakiSubnet => ({
  org_ref: 1, cidr, name: 'VLAN 10', kind: 'vlan', site_id: node, site_name: `Site ${node}`, node_id: node, in_vpn: true, ...over,
});
const subnets = [
  subnet('192.0.2.0/24', 'a'),
  subnet('198.51.100.0/24', 'b'),
  subnet('203.0.113.0/25', 'c'),
  subnet('203.0.113.0/25', 'd'),
  subnet('198.51.100.40/32', 'b', { kind: 'host', name: 'files', dns_names: ['files.example.com'] }),
];
const map: TraceMap = {
  subnets,
  owners: new Map(subnets.map((s) => [subnetKey(s), s.node_id])),
  nodes: [{ id: 9, label: 'edge-9', ip: '203.0.113.200', in_inventory: true } as TopologyNode],
};
const open = (src: string, dst: string) => openTrace({ src, dst, traffic: '' }, map);
const labels = (o: ReturnType<typeof open>) => o.picks.map((p) => p.address ?? p.app ?? p.subnet?.cidr);

describe('a trace opened from its URL', () => {
  it('picks both ends, source first, and is traced', () => {
    const opened = open('192.0.2.5', '198.51.100.7');
    expect(labels(opened)).toEqual(['192.0.2.5', '198.51.100.7']);
    expect(opened.note).toBe('');
    expect(pathTraceQuery(opened.picks[0], opened.picks[1], { protocol: '' })).toMatchObject({ source_node: 'a', destination_node: 'b' });
  });

  it('finds a collected host by name and takes another name as an internet destination', () => {
    expect(open('192.0.2.5', 'files.example.com').picks[1].node).toBe('b');
    expect(open('192.0.2.5', 'www.example.com').picks[1].app).toBe('www.example.com');
  });

  it('traces an address no collected subnet holds, at the device that has it', () => {
    const opened = open('203.0.113.200', '2001:db8::1');
    expect(opened.picks.map((p) => p.node)).toEqual([9, undefined]);
    expect(pathTraceQuery(opened.picks[0], opened.picks[1], { protocol: '' })).toMatchObject({ source: '203.0.113.200', source_node: 9, destination: '2001:db8::1' });
    expect(uncheckedTraceNote(opened.picks[0], opened.picks[1])).toBeNull();
    expect(connectPicks(opened.picks, []).legs[0]).toMatchObject({ internet: true, path: null });
  });

  it('asks for the end that is missing, and keeps a lone destination last', () => {
    const dst = open('', '198.51.100.7');
    expect(dst.lastKey).toBe(dst.picks[0].key);
    expect(dst.note).toContain('comes from');
    const src = open('192.0.2.5', '');
    expect([src.lastKey, labels(src)]).toEqual(['', ['192.0.2.5']]);
    expect(src.note).toContain('goes to');
    const unknown = open('nowhere.example.com', '198.51.100.7');
    expect(unknown.note).toContain('No collected host has the name nowhere.example.com');
    expect(unknown.lastKey).not.toBe('');
  });

  it('asks which place an address is at, one end after the other', () => {
    const dst = open('192.0.2.5', '203.0.113.9');
    expect([labels(dst), dst.input, dst.choices.length, dst.next]).toEqual([['192.0.2.5'], '203.0.113.9', 2, '']);
    const src = open('203.0.113.9', '198.51.100.7');
    expect([labels(src), src.input, src.lastKey]).toEqual([['198.51.100.7'], '203.0.113.9', src.picks[0].key]);
    const both = open('203.0.113.9', '203.0.113.10');
    expect([both.picks, both.input, both.next]).toEqual([[], '203.0.113.9', '203.0.113.10']);
  });

  it('sends the owner of each of two subnets that read alike in the picker', () => {
    // Two sources with a site and a VLAN named alike: only the owner differs.
    const first = subnet('192.0.2.128/25', 'e', { site_name: 'Branch' });
    const second = subnet('192.0.2.128/25', 'f', { org_ref: 2, site_name: 'Branch' });
    const other = subnets[1];
    expect(subnetOptionLabel(first)).toBe(subnetOptionLabel(second));
    const all = [...subnets, first, second];
    const twins: TraceMap = { ...map, subnets: all, owners: new Map(all.map((s) => [subnetKey(s), s.node_id])) };

    // The entry both spell out is asked about, not given to the first of them.
    const opened = openTrace({ src: '198.51.100.7', dst: subnetOptionLabel(first), traffic: '' }, twins);
    expect(opened.choices).toEqual([first, second]);
    expect(openTrace({ src: '198.51.100.7', dst: '192.0.2.130', traffic: '' }, twins).choices).toEqual([first, second]);

    const at = ownedSubnetPick(other, twins.owners, '')!;
    for (const [twin, node] of [[first, 'e'], [second, 'f']] as const) {
      const pick = ownedSubnetPick(twin, twins.owners, '192.0.2.130')!;
      expect(pick.node).toBe(node);
      expect(pathTraceQuery(at, pick, { protocol: '' })).toMatchObject({ source_node: 'b', destination_node: node, destination: '192.0.2.130' });
      expect(pathTraceQuery(pick, at, { protocol: '' })).toMatchObject({ source_node: node, destination_node: 'b' });
    }
    expect(ownedSubnetPick(subnet('192.0.2.128/25', 'g'), twins.owners, '')).toBeNull();
  });

  it('says when both ends are the same', () => {
    const same = open('192.0.2.5', '192.0.2.5');
    expect(same.picks).toHaveLength(1);
    expect(same.note).toContain('Both ends');
  });
});

describe('the URL of the open trace', () => {
  it('round trips through the picks', () => {
    for (const url of [
      { src: '192.0.2.5', dst: '198.51.100.7', traffic: 'tcp/443' },
      { src: '192.0.2.0/24', dst: 'www.example.com', traffic: 'icmp' },
      { src: '', dst: '198.51.100.7', traffic: '' },
      { src: '192.0.2.5', dst: '', traffic: '' },
    ]) {
      const opened = openTrace(url, map);
      expect(traceUrlOf(opened.picks, parseTraffic(url.traffic), opened.lastKey)).toEqual(url);
    }
  });

  it('has an internet application as the destination whichever end it was picked as', () => {
    expect(traceUrlOf([appPick('YouTube'), addressPick('192.0.2.5')], null, '')).toEqual({ src: '192.0.2.5', dst: 'YouTube', traffic: '' });
    expect(traceUrlOf([appPick('YouTube'), appPick('example.com')], null, '')).toBeNull();
  });

  it('is none for a device pick, no pick or more than two', () => {
    const at = addressPick('192.0.2.5');
    expect(traceUrlOf([at, { key: 'n:1', node: 1, label: 'sw-1' }], null, '')).toBeNull();
    expect(traceUrlOf([], null, '')).toBeNull();
    expect(traceUrlOf([at, at, at], null, '')).toBeNull();
  });
});

it('tells IPv6 addresses from names', () => {
  expect(['2001:db8::1', '::1', '192.0.2.1', '2001:db8::/32'].every(isAddress)).toBe(true);
  expect(['example.com', 'host:80', 'cafe'].some(isAddress)).toBe(false);
});

it('opens a trace from a connected user named in the URL as that user', () => {
  const user = subnet('10.88.0.14/32', 'u', {
    kind: 'user', name: 'Cato Client Lee Park', user: { name: 'Lee Park', email: 'lee.park@example.com', device: '' },
  });
  const opened = openTrace(
    { src: 'lee.park@example.com', dst: '198.51.100.7', traffic: '' },
    { ...map, subnets: [...subnets, user], owners: new Map([...map.owners, [subnetKey(user), 'u']]) },
  );
  expect(opened.picks[0]).toMatchObject({ address: '10.88.0.14', node: 'u', label: 'Lee Park (10.88.0.14) · Site u' });
  expect(traceUrlOf(opened.picks, { protocol: '' }, '')?.src).toBe('10.88.0.14');
});
