// Tests of Monitoring > Availability & SLA > Integrations, rendered without a
// DOM at a URL: its own period select, the table tabs, the search box, the
// filters' empty state and the outages request that leaves what is muted out.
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
  it('has its own period, 7 days at first, and the same table tabs as the devices', () => {
    const html = render();
    expect(html).toContain('<label class="text-muted" for="topo-avail-period">Period:</label>');
    expect(html).toMatch(/<option value="7" selected="">Last 7 days<\/option>/);
    const tabs = [...html.matchAll(/<button[^>]*role="tab"[^>]*>([^<]+)<\/button>/g)].map((m) => m[1]);
    expect(tabs).toEqual(['Current state', 'Outages', 'State changes']);
    expect(html).toContain('>Tracked<');
    // The sub-tab is the panel: no heading or anchor of its own.
    expect(html).not.toContain('id="topology-availability"');
    expect(html).not.toMatch(/entit/i);
  });

  it('offers a labelled search over name, site and organization on the Current state table', () => {
    const html = render();
    expect(html).toContain('<label class="text-muted" for="topo-avail-search">Search:</label>');
    expect(html).toMatch(/<input id="topo-avail-search"[^>]*type="search"[^>]*placeholder="Name, site or organization"/);
    expect(html).toContain('aria-label="Select Branch-1 - Partner VPN"');
    // Show muted belongs to the Outages table.
    expect(html).not.toContain('Show muted');
  });

  it('asks for the outages without what is muted by default', () => {
    render();
    expect(state.outageArgs.at(-1)).toMatchObject({ limit: 200, days: 7, includeMuted: false });
  });

  it('says nothing matches the filters when the state filter leaves none', () => {
    const html = render('/monitoring/availability/integrations?state=muted');
    expect(html).toContain('Nothing matches these filters.');
    expect(html).not.toContain('Select every row listed');
  });
});
