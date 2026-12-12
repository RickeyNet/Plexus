// Tests of Monitoring > Availability & SLA > Integrations, rendered without a
// DOM at a URL: its own period select (in the URL), one page with no table
// tabs (the state table, the period's outages under it), the search box, the
// filters' empty state, the outages request that leaves what is muted out,
// and the entity detail opened by `?entity=`.
import type { ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { TopologyAvailabilitySummary } from '@/api/monitoring';

import { TopologyAvailabilityPanel } from './TopologyAvailabilityPanel';
import { tunnelEntity } from './topologyEntitiesTesting';

const state = vi.hoisted(() => ({ outageArgs: [] as unknown[] }));

const SUMMARY: TopologyAvailabilitySummary = {
  period_days: 7,
  window_start: '2026-12-01 00:00:00',
  window_end: '2026-12-08 00:00:00',
  entity_count: 2,
  up: 0,
  degraded: 0,
  down: 2,
  unknown: 0,
  muted: 0,
  avg_uptime_pct: 0,
  total_outages: 2,
  orgs: [{ provider: 'meraki', org_ref: 7, org_name: 'Example Org', entity_count: 2 }],
  entities: [tunnelEntity(1), tunnelEntity(2)],
};

vi.mock('@/components/Modal', () => ({
  Modal: ({ title, children }: { title?: string; children: ReactNode }) => (
    <div role="dialog">
      <h3>{title}</h3>
      {children}
    </div>
  ),
}));
vi.mock('@/components/DialogProvider-context', () => ({
  useDialogs: () => ({ alert: vi.fn(), confirm: vi.fn() }),
}));
// An admin: unrestricted, so the Current state table reads no inventory.
vi.mock('@/api/auth', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/auth')>()),
  useAuthStatus: () => ({ data: { role: 'admin' } }),
}));
vi.mock('@/api/compliance', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/compliance')>()),
  useInventoryGroups: () => ({ data: undefined }),
}));
vi.mock('@/api/monitoring', async (importOriginal) => {
  const real = await importOriginal<typeof import('@/api/monitoring')>();
  const idle = { mutate: vi.fn(), mutateAsync: vi.fn(), isPending: false };
  const loaded = (data: unknown) => ({ data, error: null, isPending: false });
  return {
    ...real,
    useTopologyAvailabilitySummary: () => loaded(SUMMARY),
    useTopologyAvailabilityOutages: (args: unknown) => {
      state.outageArgs.push(args);
      return loaded({ outages: [] });
    },
    useTopologyAvailabilityTransitions: () => loaded({ transitions: [] }),
    // The detail is loading: it shows the row the panel read.
    useTopologyEntityDetail: () => ({ data: undefined, error: null, isPending: true }),
    useUnmuteTopologyEntity: () => idle,
    useBulkUnmuteTopologyEntities: () => idle,
  };
});

function render(url = '/monitoring/availability/integrations'): string {
  return renderToStaticMarkup(
    <MemoryRouter initialEntries={[url]}>
      <TopologyAvailabilityPanel />
    </MemoryRouter>,
  );
}

beforeEach(() => {
  state.outageArgs = [];
});

describe('TopologyAvailabilityPanel', () => {
  it('has its own period, 7 days at first, and no table tabs: the outages are under the state table', () => {
    const html = render();
    expect(html).toContain('<label class="text-muted" for="topo-avail-period">Period:</label>');
    expect(html).toMatch(/<option value="7" selected="">Last 7 days<\/option>/);
    expect(html).not.toContain('role="tab"');
    expect(html).toContain('>Tracked<');
    expect(html.indexOf('Select Branch-1 - Partner VPN')).toBeLessThan(html.indexOf('Outages in the last 7 days'));
    expect(html).toContain('Show muted');
    // The sub-tab is the panel: no heading or anchor of its own.
    expect(html).not.toContain('id="topology-availability"');
    // Nor does its text say "entity" (links carry `?entity=`, the words do not).
    expect(html.replace(/<[^>]+>/g, ' ')).not.toMatch(/entit/i);
  });

  it('offers a labelled search over name, site and organization on the Current state table', () => {
    const html = render();
    expect(html).toContain('<label class="text-muted" for="topo-avail-search">Search:</label>');
    expect(html).toMatch(/<input id="topo-avail-search"[^>]*type="search"[^>]*placeholder="Name, site or organization"/);
    expect(html).toContain('aria-label="Select Branch-1 - Partner VPN"');
  });

  it('asks for the outages without what is muted by default', () => {
    render();
    expect(state.outageArgs.at(-1)).toMatchObject({ limit: 200, days: 7, includeMuted: false });
  });

  it('takes the period from the URL, for the outages too', () => {
    const html = render('/monitoring/availability/integrations?days=30');
    expect(html).toMatch(/<option value="30" selected="">Last 30 days<\/option>/);
    expect(state.outageArgs.at(-1)).toMatchObject({ days: 30 });
    expect(html).toContain('Outages in the last 30 days');
  });

  it('lands an old table tab link (`?view=`) on the one page', () => {
    for (const view of ['current', 'outages', 'changes']) {
      const html = render(`/monitoring/availability/integrations?view=${view}`);
      expect(html).toContain('Select Branch-1 - Partner VPN');
      expect(html).toContain('Outages in the last 7 days');
    }
  });

  it('opens the detail of the entity the URL names, with the row it read while it loads', () => {
    const html = render('/monitoring/availability/integrations?entity=meraki%3A7%3Atunnel%3Avpn%3Apeer%3E2');
    expect(html).toContain('role="dialog"');
    expect(html).toContain('<h3>Branch-2 - Partner VPN (tunnel)</h3>');
    expect(render('/monitoring/availability/integrations?entity=bogus')).not.toContain('role="dialog"');
  });

  it('says nothing matches the filters when the state filter leaves none', () => {
    const html = render('/monitoring/availability/integrations?state=muted');
    expect(html).toContain('Nothing matches these filters.');
    expect(html).not.toContain('Select every row listed');
  });
});
