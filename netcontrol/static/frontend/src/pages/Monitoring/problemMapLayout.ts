// The small map of an alert or incident (ProblemMap.tsx): which device goes in
// the middle, where the others go, what is down, and the items drawn, with the
// Topology map's own colours, icons, line styles and state marks.
import type { Edge as VisEdge, Node as VisNode } from 'vis-network';

import type { ProblemLink, ProblemNode, ProblemTopology } from '@/api/monitoring';
import type { TopologyEdge, TopologyNode } from '@/api/topology';
import {
  type TopoThemeColors,
  abbreviateInterface,
  edgeProtocolColor,
  edgeProtocolDashes,
  edgeStatusLinkColor,
  nodeColor,
  nodeIconUrl,
  nodeShapeOf,
  nodeSize,
  withBorder,
} from '@/pages/Topology/helpers';
import { type NodeMonitoringMark, type NodeReach, alertBadge, hostMark } from '@/pages/Topology/monitoringOverlay';

/** The protocol of a link that is a manual "depends on" parent (routes/problem_map.py). */
const DEPENDENCY = 'depends-on';
const RING = 170;
/** About how many devices fit round the first ring before it grows. */
const RING_ROOM = 10;

const REACH: Record<string, NodeReach> = { down: 'down', unreachable: 'unreachable', degraded: 'degraded' };

/**
 * The devices in the middle: the given host (the alert's device, the
 * incident's root cause) when drawn, else those the alerts are about.
 */
export function centerNodes(nodes: ProblemNode[], hostId: number | null | undefined): ProblemNode[] {
  const own = hostId == null ? undefined : nodes.find((n) => n.host_id === hostId);
  if (own) return [own];
  const subjects = nodes.filter((n) => n.subject);
  return subjects.length ? subjects : nodes.slice(0, 1);
}

/**
 * A place for every device: the centre ones in the middle, the others on rings
 * by their hops from them, each near the device it hangs off. Devices no link
 * reaches go on an outer ring.
 */
export function problemPositions(
  data: ProblemTopology,
  centers: ProblemNode[],
): Map<number | string, { x: number; y: number }> {
  const near = new Map<number | string, (number | string)[]>();
  for (const { from, to } of data.links) {
    near.set(from, [...(near.get(from) ?? []), to]);
    near.set(to, [...(near.get(to) ?? []), from]);
  }
  const places = new Map<number | string, { x: number; y: number }>();
  const angles = new Map<number | string, number>();
  let radius = 0;
  function place(ids: (number | string)[], wanted: number) {
    radius = Math.max(wanted, radius + (radius ? RING : 0), (RING * ids.length) / RING_ROOM);
    ids.forEach((id, i) => {
      const angle = (2 * Math.PI * i) / ids.length - Math.PI / 2;
      angles.set(id, angle);
      places.set(id, { x: Math.round(radius * Math.cos(angle)), y: Math.round(radius * Math.sin(angle)) });
    });
  }
  let ring = centers.map((n) => n.id);
  if (ring.length === 1) places.set(ring[0], { x: 0, y: 0 });
  else place(ring, RING / 2);
  const seen = new Set(ring);
  while (ring.length) {
    const next: (number | string)[] = [];
    // In the order of the ring inside, so links cross less.
    for (const id of [...ring].sort((a, b) => (angles.get(a) ?? 0) - (angles.get(b) ?? 0))) {
      for (const other of near.get(id) ?? []) {
        if (seen.has(other)) continue;
        seen.add(other);
        next.push(other);
      }
    }
    if (next.length) place(next, RING);
    ring = next;
  }
  const apart = data.nodes.filter((n) => !seen.has(n.id)).map((n) => n.id);
  if (apart.length) place(apart, RING);
  return places;
}

/** The Topology map's state mark and alert badge of a device; null when it has nothing to show. */
export function problemMark(node: ProblemNode): NodeMonitoringMark | null {
  const reach = REACH[node.state] ?? 'up';
  const muted = !!node.suppressed;
  if (node.host_id != null) {
    const mark = hostMark(node.host_id, {
      ...node,
      reachability: reach === 'degraded' ? 'up' : reach,
      down_since: node.down_since ?? null,
      unreachable_behind: node.unreachable_behind ?? [],
      suppressed: muted,
      suppressed_metrics: node.suppressed_metrics ?? [],
      maintenance: node.maintenance ?? [],
    });
    if (reach !== 'degraded') return mark;
  }
  const badge = alertBadge(node);
  if (reach === 'up' && !badge) return null;
  const lines = reach === 'up' ? [] : [`${reach[0].toUpperCase()}${reach.slice(1)}`];
  return { reach, badge, muted, lines, alertsHref: null, alertsLabel: '', detailHref: '', detailLabel: '' };
}

