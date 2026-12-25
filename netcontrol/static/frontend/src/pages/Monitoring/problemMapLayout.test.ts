// Where the problem map puts devices and which marks it draws (problemMapLayout.ts).
import { describe, expect, it } from 'vitest';

import type { ProblemNode, ProblemTopology } from '@/api/monitoring';

import { centerNodes, problemMark, problemPositions } from './problemMapLayout';

const node = (id: number, fields: Partial<ProblemNode> = {}): ProblemNode => ({
  id, host_id: id, label: `device-${id}`, ip: '', device_category: '', in_inventory: true, distance: 1,
  affected: false, subject: false, state: 'up', alerts_open: 0, alerts_open_worst: null,
  alerts_acked: 0, alerts_acked_worst: null, ...fields,
});

describe('problem map layout', () => {
  const nodes = [node(1, { subject: true }), node(2), node(3), node(4)];
  const link = (from: number, to: number) => ({
    from, to, protocol: 'cdp', source_interface: '', target_interface: '', status: '', down: false, critical: false,
  });
  const data: ProblemTopology = { nodes, links: [link(1, 2), link(2, 3)], total: 4, limit: 150, truncated: false, omitted: 0, changes: [], changes_total: 0, changes_hours: 24 };

  it('puts the affected device in the middle and the others further out by hops', () => {
    const places = problemPositions(data, centerNodes(nodes, 1));
    const radius = (id: number) => Math.hypot(places.get(id)!.x, places.get(id)!.y);
    expect(places.get(1)).toEqual({ x: 0, y: 0 });
    expect(radius(2)).toBeLessThan(radius(3));
    expect(radius(3)).toBeLessThan(radius(4));
  });

  it('falls back to the devices the alerts are about when the host is not drawn', () => {
    expect(centerNodes(nodes, 99).map((n) => n.id)).toEqual([1]);
  });

  it('marks what is down and nothing on a healthy device', () => {
    expect(problemMark(node(1))).toBeNull();
    expect(problemMark(node(1, { state: 'down' }))?.reach).toBe('down');
    expect(problemMark(node(1, { state: 'degraded' }))?.reach).toBe('degraded');
    expect(problemMark(node(1, { id: 'entity:x:1:a', host_id: null, state: 'down' }))?.reach).toBe('down');
  });
});
