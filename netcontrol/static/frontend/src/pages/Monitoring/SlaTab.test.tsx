// The SLA tab, rendered without a DOM: MTTR and MTTD are shown once, in the
// cards above the sub-tabs, and the alert counts card only explains them.
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';

import type { SlaSummary } from '@/api/monitoring';

import { SlaTab } from './SlaTab';

// Invented figures; 12.5 and 3 minutes appear nowhere else on the page.
const SUMMARY: SlaSummary = {
  avg_uptime_pct: 99.95,
  avg_latency_ms: 20,
  avg_jitter_ms: 2,
  avg_packet_loss_pct: 0,
  mttr_minutes: 12.5,
  mttd_minutes: 3,
  total_alerts: 4,
  resolved_alerts: 1,
  hosts: [{ host_id: 1, hostname: 'core-sw-1', ip_address: '192.0.2.10', uptime_pct: 99.95 }],
};

vi.mock('@/api/monitoring', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/monitoring')>()),
  useSlaSummary: () => ({ data: SUMMARY, isPending: false, error: null }),
  useSlaHostDetail: () => ({ data: undefined, isPending: true, error: null }),
}));

function count(html: string, text: string): number {
  return html.split(text).length - 1;
}

describe('SlaTab', () => {
  it('shows MTTR and MTTD once', () => {
    const html = renderToStaticMarkup(<SlaTab />);
    expect(count(html, '12.5m')).toBe(1);
    expect(count(html, '3.0m')).toBe(1);
  });

  it('keeps the alert counts and what MTTR and MTTD mean', () => {
    const html = renderToStaticMarkup(<SlaTab />);
    expect(html).toContain('Total Alerts:');
    expect(html).toContain('Mean Time To Repair');
    expect(html).toContain('Mean Time To Detect');
    expect(html).not.toContain('Avg MTTR');
  });
});
