// The Monitoring tabs that group views as sub-tabs (Devices, Alerts, Events,
// Availability & SLA), rendered without a DOM at a URL; the views are mocked.
import type { ReactNode } from 'react';
import { prerender } from 'react-dom/static';
import { MemoryRouter, type To } from 'react-router';
import { describe, expect, it, vi } from 'vitest';

import type { AuthStatus } from '@/api/auth';
import { visibleTabs } from '@/lib/tabGating';

import { AlertViewsTab } from './AlertViewsTab';
import { AvailabilityViewsTab } from './AvailabilityViewsTab';
import { DeviceViewsTab } from './DeviceViewsTab';
import { EventViewsTab } from './EventViewsTab';
import { ALERT_VIEWS, AVAILABILITY_VIEWS, DEVICE_VIEWS, EVENT_VIEWS } from './monitoringTabs';

vi.mock('@/api/auth', () => ({ useAuthStatus: () => ({ data: { role: 'admin', feature_access: [] } }) }));
// <Navigate> moves in an effect, which a server render never runs; the mock
// prints where it would go instead.
vi.mock('react-router', async (importOriginal) => {
  const actual = await importOriginal<typeof import('react-router')>();
  return {
    ...actual,
    Navigate: ({ to, replace }: { to: To; replace?: boolean }) =>
      `${replace ? 'replace' : 'push'} ${typeof to === 'string' ? to : actual.createPath(to)}`,
  };
});
vi.mock('./DevicesTab', () => ({ DevicesTab: () => 'devices-body' }));
vi.mock('./WirelessTab', () => ({ WirelessTab: () => 'wireless-body' }));
vi.mock('./CertificatesTab', () => ({ CertificatesTab: () => 'certificates-body' }));
vi.mock('./AlertsRightNow', () => ({ AlertsRightNow: () => 'right-now-body' }));
vi.mock('./AlertsTab', () => ({ AlertsTab: () => 'alert-list-body' }));
vi.mock('./VendorAlertsTab', () => ({ VendorAlertsTab: () => 'vendor-alerts-body' }));
vi.mock('./EventsTab', () => ({ EventsTab: () => 'syslog-body' }));
vi.mock('./SecurityTab', () => ({ SecurityTab: () => 'security-body' }));
vi.mock('./AvailabilityTab', () => ({ AvailabilityTab: () => 'device-availability-body' }));
vi.mock('./TopologyAvailabilityPanel', () => ({ TopologyAvailabilityPanel: () => 'integrations-body' }));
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
  it('Devices: the device list at /monitoring and /monitoring/devices, Wireless and Certificates below it', async () => {
    const first = await renderAt('/monitoring', <DeviceViewsTab />);
    expect(tabs(first)).toEqual({ labels: ['Devices', 'Wireless', 'Certificates'], active: 'Devices' });
    expect(first).toContain('devices-body');
    expect(first).toContain('aria-label="Device views"');
    expect(first).toContain('Each inventory device with its latest poll');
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

  it('Alerts: Right now above the alert list at /monitoring/alerts, the vendor feeds at /monitoring/alerts/vendor', async () => {
    const alerts = await renderAt('/monitoring/alerts', <AlertViewsTab />);
    expect(tabs(alerts)).toEqual({ labels: ['Alerts', 'Vendor alerts'], active: 'Alerts' });
    expect(alerts).toContain('aria-label="Alert views"');
    // The summary first, then the list.
    expect(alerts.indexOf('right-now-body')).toBeGreaterThan(-1);
    expect(alerts.indexOf('right-now-body')).toBeLessThan(alerts.indexOf('alert-list-body'));
    expect(alerts).not.toContain('vendor-alerts-body');
    expect(alerts).toContain('whether or not it raised an alert');

    const vendor = await renderAt('/monitoring/alerts/vendor', <AlertViewsTab />);
    expect(tabs(vendor).active).toBe('Vendor alerts');
    expect(vendor).toContain('vendor-alerts-body');
    expect(vendor).not.toContain('alert-list-body');
    expect(vendor).not.toContain('right-now-body');
    expect(vendor).toContain('The alerts Meraki, Cato, AWS and Azure report themselves');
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

  it('Availability & SLA: Devices, Integrations at /monitoring/availability/integrations, SLA at /monitoring/availability/sla', async () => {
    const devices = await renderAt('/monitoring/availability', <AvailabilityViewsTab />);
    expect(tabs(devices)).toEqual({ labels: ['Devices', 'Integrations', 'SLA'], active: 'Devices' });
    expect(devices).toContain('device-availability-body');
    expect(devices).not.toContain('integrations-body');
    expect(devices).toContain('When each inventory device and its interfaces were up or down');

    const integrations = await renderAt('/monitoring/availability/integrations', <AvailabilityViewsTab />);
    expect(tabs(integrations).active).toBe('Integrations');
    expect(integrations).toContain('integrations-body');
    expect(integrations).not.toContain('device-availability-body');
    expect(integrations).toContain('the integrations report were up or down');

    const sla = await renderAt('/monitoring/availability/sla', <AvailabilityViewsTab />);
    expect(tabs(sla).active).toBe('SLA');
    expect(sla).toContain('sla-body');
    expect(sla).not.toContain('device-availability-body');
    expect(sla).toContain('compare with the SLA targets');

    for (const html of [devices, integrations, sla]) expect(html).not.toMatch(/entit/i);
  });

  it('sends an old link to the integrations on /monitoring/availability to the Integrations sub-tab, its query kept', async () => {
    const linked = await renderAt('/monitoring/availability?source=cato%3A11&state=down#topology-availability', <AvailabilityViewsTab />);
    expect(linked).toBe('replace /monitoring/availability/integrations?source=cato%3A11&amp;state=down');
    expect(await renderAt('/monitoring/availability#topology-availability', <AvailabilityViewsTab />)).toBe(
      'replace /monitoring/availability/integrations',
    );
    // The Devices sub-tab itself stays.
    expect(await renderAt('/monitoring/availability', <AvailabilityViewsTab />)).toContain('device-availability-body');
  });

  it('gates every sub-tab on monitoring, like the top row', () => {
    for (const view of [...DEVICE_VIEWS, ...ALERT_VIEWS, ...EVENT_VIEWS, ...AVAILABILITY_VIEWS]) {
      expect(view.feature).toBe('monitoring');
    }
    // A user without monitoring sees none of the Alerts and Availability & SLA sub-tabs, one with it every one.
    const views = [...ALERT_VIEWS, ...AVAILABILITY_VIEWS];
    const user = (features: string[]) => ({ role: 'user', feature_access: features }) as unknown as AuthStatus;
    expect(visibleTabs(views, user(['dashboard']))).toEqual([]);
    expect(visibleTabs(views, user(['monitoring'])).map((v) => v.key)).toEqual([
      'alerts',
      'vendor',
      'devices',
      'integrations',
      'sla',
    ]);
  });

  it('lists the Alerts and Availability & SLA sub-tabs in order', () => {
    expect(ALERT_VIEWS.map((v) => [v.key, v.label])).toEqual([
      ['alerts', 'Alerts'],
      ['vendor', 'Vendor alerts'],
    ]);
    expect(AVAILABILITY_VIEWS.map((v) => [v.key, v.label])).toEqual([
      ['devices', 'Devices'],
      ['integrations', 'Integrations'],
      ['sla', 'SLA'],
    ]);
  });
});
