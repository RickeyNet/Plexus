import { describe, expect, it } from 'vitest';

import type { MerakiSubnet, PathDirection, PathHop, PathInterface } from '@/api/meraki';

import { appPick, connectPicks, type PathPick } from './paths';
import {
  destinationAppText,
  hopTitle,
  interfaceLines,
  itemWhere,
  legKey,
  mergeHighlights,
  pathTraceQuery,
  portsText,
  reverseTraceQuery,
  stageLabel,
  statusMark,
  traceEnds,
  traceHighlight,
  traceRoute,
  traceWay,
  uncheckedTraceNote,
  verdictLabel,
} from './pathTrace';

function subnet(cidr: string, node: string, site: string): MerakiSubnet {
  return { org_ref: 1, provider: 'meraki', cidr, name: 'VLAN 10 Data', kind: 'vlan', site_id: site, site_name: site, node_id: node, in_vpn: true };
}

function pick(s: MerakiSubnet, address?: string): PathPick {
  return { key: `s:${address ?? s.cidr}:${s.node_id}`, node: s.node_id, label: `${address ?? s.cidr} · ${s.site_name}`, subnet: s, address };
}

function hop(part: Partial<PathHop>): PathHop {
  return { node: null, edge: null, label: '', site: '', provider: 'meraki', in: '', out: '', status: 'ok', items: [], ...part };
}

const branch = subnet('10.1.10.0/24', 'mx-a', 'Branch 01');
const hub = subnet('10.0.10.0/24', 'hub', 'Hub 01');
const mx: PathPick = { key: 'n:mx-a', node: 'mx-a', label: 'Branch 01 MX' };

describe('interface state of a hop', () => {
  const port: PathInterface = {
    direction: 'out',
    name: 'Vlan11',
    measured: true,
    utilization_pct: 10,
    in_bps: 100_000_000,
    out_bps: 0,
    speed_mbps: 1000,
    in_errors_per_sec: 0,
    out_errors_per_sec: 0,
    in_drops_per_sec: 0,
    out_drops_per_sec: null,
    polled_at: '2026-01-01 00:00:10',
  };

  it('says how busy it is and that it neither errors nor drops', () => {
    const [state] = interfaceLines([port]);
    expect(state.warn).toBe(false);
    expect(state.text).toMatch(/^out Vlan11: 10% used \(in 100(\.0+)? Mbps, out .*\) · errors none · drops none · read /);
  });

  it('warns on errors, drops and a busy interface', () => {
    const [state] = interfaceLines([{ ...port, in_errors_per_sec: 5, out_errors_per_sec: 0.5, out_drops_per_sec: 0.001 }]);
    expect(state.warn).toBe(true);
    expect(state.text).toContain('errors 5.5/s · drops under 0.01/s');
    expect(interfaceLines([{ ...port, utilization_pct: 80 }])[0].warn).toBe(true);
  });

  it('says what was not measured', () => {
    const none = { utilization_pct: null, in_errors_per_sec: null, out_errors_per_sec: null, in_drops_per_sec: null };
    expect(interfaceLines([{ ...port, ...none }])[0].text).toContain('utilization not measured · errors not measured');
    const unread = { ...port, ...none, measured: false };
    expect(interfaceLines([{ ...unread, direction: 'in', name: 'Vlan10' }, unread])).toEqual([
      { text: 'not measured: in Vlan10, out Vlan11', warn: false },
    ]);
    expect(interfaceLines(undefined)).toEqual([]);
  });
});

