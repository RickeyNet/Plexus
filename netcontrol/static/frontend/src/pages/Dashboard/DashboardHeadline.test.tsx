// The Dashboard's one-sentence opener, rendered without a DOM: the loading
// placeholder, the sentence with its action link, the all-clear wording and
// nothing at all for an install with no devices. The page shows it only with
// the new interface on (Dashboard.tsx), so the switch-off case is the page's.
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { describe, expect, it } from 'vitest';

import type { DeviceHealth } from '@/api/dashboard';

import { DashboardHeadline } from './DashboardHeadline';

// Invented devices.
const ok = (id: number): DeviceHealth => ({ host_id: id, hostname: `sw-${id}`, poll_status: 'ok', cpu_percent: 10, memory_percent: 20 });
const down = (id: number): DeviceHealth => ({ host_id: id, hostname: `sw-${id}`, poll_status: 'error' });

function render(props: Parameters<typeof DashboardHeadline>[0]): string {
  return renderToStaticMarkup(
    <MemoryRouter>
      <DashboardHeadline {...props} />
    </MemoryRouter>,
  );
}

describe('DashboardHeadline', () => {
  it('shows a hidden placeholder while loading', () => {
    const html = render({ loading: true });
    expect(html).toContain('dashboard-headline-skeleton');
    expect(html).toContain('aria-hidden="true"');
    expect(html).not.toContain('Dashboard summary');
  });

  it('says how many devices need attention and links Show devices to the list', () => {
    const html = render({ devices: [ok(1), down(2)] });
    expect(html).toContain('aria-label="Dashboard summary"');
    expect(html).toContain('role="status"');
    expect(html).toContain('1 of 2 devices need attention');
    expect(html).toMatch(/<a [^>]*class="btn btn-primary"[^>]*href="[^"]*problems=1[^"]*"[^>]*>Show devices<\/a>/);
    expect(html).not.toContain('dashboard-headline-clear');
  });

  it('leaves the button off for a user who cannot open Monitoring', () => {
    const html = render({ devices: [down(1)], canOpenDevices: false });
    expect(html).toContain('1 of 1 device needs attention');
    expect(html).not.toContain('<a ');
  });

  it('links Show alerts when only critical alerts are open', () => {
    const html = render({ devices: [ok(1)], criticalAlertCount: 2 });
    expect(html).toContain('2 critical alerts are open');
    expect(html).toContain('>Show alerts</a>');
  });

  it('uses the all-clear style and no link when nothing is wrong', () => {
    const html = render({ devices: [ok(1), ok(2)] });
    expect(html).toContain('dashboard-headline-clear');
    expect(html).toContain('All clear');
    expect(html).not.toContain('<a ');
  });

  it('renders nothing with no devices and no alerts', () => {
    expect(render({})).toBe('');
  });
});
