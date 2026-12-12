// The device page's tab in the URL (/devices/:hostId/:tab?) and its Back
// button, rendered without a DOM; the API hooks and side panels are mocked.
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter, Route, Routes, type To } from 'react-router';
import { describe, expect, it, vi } from 'vitest';

import { DEVICE_ROUTE } from '@/lib/devicePath';

import { DeviceDetail } from './DeviceDetail';

const empty = { data: undefined, isLoading: false, isError: false };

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

vi.mock('@/api/auth', () => ({ useAuthStatus: () => ({ data: { feature_visibility_hidden: ['traffic-analysis'] } }) }));
vi.mock('@/pages/Routing/routingHooks', () => ({ useCanReadRouting: () => false }));
vi.mock('@/lib/timeRange-context', () => ({ useTimeRange: () => ({ range: '24h' }) }));
vi.mock('@/api/deviceDetail', () => ({
  useComplianceResults: () => empty,
  useHostHealth: () => ({ ...empty, data: { host_id: 5, state: 'ok', reasons: [], alerts_open: 0, alerts_acked: 0, suppressed: false, suppressed_metrics: [], maintenance: [] } }),
  useInterfaceTimeSeries: () => empty,
  useIpamAddressContext: () => empty,
  useMetricQuery: () => empty,
  useMonitoringPollHistory: () => ({
    ...empty,
    data: { polls: [{ hostname: 'core-sw-01', ip_address: '192.0.2.10', device_type: 'cisco_ios' }] },
  }),
  useVendorStatus: () => empty,
}));
vi.mock('@/pages/Circuits/DeviceCircuits', () => ({ DeviceCircuits: () => null }));
vi.mock('@/pages/Dcim/DeviceDcim', () => ({ DeviceDcim: () => null }));
vi.mock('@/pages/Monitoring/DhcpPoolsPanel', () => ({ DhcpPoolsPanel: () => null }));
vi.mock('@/pages/Monitoring/WirelessApsPanel', () => ({ WirelessApsPanel: () => null }));
vi.mock('@/pages/Software/DeviceLifecycle', () => ({ DeviceLifecycle: () => null }));
vi.mock('@/pages/Virtualization/HostClusters', () => ({ HostClusters: () => null }));
vi.mock('./DeviceInfoBar', () => ({ DeviceInfoBar: () => null }));
vi.mock('./HostDependencies', () => ({ HostDependencies: () => null }));
vi.mock('./PollHistory', () => ({ PollHistory: () => null }));

function render(entries: string[]) {
  return renderToStaticMarkup(
    <MemoryRouter initialEntries={entries} initialIndex={entries.length - 1}>
      <Routes>
        <Route path={DEVICE_ROUTE} element={<DeviceDetail />} />
      </Routes>
    </MemoryRouter>,
  );
}

const selected = (html: string) => /aria-selected="true"[^>]*>([^<]+)</.exec(html)?.[1];

describe('DeviceDetail', () => {
  it('opens Overview at the bare path (old links)', () => {
    expect(selected(render(['/devices/5']))).toBe('Overview');
  });

  it('opens the tab the URL names', () => {
    expect(selected(render(['/devices/5/timeline']))).toBe('Timeline');
    expect(selected(render(['/devices/5/compliance']))).toBe('Compliance');
    expect(render(['/devices/5/compliance'])).toContain('No compliance data for this device');
  });

  it('has the seven tabs of the target layout (Flow hidden here)', () => {
    const tabs = [...render(['/devices/5']).matchAll(/role="tab"[^>]*>([^<]+)</g)].map((m) => m[1]);
    expect(tabs).toEqual(['Overview', 'Interfaces', 'Routes', 'Timeline', 'Compliance', 'Hardware']);
  });

  it('sends a URL naming an old tab to its new home, query and hash kept', () => {
    expect(render(['/devices/5/alerts'])).toBe('replace /devices/5/timeline?kind=alert');
    expect(render(['/devices/5/syslog?x=1'])).toBe('replace /devices/5/timeline?x=1&amp;kind=syslog');
    expect(render(['/devices/5/changelog'])).toBe('replace /devices/5/timeline?kind=change');
    expect(render(['/devices/5/errors'])).toBe('replace /devices/5/interfaces#errors-qos');
    expect(render(['/devices/5/qos#top'])).toBe('replace /devices/5/interfaces#top');
    expect(render(['/devices/5/certificates'])).toBe('replace /devices/5/hardware#certificates');
    expect(render(['/devices/5?tab=alerts'])).toBe('replace /devices/5/timeline?kind=alert');
  });

  it('a hidden tab falls back to Overview', () => {
    const html = render(['/devices/5/flow']);
    expect(selected(html)).toBe('Overview');
    expect(html).not.toContain('>Flow<');
  });

  it('shows the health header above the tabs on every tab', () => {
    for (const path of ['/devices/5', '/devices/5/timeline', '/devices/5/hardware']) {
      const html = render([path]);
      expect(html).toContain('aria-label="Device health"');
      expect(html).toContain('Nothing open');
      expect(html.indexOf('Device health')).toBeLessThan(html.indexOf('Device sections'));
    }
  });

  it('picks out the metric a Capacity row opened (?metric=)', () => {
    const cpu = render(['/devices/5?metric=cpu_percent']);
    expect(cpu.match(/aria-current="true"/g)).toHaveLength(1);
    expect(cpu).not.toContain('Close the CPU % chart');
    const routes = render(['/devices/5?metric=route_count']);
    expect(routes).toContain('aria-label="Route Count chart"');
    expect(routes).toContain('Close the Route Count chart');
    expect(render(['/devices/5?metric=bogus'])).not.toContain('aria-current="true"');
  });

  it('Back returns to the page it came from, else to Devices', () => {
    expect(render(['/monitoring/alerts?severity=critical', '/devices/5'])).toContain('← Back');
    expect(render(['/devices/5'])).toContain('← Devices');
  });
});
