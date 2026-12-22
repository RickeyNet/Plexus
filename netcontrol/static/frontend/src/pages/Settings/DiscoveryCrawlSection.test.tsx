import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { describe, expect, it } from 'vitest';

import type { CrawlConfig, CrawlFind, CrawlSettingsResponse } from '@/api/discoveryCrawl';

import { DiscoveryCrawlFinds, DiscoveryCrawlSettings } from './DiscoveryCrawlSection';
import { crawlDraft, crawlSummaryText, snmpAnsweredLabel } from './discoveryCrawl';

const CONFIG: CrawlConfig = {
  enabled: true,
  interval_hours: 24,
  seed_host_ids: [1, 2],
  seed_hosts: [
    { id: 1, hostname: 'core-sw-01', ip_address: '192.0.2.1' },
    { id: 2, hostname: '', ip_address: '192.0.2.2' },
  ],
  seed_group_ids: [7],
  max_hops: 2,
  address_ranges: ['192.0.2.0/24'],
  max_devices: 200,
};

const FIND: CrawlFind = {
  id: 11,
  ip_address: '192.0.2.10',
  hostname: 'access-sw-03',
  platform: 'cisco C9200',
  protocol: 'cdp',
  seen_from_host_id: 1,
  seen_from_name: 'core-sw-01',
  seen_from_ip: '192.0.2.1',
  local_interface: 'Gi1/0/48',
  remote_interface: 'Gi0/1',
  hops: 1,
  snmp_answered: 1,
  status: 'new',
  added_host_id: null,
  first_seen: '2026-12-01T10:00:00Z',
  last_seen: '2026-12-01T10:00:00Z',
};

function render(node: React.ReactNode, data: Record<string, unknown>): string {
  const client = new QueryClient();
  for (const [key, value] of Object.entries(data)) client.setQueryData(JSON.parse(key), value);
  return renderToStaticMarkup(
    <QueryClientProvider client={client}>
      <MemoryRouter>{node}</MemoryRouter>
    </QueryClientProvider>,
  );
}

describe('discovery crawl helpers', () => {
  it('names seed devices by hostname, else address', () => {
    expect(crawlDraft(CONFIG).seed_hosts).toEqual(['core-sw-01', '192.0.2.2']);
  });

  it('sums up the last crawl', () => {
    expect(crawlSummaryText({ running: false })).toBe('');
    expect(crawlSummaryText({ running: true })).toContain('running');
    const text = crawlSummaryText({
      running: false,
      ok: true,
      finished_at: '2026-12-01T10:00:00Z',
      seeds: 1,
      walked: 3,
      found: 2,
      new: 1,
      out_of_range: 4,
      device_limit_reached: true,
    });
    expect(text).toContain('Walked 3 devices, found 2 outside the inventory (1 new)');
    expect(text).toContain('4 neighbor(s) outside the address ranges');
    expect(text).toContain('device limit');
    expect(crawlSummaryText({ running: false, ok: true, finished_at: 'x', seeds: 1, no_ranges: true })).toContain(
      'Add an address range',
    );
    expect(crawlSummaryText({ running: false, ok: false, finished_at: 'x', error: 'The crawl failed.' })).toBe(
      'The crawl failed.',
    );
  });

  it('labels how a find answered SNMP', () => {
    expect(snmpAnsweredLabel(FIND)).toBe('Answered');
    expect(snmpAnsweredLabel({ ...FIND, snmp_answered: 0 })).toBe('No answer');
    expect(snmpAnsweredLabel({ ...FIND, snmp_answered: -1 })).toBe('Not walked');
  });
});

describe('DiscoveryCrawlSection', () => {
  it('shows the setting and the last crawl', () => {
    const data: CrawlSettingsResponse = {
      config: CONFIG,
      status: { running: false, ok: true, finished_at: '2026-12-01T10:00:00Z', seeds: 1, walked: 3, found: 2, new: 2 },
    };
    const html = render(<DiscoveryCrawlSettings />, { '["admin","discovery-crawl","settings"]': data });
    expect(html).toContain('Hop limit');
    expect(html).toContain('192.0.2.0/24');
    expect(html).toContain('core-sw-01');
    expect(html).toContain('Crawl Now');
    expect(html).toContain('found 2 outside the inventory');
  });

  it('lists the finds to review', () => {
    const html = render(<DiscoveryCrawlFinds />, {
      '["admin","discovery-crawl","finds","new"]': { finds: [FIND] },
    });
    expect(html).toContain('access-sw-03');
    expect(html).toContain('192.0.2.10');
    expect(html).toContain('core-sw-01 · Gi1/0/48 (CDP)');
    expect(html).toContain('Answered');
    expect(html).toContain('to Inventory');
    expect(html).toContain('Dismiss');
  });

  it('says when there is nothing to review', () => {
    const html = render(<DiscoveryCrawlFinds />, { '["admin","discovery-crawl","finds","new"]': { finds: [] } });
    expect(html).toContain('Nothing to review');
  });
});
