import { describe, expect, it } from 'vitest';

import type { AlertCorrelation } from '@/api/deployments';

import { correlatedAlerts } from './alertCorrelation';
import { addParent, MAX_PARENTS, parentChoices, parentLabel, parentsChanged, removeParent } from './dependsOn';

const options = [
  { id: 1, label: 'wan-rtr-01' },
  { id: 2, label: 'site-fw-01' },
  { id: 3, label: 'site-srv-01' },
];

describe('depends on field', () => {
  it('offers neither the host itself nor a chosen parent', () => {
    expect(parentChoices(options, [2], 3).map((o) => o.id)).toEqual([1]);
    expect(parentChoices(options, [], null).map((o) => o.id)).toEqual([1, 2, 3]);
  });

  it('adds a parent once, never an invalid id, up to the limit', () => {
    expect(addParent([1], 2)).toEqual([1, 2]);
    expect(addParent([1], 1)).toEqual([1]);
    expect(addParent([1], Number(''))).toEqual([1]);
    expect(addParent([1], Number.NaN)).toEqual([1]);
    const full = Array.from({ length: MAX_PARENTS }, (_, i) => i + 1);
    expect(addParent(full, 99)).toBe(full);
  });

  it('removes a parent', () => {
    expect(removeParent([1, 2], 1)).toEqual([2]);
  });

  it('tells a change from the saved parents regardless of order', () => {
    expect(parentsChanged([1, 2], [2, 1])).toBe(false);
    expect(parentsChanged([1, 2], [1])).toBe(true);
    expect(parentsChanged([], [3])).toBe(true);
    expect(parentsChanged([1], [2])).toBe(true);
  });

  it('labels a parent outside the listing by its id', () => {
    expect(parentLabel(options, 2)).toBe('site-fw-01');
    expect(parentLabel(options, 9)).toBe('host-9');
  });
});

describe('alert correlation through a dead device', () => {
  const base = { alert: {}, related_deployments: [], related_drift_events: [] } as unknown as AlertCorrelation;
  const row = { id: 7, host_id: 4, metric: 'host_down', message: 'Host is down', dedup_key: '4:host_down:status' };

  it('names the root cause of a neighbor alert first', () => {
    expect(correlatedAlerts({ ...base, down_host_alerts: [row], neighbor_alerts: [] })?.title).toMatch(/Root cause/);
  });

  it("lists the neighbors' alerts of a host down alert", () => {
    const found = correlatedAlerts({ ...base, neighbor_alerts: [{ ...row, metric: 'bgp_peer_down' }] });
    expect(found?.rows.map((r) => r.metric)).toEqual(['bgp_peer_down']);
  });

  it('is null without either (an older server sends neither field)', () => {
    expect(correlatedAlerts(base)).toBeNull();
  });
});
