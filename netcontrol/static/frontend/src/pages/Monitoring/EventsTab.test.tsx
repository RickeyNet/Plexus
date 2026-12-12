import type { ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { describe, expect, it, vi } from 'vitest';

import type { SyslogEvent, SyslogEventDetail } from '@/api/monitoring';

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

const seen: { severity?: string; eventType?: string }[] = [];

vi.mock('@/components/Modal', () => ({
  Modal: ({ isOpen, title, children }: { isOpen: boolean; title?: string; children: ReactNode }) =>
    isOpen ? <div role="dialog"><h3>{title}</h3>{children}</div> : null,
}));
vi.mock('@/api/monitoring', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/monitoring')>()),
  useSyslogEvents: (params: { severity?: string; eventType?: string }) => {
    seen.push(params);
    return { isPending: false, error: null, data: { events: EVENTS } };
  },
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

  it('reads the filters and the search from the URL (Back returns to the same list)', () => {
    seen.length = 0;
    const html = render('/monitoring/events?type=trap&severity=error&q=198.51');
    expect(seen.at(-1)).toMatchObject({ severity: 'error', eventType: 'trap' });
    expect(html).toContain('value="198.51"');
    expect(html).not.toContain('core-sw1.example.com');
    // An unknown filter value is ignored rather than sent.
    render('/monitoring/events?type=bogus&severity=bogus');
    expect(seen.at(-1)).toMatchObject({ severity: undefined, eventType: 'syslog' });
  });
});
