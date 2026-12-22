// The DHCP pools panel, rendered without a DOM at a URL: a pool's device
// links to its page, a pool over a threshold says which one and since when,
// and the pool's history opens by URL (`?pool=<id>`); search and level come
// from the URL too.
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { describe, expect, it, vi } from 'vitest';

import type { DhcpPool, DhcpPoolList } from '@/api/dhcpPools';

import { DhcpPoolsPanel } from './DhcpPoolsPanel';

const base: DhcpPool = {
  id: 1,
  source: 'cisco_ios',
  source_label: 'Cisco IOS',
  host_id: 3,
  hostname: 'branch-rtr-1',
  dhcp_server_id: null,
  device_name: 'branch-rtr-1',
  site: '',
  pool_name: 'DATA',
  subnet: '192.0.2.0/24',
  address_range: '',
  vlan: '',
  size: 200,
  used: 190,
  free: 10,
  utilization_pct: 95,
  level: 'critical',
  level_since: null,
  first_seen_at: null,
  last_seen_at: null,
};

const LIST: DhcpPoolList = {
  pools: [
    base,
    { ...base, id: 2, host_id: null, hostname: '', device_name: 'dhcp-srv-1', pool_name: 'GUEST', subnet: '198.51.100.0/24', utilization_pct: 20, used: 40, free: 160, level: 'ok' },
  ],
  thresholds: { enabled: true, warning_pct: 80, critical_pct: 90, min_free: 5, min_size: 4, hysteresis_pct: 5 },
};

const historyFor: (number | null)[] = [];

vi.mock('@/lib/echart', () => ({ TimeSeriesChart: () => 'chart' }));
vi.mock('@/api/dhcpPools', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/dhcpPools')>()),
  useDhcpPools: () => ({ data: LIST, isPending: false, error: null }),
  useDhcpPoolHistory: (id: number | null) => {
    historyFor.push(id);
    return { data: { samples: [{ at: '2026-12-01 10:00:00', size: 200, used: 190, free: 10, utilization_pct: 95 }] }, isPending: false, error: null };
  },
}));

function render(url = '/monitoring/capacity'): string {
  return renderToStaticMarkup(
    <MemoryRouter initialEntries={[url]}>
      <DhcpPoolsPanel />
    </MemoryRouter>,
  );
}

describe('DhcpPoolsPanel', () => {
  it('links an inventory device to its page; a server not in inventory is text', () => {
    const html = render();
    expect(html).toMatch(/<a href="\/devices\/3"[^>]*>branch-rtr-1<\/a>/);
    expect(html).toContain('dhcp-srv-1');
    expect(html).not.toContain('href="/devices/null"');
  });

  it('says why a pool is at its level, and nothing for an OK pool', () => {
    const html = render();
    expect(html).toContain('95.0% used, at or over the critical 90%');
    expect(html).not.toContain('20.0% used');
  });

  it('opens a pool history by URL', () => {
    historyFor.length = 0;
    expect(render()).not.toContain('chart');
    const html = render('/monitoring/capacity?pool=1');
    expect(historyFor).toEqual([1]);
    expect(html).toContain('DATA (192.0.2.0/24) on branch-rtr-1');
    expect(html).toContain('chart');
    expect(render('/monitoring/capacity?pool=99')).toContain('That pool is gone');
  });

  it('filters by the level and search in the URL', () => {
    const critical = render('/monitoring/capacity?dhcp_level=critical');
    expect(critical).toContain('branch-rtr-1');
    expect(critical).not.toContain('GUEST');
    expect(render('/monitoring/capacity?dhcp_q=guest')).not.toContain('>DATA (');
  });
});