describe('path trace query', () => {
  it('traces two subnets or addresses, with the typed address and the owners', () => {
    expect(pathTraceQuery(pick(branch, '10.1.10.5'), pick(hub), { protocol: 'tcp', port: 443 })).toEqual({
      source: '10.1.10.5',
      destination: '10.0.10.0/24',
      source_node: 'mx-a',
      destination_node: 'hub',
      protocol: 'tcp',
      port: 443,
    });
    // Any traffic: no protocol, no port.
    expect(pathTraceQuery(pick(branch), pick(hub), { protocol: '' })).toMatchObject({ protocol: '', port: undefined });
  });

  it('does not trace a device or site pick', () => {
    expect(pathTraceQuery(mx, pick(hub), { protocol: '' })).toBeNull();
    expect(pathTraceQuery(pick(hub), mx, { protocol: '' })).toBeNull();
  });

  it('reverses the ends and keeps the traffic', () => {
    const forward = pathTraceQuery(pick(branch, '10.1.10.5'), pick(hub, '10.0.10.20'), { protocol: 'udp', port: 53 })!;
    expect(reverseTraceQuery(forward)).toEqual({
      source: '10.0.10.20',
      destination: '10.1.10.5',
      source_node: 'hub',
      destination_node: 'mx-a',
      protocol: 'udp',
      port: 53,
    });
    expect(traceEnds(reverseTraceQuery(forward)!)).toBe('10.0.10.20 → 10.1.10.5');
    // The same past date both ways.
    expect(reverseTraceQuery({ ...forward, as_of: '2026-01-01T00:00:00Z' })).toMatchObject({ as_of: '2026-01-01T00:00:00Z' });
  });

  it('traces the request as the user named, and the reverse with no user', () => {
    const lan = subnet('192.0.2.0/24', 'mx-a', 'Branch 01');
    const dmz = subnet('198.51.100.0/24', 'hub', 'Hub 01');
    const forward = pathTraceQuery(pick(lan, '192.0.2.10'), pick(dmz, '198.51.100.20'), { protocol: 'tcp', port: 443 }, ' alice@example.com ')!;
    expect(forward).toMatchObject({ source: '192.0.2.10', destination: '198.51.100.20', source_user: 'alice@example.com' });
    expect(traceEnds(forward)).toBe('192.0.2.10 → 198.51.100.20 as user alice@example.com');
    // The reverse is a new connection from the destination, which is not the user's.
    const backward = reverseTraceQuery(forward)!;
    expect(backward).not.toHaveProperty('source_user');
    expect(traceEnds(backward)).toBe('198.51.100.20 → 192.0.2.10');
    // No user, or only blanks: the query carries none.
    expect(pathTraceQuery(pick(lan), pick(dmz), { protocol: '' }, '   ')).not.toHaveProperty('source_user');
    expect(pathTraceQuery(pick(lan), pick(dmz), { protocol: '' })).not.toHaveProperty('source_user');
    // A trace to an internet application is the user's too.
    expect(pathTraceQuery(appPick('YouTube'), pick(lan, '192.0.2.10'), { protocol: '' }, 'example\\alice')).toMatchObject({
      destination_app: 'YouTube',
      source_user: 'example\\alice',
    });
  });

  it('says which end to add as a subnet', () => {
    expect(uncheckedTraceNote(pick(hub), mx)).toBe(
      'Routes, policies and NAT are checked only between two subnets or IP addresses: ' +
        'add Branch 01 MX with the subnet box instead (one of its subnets, or an IP address).',
    );
    expect(uncheckedTraceNote(mx, pick(hub))).toContain('add Branch 01 MX with the subnet box');
    // Traced legs, and legs between two devices, need no note.
    expect(uncheckedTraceNote(pick(branch), pick(hub))).toBeNull();
    expect(uncheckedTraceNote(mx, { key: 'n:hub', node: 'hub', label: 'Hub 01 MX' })).toBeNull();
  });
});

