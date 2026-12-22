// The Dashboard's Site Health and Device Type Health panels and their
// flagged-device list, rendered without a DOM with invented data.
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { HealthBucket } from '@/api/dashboard';

import { BucketFlaggedList, HealthRollupPanel } from './SiteHealthPanel';

const state = vi.hoisted(() => ({ buckets: [] as HealthBucket[], asked: [] as [string, number][] }));

vi.mock('@/api/dashboard', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/dashboard')>()),
  useHealthRollup: (by: string, hours: number) => {
    state.asked.push([by, hours]);
    return { data: { buckets: state.buckets }, isPending: false, error: null };
  },
}));
vi.mock('@/lib/timeRange-context', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/timeRange-context')>()),
  useTimeRange: () => ({ range: '7d', setRange: vi.fn() }),
}));

const north: HealthBucket = {
  id: 1,
  name: 'Example North',
  hosts: 4,
  current: { ok: 2, critical: 1, unknown: 1 },
  points: [
    { at: '2026-01-02T00:00:00Z', score: null, hosts: 0 },
    { at: '2026-01-03T00:00:00Z', score: 100, hosts: 3 },
    { at: '2026-01-04T00:00:00Z', score: 66.7, hosts: 3 },
  ],
  flagged: [
    {
      host_id: 7,
      hostname: 'edge-01',
      ip_address: '192.0.2.7',
      state: 'critical',
      since: '2026-01-03T12:00:00Z',
      reason: null,
    },
  ],
};

beforeEach(() => {
  state.buckets = [];
  state.asked = [];
});

describe('HealthRollupPanel', () => {
  it('shows each site with its figure, trend and flagged count', () => {
    state.buckets = [
      north,
      { id: null, name: 'No site', hosts: 1, current: { unknown: 1 }, points: [], flagged: [] },
    ];
    const html = renderToStaticMarkup(<HealthRollupPanel by="site" />);
    expect(state.asked).toEqual([['site', 168]]);
    expect(html).toContain('66.7% (2 of 3)');
    expect(html).toContain('100% healthy at the start, 66.7% at the end');
    expect(html).toContain('Show 1 flagged device at Example North');
    expect(html).toContain('No history');
  });

  it('names mixed device types and offers no list for a type with nothing flagged', () => {
    state.buckets = [
      { ...north, id: 'cisco_ios', name: 'cisco_ios' },
      { id: 'apc_ups', name: 'apc_ups', hosts: 2, current: { ok: 2 }, points: north.points, flagged: [] },
      { id: 'example_os', name: 'example_os', hosts: 1, current: { ok: 1 }, points: [], flagged: [] },
    ];
    const html = renderToStaticMarkup(<HealthRollupPanel by="device_type" />);
    expect(state.asked).toEqual([['device_type', 168]]);
    expect(html).toContain('<td>Cisco IOS</td>');
    expect(html).toContain('<td>APC Smart-UPS</td><td>100% (2 of 2)</td>');
    expect(html).toContain('<td>example_os</td>');
    expect(html).toContain('Show 1 flagged device of type Cisco IOS');
    expect(html.match(/<button/g)).toHaveLength(1);
  });

  it('says so when there is nothing to list', () => {
    expect(renderToStaticMarkup(<HealthRollupPanel by="site" />)).toContain('No polled devices');
  });

  it('lists the devices behind a count', () => {
    const html = renderToStaticMarkup(
      <MemoryRouter>
        <BucketFlaggedList bucket={north} />
      </MemoryRouter>,
    );
    expect(html).toContain('1 flagged device of 4 polled devices.');
    expect(html).toContain('edge-01');
    expect(html).toContain('/devices/7');
  });
});
