// Monitoring > Capacity, interface utilization estimates rendered without a
// DOM at a URL: each interface says why it is listed and opens its detail on
// the device page; statistic and threshold come from the URL, history and
// group from the Capacity toolbar.
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { describe, expect, it, vi } from 'vitest';

import type { InterfaceCapacityResponse } from '@/api/monitoring';

import { InterfaceCapacityPanel } from './InterfaceCapacityPanel';

const asked: { range: string; group?: number | null; threshold: number; stat: string }[] = [];
let response: InterfaceCapacityResponse;

const DATA: InterfaceCapacityResponse = {
  range: '90d',
  stat: 'p95',
  threshold: 80,
  fitted: 12,
  count: 2,
  limit: 50,
  truncated: false,
  interfaces: [
    {
      host_id: 3, hostname: 'core-sw-1', if_index: 9, if_name: 'Gi0/9', if_speed_mbps: 1000, days: 60,
      latest_value: 91, latest_day: '2026-12-13', peak_value: 93, current_value: 90.5, slope_per_day: 0.1,
      reached: true, days_until: 0, date: '2026-12-14',
    },
    {
      host_id: 4, hostname: 'edge-rt-1', if_index: 2, if_name: 'Gi0/2', if_speed_mbps: 100, days: 60,
      latest_value: 59, latest_day: '2026-12-13', peak_value: 62, current_value: 60, slope_per_day: 0.5,
      reached: false, days_until: 40, date: '2027-01-23',
    },
  ],
};

vi.mock('@/api/monitoring', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/monitoring')>()),
  useInterfaceCapacity: (opts: { range: string; group?: number | null; threshold: number; stat: string }) => {
    asked.push(opts);
    return { data: response, isPending: false, error: null };
  },
}));

function render(url = '/monitoring/capacity', range = '90d', groupId: number | null = null): string {
  return renderToStaticMarkup(
    <MemoryRouter initialEntries={[url]}>
      <InterfaceCapacityPanel range={range} groupId={groupId} />
    </MemoryRouter>,
  );
}

describe('InterfaceCapacityPanel', () => {
  it('lists each interface with why it is listed and a link to its detail', () => {
    response = DATA;
    const html = render();
    expect(html).toContain('href="/devices/4/interfaces?if=Gi0%2F2"');
    expect(html).toContain('href="/devices/4"');
    expect(html).toContain('100 Mbps');
    expect(html).toContain(
      'Utilization (95th percentile) at 60% now on the trend, rising 15% / 30 days; the linear trend of the last 90 days reaches the 80% threshold on 2027-01-23, in 40 days.',
    );
    expect(html).toContain('Reached');
    expect(html).toContain('at or over the 80% threshold already');
    expect(html).toContain('2 of 12 interfaces heading for 80%');
    expect((html.match(/class="row-clickable"/g) ?? []).length).toBe(2);
  });

  it('reads statistic and threshold from the URL and history and group from the toolbar', () => {
    response = DATA;
    asked.length = 0;
    render('/monitoring/capacity?if_stat=max&if_threshold=70', '180d', 5);
    expect(asked.at(-1)).toMatchObject({ range: '180d', group: 5, threshold: 70, stat: 'max' });
    render('/monitoring/capacity?if_stat=bogus&if_threshold=abc');
    expect(asked.at(-1)).toMatchObject({ threshold: 80, stat: 'p95' });
  });

  it('says when there is no history yet and when nothing is heading for the threshold', () => {
    response = { ...DATA, fitted: 0, count: 0, interfaces: [] };
    expect(render()).toContain('No interface history to estimate from yet.');
    response = { ...DATA, count: 0, interfaces: [] };
    expect(render()).toContain('No interface is trending toward 80%.');
  });
});