describe('path trace display', () => {
  it('names hops with their site, ingress and egress', () => {
    expect(hopTitle(hop({ node: 'hub', label: 'Hub 01 MX', site: 'Hub 01', in: 'AutoVPN from Branch 01', out: 'VLAN 20' }), 2)).toBe(
      '3. Hub 01 MX · Hub 01 · in AutoVPN from Branch 01 → out VLAN 20',
    );
    expect(hopTitle(hop({ node: 'mx-a', label: 'Branch 01 MX', site: 'Branch 01', in: 'VLAN 10' }), 0)).toBe('1. Branch 01 MX · Branch 01 · in VLAN 10');
    expect(hopTitle(hop({ label: 'Internet', provider: 'internet', out: 'wan1' }), 1)).toBe('2. Internet · out wan1');
    expect(hopTitle(hop({ label: 'Prod VPC', site: 'Prod VPC' }), 4)).toBe('5. Prod VPC');
  });

  it('labels stages, statuses and verdicts', () => {
    expect(['policy', 'acl', 'security_group', 'nat', 'route', 'link', 'note'].map(stageLabel)).toEqual([
      'Policy',
      'ACL',
      'Security group',
      'NAT',
      'Route',
      'Link',
      'Note',
    ]);
    expect(['ok', 'blocked', 'partial', 'unknown', 'info'].map((s) => statusMark(s).mark)).toEqual(['✓', '✕', '◐', '?', 'i']);
    expect(statusMark('blocked').color).toBe('var(--danger)');
    expect(statusMark('info').color).toBe('var(--text-muted)');
    expect(['allowed', 'blocked', 'unreachable', 'partial', 'unknown'].map((v) => verdictLabel(v).label)).toEqual([
      'Allowed',
      'Blocked',
      'No path',
      'Allowed in part',
      'Check incomplete',
    ]);
    expect(verdictLabel('allowed').color).toBe('var(--success)');
  });

  it('lists the hops of a direction on one line, marking those not ok', () => {
    const blocked: PathDirection = {
      verdict: 'blocked',
      summary: 'Blocked at Hub 02 MX.',
      hops: [
        hop({ node: 1049, label: 'Branch 01 MX' }),
        hop({ node: 1000, edge: 7, label: 'Hub 01 MX' }),
        hop({ node: 1001, edge: 8, label: 'Hub 02 MX', status: 'blocked' }),
      ],
    };
    expect(traceRoute(blocked)).toBe('Branch 01 MX → Hub 01 MX → Hub 02 MX ✕ (3 hops)');
    // The Internet pseudo hop has no node; one hop is "1 hop".
    expect(traceRoute({ verdict: 'unknown', summary: '', hops: [hop({ status: 'unknown' })] })).toBe('Internet ? (1 hop)');
    expect(
      traceRoute({ verdict: 'allowed', summary: '', hops: [hop({ node: 'mx-a', label: 'Branch 01 MX' }), hop({ label: 'Internet' }), hop({ node: 'hub' })] }),
    ).toBe('Branch 01 MX → Internet → hub (3 hops)');
    expect(traceRoute({ verdict: 'unknown', summary: '', hops: [] })).toBeNull();
    expect(traceRoute(undefined)).toBeNull();
  });

  it('names where an item looked without repeating the rule its text names', () => {
    const item = { stage: 'policy' as const, status: 'blocked' as const, where: 'Layer 3 firewall rules', text: 'Rule 2 (deny any): denies it.' };
    expect(itemWhere({ ...item, rule: 2 })).toBe('Layer 3 firewall rules');
    expect(itemWhere({ ...item, rule: null })).toBe('Layer 3 firewall rules');
    expect(itemWhere(item)).toBe('Layer 3 firewall rules');
  });

  it('spells a direction out as a plain way for the asymmetry sentence', () => {
    const hops = [hop({ node: 'mx-a', label: 'Branch 01 MX' }), hop({ label: 'Internet' }), hop({ node: 'hub', status: 'blocked' })];
    expect(traceWay({ verdict: 'allowed', summary: '', hops })).toBe('Branch 01 MX → Internet → hub');
    expect(traceWay({ verdict: 'unknown', summary: '', hops: [] })).toBe('');
    expect(traceWay(undefined)).toBe('');
  });

  it('says which ports are let through, in the server words or from the lists', () => {
    const sent = { allowed: { tcp: '443' }, partial: {}, unknown: {}, text: 'allowed tcp 443' };
    expect(portsText(sent)).toBe('allowed tcp 443');
    // Without the server's sentence the same line is built from the lists; icmp has no ports.
    expect(portsText({ allowed: { tcp: '80, 443', udp: '53', icmp: 'any' }, partial: { tcp: '8000-8080' }, unknown: { udp: '1-1023' }, text: '' })).toBe(
      'allowed tcp 80, 443 · udp 53 · icmp; in part tcp 8000-8080; not decided udp 1-1023',
    );
    expect(portsText({ allowed: {}, partial: {}, unknown: { tcp: 'any', udp: 'any', icmp: 'any' }, text: '' })).toBe(
      'allowed none; not decided tcp any · udp any · icmp',
    );
    expect(portsText({ allowed: {}, partial: {}, unknown: {}, text: '' })).toBe('allowed none');
    expect(portsText(null)).toBeNull();
    expect(portsText(undefined)).toBeNull();
  });
});

