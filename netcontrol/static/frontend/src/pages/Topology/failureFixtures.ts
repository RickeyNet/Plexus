// Invented results of the failure simulation, shared by its tests.

import type { FailureImpact, ImpactPath } from '@/api/failure';

export function impactPath(change: Partial<ImpactPath> & Pick<ImpactPath, 'id' | 'after'>): ImpactPath {
  return {
    name: `Path ${change.id}`,
    source: '192.0.2.10',
    destination: '198.51.100.20',
    protocol: 'tcp',
    port: 443,
    before: 'allowed',
    label: 'Lost',
    summary: 'Core 01 has no route left to 198.51.100.20.',
    checked: true,
    rules: [],
    map: { present: { nodes: [1, 2, 4], edges: ['e12', 'e24'] }, simulated: { nodes: [1], edges: [] } },
    ...change,
  };
}

export function impact(change: Partial<FailureImpact> = {}, paths: ImpactPath[] = []): FailureImpact {
  return {
    failed: [{ kind: 'device', node: 2, label: 'Dist 01' }],
    saved_paths: { available: true, checked: 5, not_checked: 0, not_affected: 5 - paths.length, affected: paths },
    services: [],
    sites: [],
    devices: [{ node: 2, host_id: 2, label: 'Dist 01', before: 'up', after: 'down', reason: 'It is failed.' }],
    limited: false,
    left_out: [],
    notes: ['This is the state after the network has settled.'],
    oldest_capture: '2026-12-28T09:10:00Z',
    ...change,
  };
}

/** A path that takes another way round: drawn where it would run. */
export const CHANGED = impactPath({
  id: 12,
  after: 'survives',
  label: 'Survives',
  summary: 'Core 01: static route via Dist 02, read from the configuration.',
  map: { present: { nodes: [1, 2, 4], edges: ['e12', 'e24'] }, simulated: { nodes: [1, 3, 4], edges: ['e13', 'e34'] } },
});

/** A path Plexus cannot decide. */
export const UNDECIDED = impactPath({
  id: 13,
  after: 'unknown',
  label: 'Unknown',
  summary: 'Core 01 learned this route by OSPF and its other paths are not collected. Collect the routing state of a router in area 0.',
  map: { present: { nodes: [1, 2, 5], edges: ['e12', 'e25'] }, simulated: { nodes: [1], edges: [] } },
});

export const LOST = impactPath({ id: 11, after: 'lost' });
