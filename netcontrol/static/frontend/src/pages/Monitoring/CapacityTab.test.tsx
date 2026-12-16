// Monitoring > Capacity, rendered without a DOM at a URL: each device of the
// threshold estimates links to its page, says why it is listed (value now,
// threshold, projected date, history) and opens its metric chart on the
// device page; metric, history and threshold come from the URL.
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { describe, expect, it, vi } from 'vitest';

import type { CapacityPlanningResponse } from '@/api/monitoring';

import { CapacityTab } from './CapacityTab';

const asked: { metric?: string; range?: string; threshold?: number | null }[] = [];

const DATA: CapacityPlanningResponse = {
  metric: 'cpu_percent',
  range: '90d',
  count: 2,
  data: [
    { host_id: 3, hostname: 'core-sw-1', period_start: '2026-12-01 00:00:00', val_avg: 60 },
    { host_id: 4, hostname: 'edge-rt-1', period_start: '2026-12-01 00:00:00', val_avg: 40 },
  ],
  per_host: [
    {
      host_id: 3,
      hostname: 'core-sw-1',
      trend: { slope: 0.3, intercept: 60 },
      projection: [],
      threshold_eta: { date: '2027-01-15', days_until: 34, current_value: 72 },
    },
    { hostname: 'retired-1', trend: null, projection: [], threshold_eta: { date: '2027-02-01', days_until: 51, current_value: 70 } },
  ],
};

vi.mock('@/lib/echart', () => ({ TimeSeriesChart: () => null }));
vi.mock('@/api/compliance', () => ({ useInventoryGroups: () => ({ data: [] }) }));
vi.mock('@/api/monitoring', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/monitoring')>()),
  useCapacityPlanning: (opts: { metric: string; range: string; threshold: number | null }) => {
    asked.push(opts);
    return { data: DATA, isPending: false, error: null };
  },
}));
vi.mock('./DhcpPoolsPanel', () => ({ DhcpPoolsPanel: () => null }));
vi.mock('./QosTopDropsPanel', () => ({ QosTopDropsPanel: () => null }));
vi.mock('./InterfaceCapacityPanel', () => ({ InterfaceCapacityPanel: () => null }));

function render(url = '/monitoring/capacity'): string {
  return renderToStaticMarkup(
    <MemoryRouter initialEntries={[url]}>
      <CapacityTab />
    </MemoryRouter>,
  );
}

describe('CapacityTab', () => {
  it('links each device to its page and says why it is listed', () => {
    const html = render();
    expect(html).toContain('href="/devices/3"');
    expect(html).toContain(
      'CPU % at 72% now, under the 80% threshold; the linear trend of the last 90 days reaches it on 2027-01-15, in 34 days.',
    );
  });

  it('opens the metric chart on the device page; a row with no host opens nothing', () => {
    const html = render();
    expect(html).toContain('href="/devices/3?metric=cpu_percent"');
    expect(html).toContain('CPU % chart of core-sw-1');
    expect(html).toContain('retired-1');
    expect((html.match(/class="row-clickable"/g) ?? []).length).toBe(1);
  });

  it('reads metric, history and threshold from the URL, so Back returns to the same view', () => {
    asked.length = 0;
    const html = render('/monitoring/capacity?metric=memory_percent&range=180d&threshold=85');
    expect(asked.at(-1)).toMatchObject({ metric: 'memory_percent', range: '180d', threshold: 85 });
    expect(html).toContain('href="/devices/3?metric=memory_percent"');
    expect(html).toContain('the linear trend of the last 180 days');
  });

  it('a cleared threshold stays cleared; a bad metric falls back to CPU', () => {
    asked.length = 0;
    expect(render('/monitoring/capacity?threshold=none')).toContain('No threshold set');
    expect(asked.at(-1)).toMatchObject({ threshold: null });
    render('/monitoring/capacity?metric=bogus');
    expect(asked.at(-1)).toMatchObject({ metric: 'cpu_percent', threshold: 80 });
  });
});
