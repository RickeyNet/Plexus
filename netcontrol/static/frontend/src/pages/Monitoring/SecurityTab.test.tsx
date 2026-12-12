import type { ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { describe, expect, it, vi } from 'vitest';

import type { SecurityEvent, SecurityEventFilters } from '@/api/securityEvents';

import { SecurityEventDetailFromUrl } from './SecurityEventDetailModal';
import { SecurityTab } from './SecurityTab';

function event(over: Partial<SecurityEvent>): SecurityEvent {
  return {
    id: 1,
    provider: 'opnsense',
    org_ref: 3,
    source_name: 'Edge',
    host_id: 7,
    hostname: 'fw-edge-1.example.com',
    kind: 'ids_alert',
    occurred_at: '2026-12-01 10:00:00',
    received_at: '2026-12-01 10:00:30',
    severity: 'critical',
    priority: 1,
    signature_id: 9100001,
    signature: 'EXAMPLE Trojan beacon',
    category: 'trojan-activity',
    action: 'blocked',
    protocol: 'TCP',
    src_ip: '192.0.2.10',
    src_port: 40000,
    dest_ip: '203.0.113.10',
    dest_port: 443,
    interface: 'igb0',
    flow_id: '1234',
    app_proto: 'tls',
    in_inventory: true,
    alert: { id: 77, rule_key: 'ids_alert', rule_name: 'IDS alert per signature', rule_source: 'security_event', severity: 'critical', acknowledged: false },
    ...over,
  };
}

const EVENTS = [
  event({}),
  event({ id: 2, org_ref: 4, source_name: 'Branch', host_id: null, hostname: null, in_inventory: false, alert: null, severity: 'info' }),
];

const seen: SecurityEventFilters[] = [];

vi.mock('@/components/Modal', () => ({
  Modal: ({ isOpen, title, children }: { isOpen: boolean; title?: string; children: ReactNode }) =>
    isOpen ? <div role="dialog"><h3>{title}</h3>{children}</div> : null,
}));
vi.mock('@/api/securityEvents', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/securityEvents')>()),
  useSecurityEvents: (filters: SecurityEventFilters) => {
    seen.push(filters);
    return {
      isPending: false,
      error: null,
      data: { events: EVENTS, total: 2, counts: { critical: 1, warning: 0, info: 1, unknown: 0, blocked: 2 }, since: '', hours: 24, limit: 100, offset: 0 },
    };
  },
}));

function render(url: string): string {
  return renderToStaticMarkup(
    <MemoryRouter initialEntries={[url]}>
      <SecurityTab />
    </MemoryRouter>,
  );
}

describe('SecurityTab', () => {
  it('links the device to its page and says when it is not in the inventory', () => {
    const html = render('/monitoring/events/security');
    expect(html).toContain('href="/devices/7"');
    expect(html).toMatch(/Branch <span[^>]*>Not in inventory/);
  });

  it('links an event that counted on an alert to it and names the rule', () => {
    const html = render('/monitoring/events/security');
    expect(html).toContain('href="/monitoring/alerts/77"');
    expect(html).toContain('Alert #77: IDS alert per signature');
    expect(html.match(/<tr class="row-clickable" tabindex="0"/g)).toHaveLength(2);
  });

  it('opens the event named by ?event= with every field', () => {
    const html = render('/monitoring/events/security?event=1');
    expect(html).toContain('role="dialog"');
    expect(html).toContain('192.0.2.10:40000');
    expect(html).toContain('trojan-activity');
    expect(html).toContain('igb0');
    expect(render('/monitoring/events/security?event=99')).toContain('This event is not on the page listed');
  });

  it('says the list could not be loaded, not that the event is off the page, when it failed', () => {
    const html = renderToStaticMarkup(
      <MemoryRouter initialEntries={['/monitoring/events/security?event=1']}>
        <SecurityEventDetailFromUrl events={[]} loading={false} failed />
      </MemoryRouter>,
    );
    expect(html).toContain('The security events could not be loaded');
    expect(html).not.toContain('not on the page listed');
  });

  it('reads the window, filters, search and page from the URL', () => {
    seen.length = 0;
    render('/monitoring/events/security?hours=168&severity=critical&action=blocked&q=beacon&offset=100');
    expect(seen.at(-1)).toMatchObject({ hours: 168, severity: 'critical', action: 'blocked', offset: 100 });
    render('/monitoring/events/security?hours=5&severity=bogus');
    expect(seen.at(-1)).toMatchObject({ hours: 24, severity: '', offset: 0 });
  });
});
