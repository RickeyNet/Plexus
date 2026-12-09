// The three Monitoring tabs that group views as sub-tabs (Devices, Events,
// Availability & SLA), rendered without a DOM at a URL; the views are mocked.
import type { ReactNode } from 'react';
import { prerender } from 'react-dom/static';
import { MemoryRouter } from 'react-router';
import { describe, expect, it, vi } from 'vitest';

import { AvailabilityViewsTab } from './AvailabilityViewsTab';
import { DeviceViewsTab } from './DeviceViewsTab';
import { EventViewsTab } from './EventViewsTab';
import { AVAILABILITY_VIEWS, DEVICE_VIEWS, EVENT_VIEWS } from './monitoringTabs';

vi.mock('@/api/auth', () => ({ useAuthStatus: () => ({ data: { role: 'admin', feature_access: [] } }) }));
vi.mock('./DevicesTab', () => ({ DevicesTab: () => 'devices-body' }));
vi.mock('./WirelessTab', () => ({ WirelessTab: () => 'wireless-body' }));
vi.mock('./CertificatesTab', () => ({ CertificatesTab: () => 'certificates-body' }));
vi.mock('./EventsTab', () => ({ EventsTab: () => 'syslog-body' }));
vi.mock('./SecurityTab', () => ({ SecurityTab: () => 'security-body' }));
vi.mock('./AvailabilityTab', () => ({ AvailabilityTab: () => 'availability-body' }));
vi.mock('./SlaTab', () => ({ SlaTab: () => 'sla-body' }));

// prerender waits for every Suspense boundary, so the lazy sub-tabs are in the HTML.
async function renderAt(path: string, tab: ReactNode): Promise<string> {
  const { prelude } = await prerender(<MemoryRouter initialEntries={[path]}>{tab}</MemoryRouter>);
  return new Response(prelude).text();
}

/** The labels of the sub-tab row and the one marked open. */
function tabs(html: string): { labels: string[]; active: string | undefined } {
  const all = [...html.matchAll(/role="tab" aria-selected="(true|false)"[^>]*>([^<]*)</g)];
  return { labels: all.map((m) => m[2]), active: all.find((m) => m[1] === 'true')?.[2] };
}

describe('Monitoring sub-tabs', () => {
  it('Devices: the host list at /monitoring and /monitoring/devices, Wireless and Certificates below it', async () => {
    const first = await renderAt('/monitoring', <DeviceViewsTab />);
    expect(tabs(first)).toEqual({ labels: ['Devices', 'Wireless', 'Certificates'], active: 'Devices' });
    expect(first).toContain('devices-body');
    expect(first).toContain('aria-label="Device views"');
    expect(first).toContain('Each inventory host with its latest poll');
    expect(await renderAt('/monitoring/devices', <DeviceViewsTab />)).toContain('devices-body');

    const wireless = await renderAt('/monitoring/devices/wireless', <DeviceViewsTab />);
    expect(tabs(wireless).active).toBe('Wireless');
    expect(wireless).toContain('wireless-body');
    expect(wireless).not.toContain('devices-body');
    // Wireless opens with a description of its own: no second line above it.
    expect(wireless).not.toContain('<p class="text-muted"');

    const certificates = await renderAt('/monitoring/devices/certificates', <DeviceViewsTab />);
    expect(tabs(certificates).active).toBe('Certificates');
    expect(certificates).toContain('certificates-body');
  });

  it('Events: syslog and traps at /monitoring/events, the IDS events at /monitoring/events/security', async () => {
    const syslog = await renderAt('/monitoring/events', <EventViewsTab />);
    expect(tabs(syslog)).toEqual({ labels: ['Syslog &amp; traps', 'Security (IDS)'], active: 'Syslog &amp; traps' });
    expect(syslog).toContain('syslog-body');
    // The line that tells the raw events from the alerts they may raise.
    expect(syslog).toContain('which are on the Alerts tab');

    const security = await renderAt('/monitoring/events/security', <EventViewsTab />);
    expect(tabs(security).active).toBe('Security (IDS)');
    expect(security).toContain('security-body');
    expect(security).not.toContain('syslog-body');
    expect(security).not.toContain('<p class="text-muted"');
  });

  it('Availability & SLA: the up and down history, and SLA at /monitoring/availability/sla', async () => {
    const availability = await renderAt('/monitoring/availability', <AvailabilityViewsTab />);
    expect(tabs(availability)).toEqual({ labels: ['Availability', 'SLA'], active: 'Availability' });
    expect(availability).toContain('availability-body');
    expect(availability).toContain('When each inventory host and each integration or cloud entity was up or down');

    const sla = await renderAt('/monitoring/availability/sla', <AvailabilityViewsTab />);
    expect(tabs(sla).active).toBe('SLA');
    expect(sla).toContain('sla-body');
    expect(sla).not.toContain('availability-body');
    expect(sla).toContain('compare with the SLA targets');
  });

  it('gates every sub-tab on monitoring, like the top row', () => {
    for (const view of [...DEVICE_VIEWS, ...EVENT_VIEWS, ...AVAILABILITY_VIEWS]) {
      expect(view.feature).toBe('monitoring');
    }
  });
});
