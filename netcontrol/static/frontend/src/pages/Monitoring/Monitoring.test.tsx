import { prerender } from 'react-dom/static';
import { MemoryRouter } from 'react-router';
import { describe, expect, it, vi } from 'vitest';

import { Monitoring } from './Monitoring';

// Each tab module records when it is first imported, so the test can tell a
// tab that was rendered from one that was only bundled with the page.
const state = vi.hoisted(() => ({
  loaded: new Set<string>(),
  auth: { role: 'admin', feature_access: [] as string[] } as Record<string, unknown>,
}));

vi.mock('@/api/auth', () => ({ useAuthStatus: () => ({ data: state.auth }) }));
vi.mock('@/components/PageHelp', () => ({ PageHelp: () => null }));
vi.mock('./DeviceViewsTab', () => (state.loaded.add('devices'), { DeviceViewsTab: () => 'devices-tab-body' }));
vi.mock('./AlertViewsTab', () => (state.loaded.add('alerts'), { AlertViewsTab: () => 'alerts-tab-body' }));
vi.mock('./EventViewsTab', () => (state.loaded.add('events'), { EventViewsTab: () => 'events-tab-body' }));
vi.mock('./AvailabilityViewsTab', () => (
  state.loaded.add('availability'),
  { AvailabilityViewsTab: () => 'availability-tab-body' }
));
vi.mock('./ServicesTab', () => (state.loaded.add('services'), { ServicesTab: () => 'services-tab-body' }));
vi.mock('./CapacityTab', () => (state.loaded.add('capacity'), { CapacityTab: () => 'capacity-tab-body' }));
vi.mock('./ConfigureTab', () => (state.loaded.add('configure'), { ConfigureTab: () => 'configure-tab-body' }));

// prerender waits for every Suspense boundary, so lazy tabs are in the HTML.
async function renderAt(path: string): Promise<string> {
  const { prelude } = await prerender(
    <MemoryRouter initialEntries={[path]}>
      <Monitoring />
    </MemoryRouter>,
  );
  return new Response(prelude).text();
}

/** The labels of the tab row, in order. */
function tabLabels(html: string): string[] {
  return [...html.matchAll(/role="tab"[^>]*>([^<]*)</g)].map((m) => m[1]);
}

describe('Monitoring tabs', () => {
  it('loads only the open tab, and the next one when it is opened', async () => {
    const first = await renderAt('/monitoring');
    expect(first).toContain('devices-tab-body');
    expect(first).not.toContain('alerts-tab-body');
    // The tab bar lists every tab without importing their code.
    expect(first).toContain('>Alerts<');
    expect(first).toContain('>Configure<');
    expect([...state.loaded]).toEqual(['devices']);

    const alerts = await renderAt('/monitoring/alerts');
    expect(alerts).toContain('alerts-tab-body');
    expect(alerts).not.toContain('devices-tab-body');
    expect([...state.loaded].sort()).toEqual(['alerts', 'devices']);

    // A nested Configure deep link still resolves to the Configure tab.
    const configure = await renderAt('/monitoring/configure/rules');
    expect(configure).toContain('configure-tab-body');
    expect(state.loaded.has('events')).toBe(false);
  });

  it('shows seven tabs; Wireless, Certificates, Security and SLA are sub-tabs now', async () => {
    const html = await renderAt('/monitoring');
    expect(tabLabels(html)).toEqual([
      'Devices',
      'Alerts',
      'Events',
      'Availability &amp; SLA',
      'Services',
      'Capacity',
      'Configure',
    ]);
  });

  it('opens the tab that groups a sub-tab path, keeping the sub-tab segment for it', async () => {
    expect(await renderAt('/monitoring/devices/wireless')).toContain('devices-tab-body');
    expect(await renderAt('/monitoring/devices/certificates')).toContain('devices-tab-body');
    expect(await renderAt('/monitoring/devices')).toContain('devices-tab-body');
    expect(await renderAt('/monitoring/events/security')).toContain('events-tab-body');
    expect(await renderAt('/monitoring/alerts/vendor')).toContain('alerts-tab-body');
    expect(await renderAt('/monitoring/availability/integrations')).toContain('availability-tab-body');
    expect(await renderAt('/monitoring/availability/sla')).toContain('availability-tab-body');
    expect(await renderAt('/monitoring/services/probes')).toContain('services-tab-body');
  });

  it('keeps feature gating: a tab the user may not open is neither shown nor loaded', async () => {
    // Graph templates only: Configure is the one tab this user may open.
    state.auth = { role: 'user', feature_access: ['graph-templates'] };
    const html = await renderAt('/monitoring/capacity');
    expect(html).toContain('configure-tab-body');
    expect(html).not.toContain('capacity-tab-body');
    expect(html).not.toContain('>Devices<');
    expect(state.loaded.has('capacity')).toBe(false);
    // A sub-tab path of a tab the user may not open lands there too.
    const sla = await renderAt('/monitoring/availability/sla');
    expect(sla).toContain('configure-tab-body');
    expect(sla).not.toContain('availability-tab-body');
  });
});
