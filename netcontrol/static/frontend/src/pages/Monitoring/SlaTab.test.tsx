// The SLA tab, rendered without a DOM at a URL: MTTR, MTTA and MTTD are shown
// once, in the cards, and the alert counts card only explains them; no tab
// row under the sub-tabs; a missed target says by how much against which
// target; a device row opens its SLA detail by URL (`?host=`), whose missed
// uptime target links the outages behind it.
import type { ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { describe, expect, it, vi } from 'vitest';

import { slaExportPath, type SlaComplianceRow, type SlaSummary } from '@/api/monitoring';

import { SlaTab } from './SlaTab';

// Invented figures; 12.5, 7.5 and 3 minutes appear nowhere else on the page.
const SUMMARY: SlaSummary = {
  avg_uptime_pct: 99.95,
  avg_latency_ms: 20,
  avg_jitter_ms: 2,
  avg_packet_loss_pct: 0,
  mttr_minutes: 12.5,
  mtta_minutes: 7.5,
  mttd_minutes: 3,
  total_alerts: 4,
  resolved_alerts: 1,
  hosts: [
    { host_id: 1, hostname: 'core-sw-1', ip_address: '192.0.2.10', uptime_pct: 99.12, sla_status: 'warn' },
    { host_id: 2, hostname: 'edge-rt-1', ip_address: '192.0.2.11', uptime_pct: 100, sla_status: 'met' },
  ],
};

const MISSED: SlaComplianceRow = {
  target_id: 9,
  target_name: 'Core uptime',
  host_id: 1,
  hostname: 'core-sw-1',
  metric: 'uptime',
  value: 99.12,
  target_value: 99.9,
  warning_value: 99,
  status: 'warn',
  sample_count: 700,
  window_days: 30,
  window_start: '2026-11-11 00:00:00',
  window_end: '2026-12-11 00:00:00',
  evaluated_at: '2026-12-11 00:00:00',
  status_since: '2026-12-10 00:00:00',
};

vi.mock('@/components/Modal', () => ({
  Modal: ({ title, children }: { title?: string; children: ReactNode }) => (
    <div role="dialog">
      <h3>{title}</h3>
      {children}
    </div>
  ),
}));
vi.mock('@/api/monitoring', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/monitoring')>()),
  useSlaSummary: () => ({ data: SUMMARY, isPending: false, error: null }),
  useSlaCompliance: (hostId: number | null = null) => ({
    data: [MISSED].filter((r) => hostId == null || r.host_id === hostId),
    isPending: false,
    error: null,
  }),
  useSlaComplianceHistory: () => ({ data: [], isPending: false, error: null }),
  useSlaHostDetail: () => ({
    data: { hostname: 'core-sw-1', ip_address: '192.0.2.10', period_days: 30, total_alerts: 1, resolved_alerts: 1, daily: [] },
    isPending: false,
    error: null,
  }),
}));

function render(url = '/monitoring/availability/sla'): string {
  return renderToStaticMarkup(
    <MemoryRouter initialEntries={[url]}>
      <SlaTab />
    </MemoryRouter>,
  );
}

function count(html: string, text: string): number {
  return html.split(text).length - 1;
}

const MISS_LINE = 'Uptime 99.120% is 0.780% below the target 99.900% of Core uptime over 30 days';

describe('SlaTab', () => {
  it('shows MTTR, MTTA and MTTD once', () => {
    const html = render();
    expect(count(html, '12.5m')).toBe(1);
    expect(count(html, '7.5m')).toBe(1);
    expect(count(html, '3.0m')).toBe(1);
  });

  it('keeps the alert counts and what MTTR, MTTA and MTTD mean', () => {
    const html = render();
    expect(html).toContain('Total Alerts:');
    expect(html).toContain('Mean Time To Repair');
    expect(html).toContain('to the condition clearing');
    expect(html).toContain('Mean Time To Acknowledge');
    expect(html).toContain('Mean Time To Detect');
    expect(html).not.toContain('Avg MTTR');
  });

  it('has no tab row: the trends are in the device detail', () => {
    const html = render();
    expect(html).not.toContain('role="tab"');
    expect(html).not.toContain('Trends');
  });

  it('says by how much a device missed which target, and links its name to the device page', () => {
    const html = render();
    expect(count(html, MISS_LINE)).toBe(1);
    expect(html).toContain('<a href="/devices/1" data-discover="true">core-sw-1</a>');
    expect(html).toMatch(/<tr class="row-clickable" tabindex="0">/);
    expect(html).not.toContain('role="dialog"');
  });

  it('opens the SLA detail of the device the URL names, the missed uptime target linking its outages', () => {
    const html = render('/monitoring/availability/sla?host=1');
    expect(html).toContain('SLA Detail: core-sw-1');
    // The row and the detail both say it.
    expect(count(html, MISS_LINE)).toBe(2);
    expect(html).toContain('href="/monitoring/availability?host=1&amp;days=30" data-discover="true">Outages over the 30 days</a>');
  });

  it('offers the list as a CSV file for the period shown', () => {
    const html = render('/monitoring/availability/sla?days=90');
    expect(html).toContain('href="/api/sla/summary/export?days=90"');
    expect(html).toContain('download="sla.csv"');
    expect(render()).toContain('href="/api/sla/summary/export?days=30"');
    // The device search is passed, trimmed; an empty one is left out.
    expect(slaExportPath(7, '  core ')).toBe('/api/sla/summary/export?days=7&q=core');
    expect(slaExportPath(7, '   ', 4)).toBe('/api/sla/summary/export?group_id=4&days=7');
  });

  it('keeps a period a link set that is not one of the choices', () => {
    const html = render('/monitoring/availability/sla?days=14');
    expect(html).toMatch(/<option value="14" selected="">Last 14 days<\/option>/);
  });
});