describe('path trace on the map', () => {
  const request: PathDirection = {
    verdict: 'allowed',
    summary: '',
    hops: [
      hop({ node: 'mx-a', label: 'Branch 01 MX' }),
      hop({ node: 'hub', edge: 'vpn-a', label: 'Hub 01 MX' }),
      hop({ node: null, edge: null, label: 'Internet', provider: 'internet' }),
      hop({ node: 12, edge: 42, label: 'core-sw' }),
    ],
  };

  it('highlights the hops and the links taken into them', () => {
    const lit = traceHighlight(request);
    expect([...lit.nodeIds]).toEqual(['mx-a', 'hub', 12]);
    expect([...lit.edgeIds]).toEqual(['vpn-a', 42]);
    expect(traceHighlight(undefined).nodeIds.size).toBe(0);
  });

  it('replaces the drawn path of a traced leg, and keeps it for the others', () => {
    const edges = [
      { id: 'vpn-a', from: 'mx-a', to: 'hub', protocol: 'vpn', status: '' },
      { id: 'vpn-b', from: 'mx-b', to: 'hub', protocol: 'vpn', status: '' },
      { id: 'lan-b', from: 'mx-b', to: 'sw-b', protocol: 'lldp', status: '' },
    ];
    const far = subnet('10.2.10.0/24', 'mx-b', 'Branch 02');
    const sw: PathPick = { key: 'n:sw-b', node: 'sw-b', label: 'sw-b' };
    const picks = [pick(branch), pick(far), sw];
    const result = connectPicks(picks, edges);
    const traced = result.legs[0];
    const lit = mergeHighlights(picks, result.legs, {
      [legKey(traced)]: { nodeIds: new Set(['mx-a', 'other-hub', 'mx-b']), edgeIds: new Set(['vpn-x', 'vpn-y']) },
    });
    // The trace went over another hub; the two legs to sw-b keep their drawn paths.
    expect([...lit.nodeIds].sort()).toEqual(['hub', 'mx-a', 'mx-b', 'other-hub', 'sw-b']);
    expect([...lit.edgeIds].sort()).toEqual(['lan-b', 'vpn-a', 'vpn-b', 'vpn-x', 'vpn-y']);
    // A trace with no hops (pending, failed, not placed) keeps the drawn path.
    const plain = mergeHighlights(picks, result.legs, { [legKey(traced)]: { nodeIds: new Set(), edgeIds: new Set() } });
    expect([...plain.nodeIds].sort()).toEqual(['hub', 'mx-a', 'mx-b', 'sw-b']);
    expect([...plain.edgeIds].sort()).toEqual(['lan-b', 'vpn-a', 'vpn-b']);
  });
});

describe('a trace to an internet application', () => {
  const lan = subnet('192.0.2.0/24', 'mx-a', 'Branch 01');
  const dmz = subnet('198.51.100.0/24', 'hub', 'Hub 01');
  const app = appPick('YouTube');

  it('sends the application in place of the destination, whichever end it was picked as', () => {
    const query = { source: '192.0.2.10', source_node: 'mx-a', destination_app: 'YouTube', protocol: 'tcp', port: 443 };
    expect(pathTraceQuery(pick(lan, '192.0.2.10'), app, { protocol: 'tcp', port: 443 })).toEqual(query);
    expect(pathTraceQuery(app, pick(lan, '192.0.2.10'), { protocol: 'tcp', port: 443 })).toEqual(query);
    const q = pathTraceQuery(pick(lan), app, { protocol: '' })!;
    expect(q).not.toHaveProperty('destination');
    expect(q).not.toHaveProperty('destination_node');
    expect(traceEnds(q)).toBe('192.0.2.0/24 → YouTube');
    // It has no reverse: an application is only a destination.
    expect(reverseTraceQuery(q)).toBeNull();
  });

  it('is not traced from a device or another application', () => {
    expect(pathTraceQuery(mx, app, { protocol: '' })).toBeNull();
    expect(pathTraceQuery(app, appPick('example.com'), { protocol: '' })).toBeNull();
    expect(uncheckedTraceNote(mx, app)).toBe(
      'YouTube is traced from a subnet or IP address: add Branch 01 MX with the subnet box instead (one of its subnets, or an IP address).',
    );
    expect(uncheckedTraceNote(app, appPick('example.com'))).toContain('Two applications or domains');
    expect(uncheckedTraceNote(pick(lan), app)).toBeNull();
  });

  it('leaves the query between two subnets as it was', () => {
    const picks = [pick(lan, '192.0.2.10'), app, pick(dmz)];
    const result = connectPicks(picks, [{ id: 'vpn-a', from: 'mx-a', to: 'hub', protocol: 'vpn', status: '' }]);
    const queries = result.legs.map((leg) => pathTraceQuery(leg.from, leg.to, { protocol: 'udp', port: 53 }));
    expect(queries[2]).toMatchObject({ source: '198.51.100.0/24', destination_app: 'YouTube' });
    expect(queries[1]).toEqual({
      source: '192.0.2.10',
      destination: '198.51.100.0/24',
      source_node: 'mx-a',
      destination_node: 'hub',
      protocol: 'udp',
      port: 53,
    });
    expect(queries[0]).toMatchObject({ source: '192.0.2.10', destination_app: 'YouTube' });
    // The application adds no device to the map highlight.
    const lit = mergeHighlights(picks, result.legs, {});
    expect([...lit.nodeIds].sort()).toEqual(['hub', 'mx-a']);
  });

  it('describes the application the server resolved', () => {
    expect(destinationAppText({ name: 'YouTube', domain: 'youtube.com', address: '203.0.113.10', categories: ['Video streaming'] })).toBe(
      'YouTube · youtube.com at 203.0.113.10 · categories: Video streaming',
    );
    expect(destinationAppText({ name: 'example.com', domain: 'example.com', address: null, categories: [] })).toBe(
      'example.com · address not known',
    );
  });
});
