import { describe, expect, it } from 'vitest';

import type { PathHop } from '@/api/serviceMonitoring';
import type { TopologyEdge, TopologyNode } from '@/api/topology';

import { placeHops, runHighlight } from './runHops';

const hop = (ttl: number, address: string | null, host_id: number | null = null): PathHop => ({ ttl, address, host_id, hostname: null, rtt_ms: null, loss_pct: null });
const node = (id: number | string, ip: string) => ({ id, label: String(id), ip, in_inventory: typeof id === 'number' }) as TopologyNode;
const edge = (id: string, from: number | string, to: number | string) => ({ id, from, to }) as TopologyEdge;

const nodes = [node(1, '192.0.2.1'), node(2, '192.0.2.2'), node(3, '192.0.2.3'), node('mx', '198.51.100.1'), node('x1', '203.0.113.1'), node('x2', '203.0.113.1')];
// 1 - 2 (a switch that answers no traceroute) - 3 - mx
const edges = [edge('e12', 1, 2), edge('e23', 2, 3), edge('e3mx', 3, 'mx')];

describe('a run on the map', () => {
  it('places a hop by its inventory host, else by the one device with its address', () => {
    const placed = placeHops([hop(1, '10.0.0.1', 1), hop(2, '198.51.100.1'), hop(3, '203.0.113.1'), hop(4, null), hop(5, '10.0.0.9', 99)], nodes);
    expect(placed.map((p) => p.node?.id ?? null)).toEqual([1, 'mx', null, null, null]);
  });

  it('joins hops in a row over the links between them', () => {
    const shown = runHighlight(placeHops([hop(1, 'a', 1), hop(2, 'b', 3)], nodes), edges);
    expect([...shown.nodeIds].sort()).toEqual([1, 2, 3]);
    expect([...shown.edgeIds].sort()).toEqual(['e12', 'e23']);
  });

  it('draws nothing across a hop that is not on the map', () => {
    const shown = runHighlight(placeHops([hop(1, 'a', 1), hop(2, null), hop(3, '198.51.100.1')], nodes), edges);
    expect([...shown.nodeIds]).toEqual([1, 'mx']);
    expect(shown.edgeIds.size).toBe(0);
  });
});
