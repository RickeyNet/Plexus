// The Dashboard's Active Alerts card, rendered without a DOM: each alert row
// opens its alert's detail page, and Acknowledge stays a button beside the
// link, not inside it.
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { describe, expect, it, vi } from 'vitest';

import type { DashboardAlert } from '@/api/dashboard';

import { AlertsSection } from './AlertsSection';

vi.mock('@/api/monitoring', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/monitoring')>()),
  useAcknowledgeAlert: () => ({ mutateAsync: vi.fn() }),
}));
vi.mock('@/components/DialogProvider-context', () => ({ useDialogs: () => ({ alert: vi.fn() }) }));

// Invented alerts.
const ALERTS: DashboardAlert[] = [
  { id: 7, severity: 'critical', hostname: 'edge-rtr-1', message: 'CPU at 97%', created_at: '2026-01-05 10:00:00' },
  { severity: 'warning', hostname: 'core-sw-1', metric: 'memory' },
];

function render(canAcknowledge = false): string {
  return renderToStaticMarkup(
    <MemoryRouter initialEntries={['/']}>
      <AlertsSection alerts={ALERTS} canAcknowledge={canAcknowledge} />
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
  it("links a row's device and message to the alert's detail page", () => {
    const html = render();
    expect(links(html)).toEqual([{ href: '/monitoring/alerts/7', text: 'edge-rtr-1 CPU at 97%' }]);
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
    expect(links(html)).toEqual([{ href: '/monitoring/alerts/7', text: 'edge-rtr-1 CPU at 97%' }]);
    expect(html).toContain('aria-label="Acknowledge the alert on edge-rtr-1"');
  });
});
