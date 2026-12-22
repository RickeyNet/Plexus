// The Dashboard's Active Alerts card, rendered without a DOM: each alert
// row's device opens its page and its message the alert's detail page, an
// integration problem opens its entity view, and Acknowledge stays a button
// beside the links, not inside them.
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { describe, expect, it, vi } from 'vitest';

import type { DashboardAlert, TopologyProblem } from '@/api/dashboard';

import { AlertsSection } from './AlertsSection';

vi.mock('@/api/monitoring', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/monitoring')>()),
  useAcknowledgeAlert: () => ({ mutateAsync: vi.fn() }),
}));
vi.mock('@/components/DialogProvider-context', () => ({ useDialogs: () => ({ alert: vi.fn() }) }));

// Invented alerts.
const ALERTS: DashboardAlert[] = [
  { id: 7, severity: 'critical', host_id: 3, hostname: 'edge-rtr-1', message: 'CPU at 97%', created_at: '2026-01-05 10:00:00' },
  { severity: 'warning', hostname: 'core-sw-1', metric: 'memory' },
];

const PROBLEM: TopologyProblem = {
  provider: 'cato',
  provider_label: 'Cato',
  org_ref: 1,
  org_name: 'Example account',
  entity_type: 'tunnel',
  type_label: 'Tunnel',
  entity_id: 't1',
  name: 'Tunnel C',
  site: 'Branch A',
  host_id: null,
  state: 'down',
  raw_status: 'Disconnected',
  since: null,
};

function render(canAcknowledge = false, problems: TopologyProblem[] = []): string {
  return renderToStaticMarkup(
    <MemoryRouter initialEntries={['/']}>
      <AlertsSection alerts={ALERTS} canAcknowledge={canAcknowledge} topologyProblems={problems} />
    </MemoryRouter>,
  );
}

/** Every link of the card: its target and its text. */
function links(html: string): { href: string; text: string }[] {
  return [...html.matchAll(/<a [^>]*href="([^"]*)"[^>]*>(.*?)<\/a>/g)].map((m) => ({
    href: m[1],
    text: m[2].replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim(),
  }));
}

describe('AlertsSection', () => {
  it("links a row's device to its page and its message to the alert's detail page", () => {
    const html = render();
    expect(links(html)).toEqual([
      { href: '/devices/3', text: 'edge-rtr-1' },
      { href: '/monitoring/alerts/7', text: 'CPU at 97%' },
    ]);
    expect(html).toContain('aria-label="Open the alert on edge-rtr-1: CPU at 97%"');
  });

  it('shows an alert without an id as plain text', () => {
    const html = render();
    expect(html).toContain('core-sw-1');
    expect(html).toContain('memory');
    expect(links(html).some((l) => l.text.includes('core-sw-1'))).toBe(false);
  });

  it('keeps Acknowledge outside the link', () => {
    const html = render(true);
    expect(links(html).map((l) => l.href)).toEqual(['/devices/3', '/monitoring/alerts/7']);
    expect(html).toContain('aria-label="Acknowledge the alert on edge-rtr-1"');
  });

  it('opens an integration problem in its entity view, with what the vendor reports', () => {
    const html = render(false, [PROBLEM]);
    expect(links(html)).toContainEqual({
      href: '/monitoring/availability/integrations?entity=cato%3A1%3Atunnel%3At1',
      text: 'Tunnel C at Branch A (Example account) - Disconnected',
    });
  });
});
