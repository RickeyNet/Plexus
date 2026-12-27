// Tests of Monitoring > Availability & SLA > Devices, rendered without a DOM
// at a URL: one page with no table tabs (the state table, the period's
// outages under it), the period and group in the URL, an old `?view=` link
// landing on it, and a device's outages and state changes opened by `?host=`.
import type { ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { availabilityExportPath } from '@/api/monitoring';

import { AvailabilityTab } from './AvailabilityTab';

const state = vi.hoisted(() => ({ calls: [] as { hook: string; args: unknown[] }[] }));

vi.mock('@/components/Modal', () => ({
  Modal: ({ title, children }: { title?: string; children: ReactNode }) => (
    <div role="dialog">
      <h3>{title}</h3>
      {children}
    </div>
  ),
}));
vi.mock('@/api/compliance', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/compliance')>()),
  useInventoryGroups: () => ({ data: [{ id: 4, name: 'site-a' }] }),
}));
vi.mock('@/api/monitoring', async (importOriginal) => {
  const real = await importOriginal<typeof import('@/api/monitoring')>();
  const loaded = (data: unknown) => ({ data, error: null, isPending: false });
  return {
    ...real,
    useMonitoringSummary: () => loaded({ off_hosts: 3 }),
    useAvailabilitySummary: (...args: unknown[]) => {
      state.calls.push({ hook: 'summary', args });
      return loaded({
        host_count: 2,
        currently_down: 1,
        avg_uptime_pct: 99,
        total_outages: 1,
        hosts: [
          { host_id: 1, hostname: 'core-sw-1', ip_address: '192.0.2.10', uptime_pct: 98, unknown_seconds: 7200, current_state: 'offline', outage_count: 1 },
          { host_id: 2, hostname: 'edge-rt-1', ip_address: '192.0.2.11', uptime_pct: 100, current_state: 'online', outage_count: 0 },
        ],
      });
    },
    useAvailabilityOutages: (args: { hostId?: number }) => {
      state.calls.push({ hook: 'outages', args: [args] });
      return loaded({
        outages: [
          { id: 7, host_id: 1, hostname: 'core-sw-1', entity_type: 'interface', entity_id: 'Gi1/0/1', down_at: '2026-12-01 10:00:00', up_at: null },
        ],
      });
    },
    useAvailabilityTransitions: (args: unknown) => {
      state.calls.push({ hook: 'transitions', args: [args] });
      return loaded({
        transitions: [
          { id: 9, host_id: 1, hostname: 'core-sw-1', entity_type: 'host', old_state: 'up', new_state: 'down', transition_at: '2026-12-01 10:00:00' },
        ],
      });
    },
  };
});

function render(url = '/monitoring/availability'): string {
  return renderToStaticMarkup(
    <MemoryRouter initialEntries={[url]}>
      <AvailabilityTab />
    </MemoryRouter>,
  );
}

beforeEach(() => {
  state.calls = [];
});

describe('devices with monitoring Off', () => {
  it('are counted for all groups only', () => {
    expect(render()).toContain('Not monitored');
    expect(render('/monitoring/availability?group=4')).not.toContain('Not monitored');
  });
});

describe('AvailabilityTab', () => {
  it('shows the time with no known state beside the uptime, "-" when there was none', () => {
    const html = render();
    expect(html).toContain('>Unknown</th>');
    expect(html).toContain('>2h 0m</td>');
    expect(html).toMatch(/100\.00%<\/td><td[^>]*>-<\/td>/);
  });

  it('is one page with no table tabs: the state table, the outages of the period under it', () => {
    const html = render();
    expect(html).not.toContain('role="tab"');
    expect(html.indexOf('edge-rt-1')).toBeLessThan(html.indexOf('Outages in the last 7 days'));
    expect(html).toContain('<td>interface Gi1/0/1</td>');
    expect(html).not.toContain('role="dialog"');
  });

  it('links each device name to its page and makes each row open its availability', () => {
    const html = render();
    expect(html).toContain('<a href="/devices/1" data-discover="true">core-sw-1</a>');
    expect(html.match(/<tr class="row-clickable" tabindex="0">/g)).toHaveLength(3);
  });

  it('takes the period and the group from the URL', () => {
    const html = render('/monitoring/availability?days=30&group=4');
    expect(html).toMatch(/<option value="30" selected="">Last 30 days<\/option>/);
    expect(html).toMatch(/<option value="4" selected="">/);
    expect(state.calls.find((c) => c.hook === 'summary')?.args).toEqual([4, 30]);
  });

  it('offers the list as a CSV file for the period and group shown', () => {
    const html = render('/monitoring/availability?days=30&group=4');
    expect(html).toContain('href="/api/availability/summary/export?group_id=4&amp;days=30"');
    expect(html).toContain('download="availability.csv"');
    expect(render()).toContain('href="/api/availability/summary/export?days=7"');
    expect(availabilityExportPath(null, 90)).toBe('/api/availability/summary/export?days=90');
  });

  it('lands an old table tab link (`?view=`) on the one page', () => {
    for (const view of ['current', 'outages', 'changes']) {
      const html = render(`/monitoring/availability?view=${view}`);
      expect(html).toContain('edge-rt-1');
      expect(html).toContain('Outages in the last 7 days');
    }
  });

  it('opens the outages and state changes of the device the URL names, over the period', () => {
    const html = render('/monitoring/availability?host=1&days=90');
    expect(html).toContain('<h3>Availability: core-sw-1</h3>');
    expect(html).toMatch(/<option value="90" selected="">Last 90 days<\/option>/);
    expect(html).toContain('State changes (90d)');
    expect(html).toContain('href="/monitoring/availability/sla?host=1"');
    expect(state.calls.filter((c) => c.hook === 'transitions').map((c) => c.args[0])).toContainEqual({
      hostId: 1,
      days: 90,
      limit: 200,
    });
  });
});