/** What is down, in words (the canvas cannot be read by a screen reader). */
export function downSummary(nodes: ProblemNode[]): string {
  const parts = [
    ['Down', 'down'],
    ['Unreachable', 'unreachable'],
    ['Degraded', 'degraded'],
  ].flatMap(([title, state]) => {
    const names = nodes.filter((n) => n.state === state).map((n) => n.label);
    return names.length ? [`${title}: ${names.join(', ')}`] : [];
  });
  return parts.length ? `${parts.join('. ')}.` : 'No device on this map is reported down.';
}

function asMapNode(node: ProblemNode): TopologyNode {
  return {
    id: node.id,
    label: node.label,
    ip: node.ip,
    device_category: node.device_category,
    in_inventory: node.in_inventory,
  };
}

function visNode(node: ProblemNode, at: { x: number; y: number }, center: boolean, tc: TopoThemeColors): VisNode {
  const raw = asMapNode(node);
  const mark = problemMark(node);
  const ring =
    mark?.reach === 'down'
      ? tc.status.danger
      : mark?.reach === 'degraded'
        ? tc.status.warning
        : mark?.reach === 'unreachable'
          ? tc.status.muted
          : '';
  const base = nodeColor(raw, tc);
  const icon = nodeIconUrl(raw);
  return {
    id: node.id as never,
    x: at.x,
    y: at.y,
    label: node.label,
    title: [node.label, node.ip, ...(mark?.lines ?? [])].filter(Boolean).join('\n'),
    shape: icon ? 'circularImage' : nodeShapeOf(raw),
    image: icon,
    size: nodeSize(raw),
    color: ring ? withBorder(base, ring) : base,
    borderWidth: ring ? 5 : center ? 4 : 1.5,
    font: { color: tc.nodeFont, strokeWidth: 3, strokeColor: tc.nodeFontStroke },
  };
}

function visEdge(link: ProblemLink, tc: TopoThemeColors): VisEdge {
  const edge = { id: '', from: link.from, to: link.to, protocol: link.protocol, status: link.status } as TopologyEdge;
  const depends = link.protocol === DEPENDENCY;
  const down = tc.status.danger;
  const ports = [abbreviateInterface(link.source_interface), abbreviateInterface(link.target_interface)]
    .filter(Boolean)
    .join(' → ');
  const state = [link.down ? 'DOWN' : '', link.critical ? 'CRITICAL' : ''].filter(Boolean).join(' ');
  return {
    id: [link.from, link.to, link.protocol, link.source_interface, link.target_interface].join('|'),
    from: link.from as never,
    to: link.to as never,
    label: state ? `[${state}]` : '',
    title: [depends ? 'Depends on' : ports, state].filter(Boolean).join('\n') || undefined,
    color: link.down
      ? { color: down, highlight: down, hover: down, opacity: 1 }
      : (edgeStatusLinkColor(edge, tc.status) ?? edgeProtocolColor(depends ? 'management' : link.protocol, tc)),
    width: (link.down ? 4 : 2) + (link.critical ? 2 : 0),
    dashes: link.down ? [2, 6] : depends ? [6, 4] : edgeProtocolDashes(link.protocol),
    font: { color: tc.edgeFont, strokeWidth: 3, strokeColor: tc.edgeFontStroke, size: 11 },
  };
}

export function problemItems(data: ProblemTopology, centerHostId: number | null | undefined, tc: TopoThemeColors) {
  const centers = centerNodes(data.nodes, centerHostId);
  const places = problemPositions(data, centers);
  const middle = new Set(centers.map((n) => n.id));
  return {
    nodes: data.nodes.map((n) => visNode(n, places.get(n.id) ?? { x: 0, y: 0 }, middle.has(n.id), tc)),
    edges: data.links.map((l) => visEdge(l, tc)),
  };
}
