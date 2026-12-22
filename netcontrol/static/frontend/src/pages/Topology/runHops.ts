// A path test run on the map: which device each hop that answered is, and
// what the map highlights for the run.

import type { PathHop } from '@/api/serviceMonitoring';
import type { TopologyEdge, TopologyNode } from '@/api/topology';

import type { TraceHighlight } from './pathTrace';
import { connectEndpoints, type NodeId } from './paths';

export interface PlacedHop {
  hop: PathHop;
  /** The map device of the hop; null when it did not answer or is on no device of the map. */
  node: TopologyNode | null;
}

/**
 * Each hop with its map device: the inventory host the server matched the
 * address to, else the one device whose own address it is.
 */
export function placeHops(hops: readonly PathHop[], nodes: readonly TopologyNode[]): PlacedHop[] {
  const byId = new Map<NodeId, TopologyNode>(nodes.map((n) => [n.id, n]));
  return hops.map((hop) => {
    const host = hop.host_id != null ? byId.get(hop.host_id) : undefined;
    if (host || !hop.address) return { hop, node: host ?? null };
    const same = nodes.filter((n) => n.ip === hop.address);
    return { hop, node: same.length === 1 ? same[0] : null };
  });
}

/**
 * What the map highlights for a run: the devices its hops are, and between
 * two hops in a row the shortest way over the links that are up (the switches
 * between two routers answer no traceroute). Nothing is drawn across a hop
 * that is not on the map.
 */
export function runHighlight(placed: readonly PlacedHop[], edges: TopologyEdge[]): TraceHighlight {
  const nodeIds = new Set<NodeId>();
  const edgeIds = new Set<NodeId>();
  placed.forEach(({ hop, node }, i) => {
    if (!node) return;
    nodeIds.add(node.id);
    const next = placed[i + 1];
    if (!next?.node || next.node.id === node.id || next.hop.ttl !== hop.ttl + 1) return;
    const way = connectEndpoints([node.id, next.node.id], edges);
    for (const id of way.nodeIds) nodeIds.add(id);
    for (const id of way.edgeIds) edgeIds.add(id);
  });
  return { nodeIds, edgeIds };
}
