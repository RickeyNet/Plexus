import type { ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { describe, expect, it, vi } from 'vitest';

import {
  type EventVolume,
  type SyslogEvent,
  type SyslogEventDetail,
  type SyslogEventsParams,
  syslogEventsExportPath,
} from '@/api/monitoring';

import { EventsTab } from './EventsTab';

// Invented events in the shape of GET /api/metrics/events.
const EVENTS: SyslogEvent[] = [
  {
    id: 41,
    received_at: '2026-12-01 10:00:00',
    host_id: 7,
    hostname: 'core-sw1.example.com',
    source_ip: '192.0.2.7',
    severity: 'error',
    event_type: 'syslog',
    message: '%BGP-5-ADJCHANGE: neighbor 203.0.113.2 Down',
    in_inventory: true,
    alert: { id: 512, rule_key: 'bgp_neighbor', rule_name: 'BGP neighbor down', rule_source: 'syslog', severity: 'critical', acknowledged: false },
  },
  {
    id: 42,
    received_at: '2026-12-01 10:01:00',
    host_id: undefined,
    source_ip: '198.51.100.9',
    severity: 'info',
    event_type: 'syslog',
    message: 'dhcpd: lease renewed',
    in_inventory: false,
    alert: null,
  },
];

const DETAIL: SyslogEventDetail = {
  ...EVENTS[0],
  id: 41,
  facility: '23',
  facility_name: 'local7',
  transport: 'tcp',
  raw: '<187>%BGP-5-ADJCHANGE: neighbor 203.0.113.2 Down',
  decoded: {
    tag: 'BGP-5-ADJCHANGE',
    text: 'neighbor 203.0.113.2 Down',
    program: '',
    matches: [{ key: 'bgp_neighbor', name: 'BGP neighbor down', builtin: true, enabled: true, action: 'raise', instance: '203.0.113.2' }],
  },
};

const VOLUME: EventVolume = {
  bucket: 'hour',
  since: '2026-12-01 08:00:00',
  until: '2026-12-01 11:00:00',
  retention_days: 45,
  buckets: [
    { start: '2026-12-01 10:00:00', severity: 'error', count: 3 },
    { start: '2026-12-01 10:00:00', severity: 'critical', count: 1 },
    { start: '2026-12-01 09:00:00', severity: 'warning', count: 2 },
  ],
  senders: [{ host_id: 7, hostname: 'core-sw1.example.com', source_ip: '192.0.2.7', count: 6 }],
};

const seen: SyslogEventsParams[] = [];

vi.mock('@/components/useConfirmDelete', () => ({ useConfirmDelete: () => vi.fn() }));
vi.mock('@/lib/echart', () => ({
  TimeSeriesChart: ({ series }: { series: { name: string }[] }) => <div data-chart="volume">{series.map((s) => s.name).join('|')}</div>,
  BarChart: ({ categories }: { categories: string[] }) => <div data-chart="senders">{categories.join('|')}</div>,
}));

vi.mock('@/components/Modal', () => ({
  Modal: ({ isOpen, title, children }: { isOpen: boolean; title?: string; children: ReactNode }) =>
    isOpen ? <div role="dialog"><h3>{title}</h3>{children}</div> : null,
}));
vi.mock('@/api/monitoring', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/monitoring')>()),
  useSyslogEvents: (params: SyslogEventsParams) => {
    seen.push(params);
    return { isPending: false, error: null, data: { events: EVENTS, total: 250 } };
  },
  useEventVolume: () => ({ data: VOLUME }),
  useEventSavedSearches: () => ({
    data: [{ id: 3, name: 'Core errors', filters: { severity: 'error', q: 'core' } }],
  }),
  useSaveEventSearch: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useDeleteEventSearch: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useSyslogEvent: (id: number | null) => ({ isPending: false, isError: false, data: id === 41 ? DETAIL : undefined }),
}));

function render(url: string): string {
  return renderToStaticMarkup(
    <MemoryRouter initialEntries={[url]}>
      <EventsTab />
    </MemoryRouter>,
  );
}

describe('EventsTab', () => {
  it('links the sender to its device page and says when it is not in the inventory', () => {
    const html = render('/monitoring/events');
    expect(html).toContain('href="/devices/7"');
    expect(html).toContain('>core-sw1.example.com</a>');
    expect(html).toMatch(/198\.51\.100\.9 <span[^>]*>Not in inventory/);
    expect(html).not.toContain('href="/devices/undefined"');
  });

  it('links an event that raised an alert to it and names the rule', () => {
    const html = render('/monitoring/events');
    expect(html).toContain('href="/monitoring/alerts/512"');
    expect(html).toContain('Alert #512: BGP neighbor down');
  });

  it('makes each row open its detail from the keyboard too, with no dialog until one is named', () => {
    const html = render('/monitoring/events');
    expect(html.match(/<tr class="row-clickable" tabindex="0"/g)).toHaveLength(2);
    expect(html).not.toContain('role="dialog"');
  });

  it('offers the list as a CSV file with the same filters, not the page', () => {
    const html = render('/monitoring/events?type=trap&severity=error&q=198.51&range=custom&since=2026-12-01T08:00&offset=100');
    expect(html).toMatch(/href="\/api\/metrics\/events\/export\?event_type=trap&amp;severity=error&amp;q=198\.51&amp;since=[^"&]*"/);
    expect(html).not.toContain('offset=100"');
    expect(html).toContain('download="events.csv"');
    expect(syslogEventsExportPath({ hostId: 4, since: '2026-12-01 08:00:00' })).toBe(
      '/api/metrics/events/export?event_type=syslog&host_id=4&since=2026-12-01+08%3A00%3A00',
    );
  });

  it('opens the event named by ?event= with the full message and its decoded fields', () => {
    const html = render('/monitoring/events?event=41');
    expect(html).toContain('role="dialog"');
    expect(html).toContain('Syslog message');
    expect(html).toContain('local7');
    expect(html).toContain('BGP-5-ADJCHANGE');
    expect(html).toContain('Raises');
    expect(html).toContain('&lt;187&gt;%BGP-5-ADJCHANGE');
    expect(html).toContain('Alert #512: BGP neighbor down');
  });

  it('reads the filters, the search, the time range and the page from the URL (Back returns to the same list)', () => {
    seen.length = 0;
    const html = render('/monitoring/events?type=trap&severity=error&q=198.51&range=24h&offset=100');
    expect(seen.at(-1)).toMatchObject({ severity: 'error', eventType: 'trap', q: '198.51', lastHours: 24, offset: 100 });
    expect(html).toContain('value="198.51"');
    // An unknown filter value is ignored rather than sent.
    render('/monitoring/events?type=bogus&severity=bogus&range=bogus');
    expect(seen.at(-1)).toMatchObject({ severity: undefined, eventType: 'syslog', offset: 0 });
    expect(seen.at(-1)?.lastHours).toBeUndefined();
  });

  it('shows the custom range inputs and sends the window', () => {
    seen.length = 0;
    const html = render('/monitoring/events?range=custom&since=2026-12-01T08:00&until=2026-12-01T10:30');
    expect(html).toContain('type="datetime-local"');
    expect(html).toContain('value="2026-12-01T08:00"');
    const sent = seen.at(-1);
    expect(sent?.since).toBe(new Date('2026-12-01T08:00').toISOString());
    expect(sent?.until).toBe(new Date('2026-12-01T10:30').toISOString());
  });

  it('counts every matching event, pages the list and charts the volume by severity and sender', () => {
    const html = render('/monitoring/events');
    expect(html).toContain('>250<');
    expect(html).toContain('Kept 45 days');
    expect(html).toContain('1-100 of 250');
    expect(html).toContain('Critical and above|Error|Warning');
    expect(html).toContain('data-chart="senders">core-sw1.example.com<');
  });

  it('names the saved search the filters match and offers to delete it', () => {
    const html = render('/monitoring/events?severity=error&q=core');
    expect(html).toMatch(/<option value="3" selected="">Core errors<\/option>/);
    expect(html).toContain('aria-label="Delete saved search Core errors"');
    expect(render('/monitoring/events')).not.toContain('Delete saved search');
  });
});
