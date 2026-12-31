// The device page's tab in the URL (/devices/:hostId/:tab?) and its Back
// button, rendered without a DOM; the API hooks and side panels are mocked.
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter, Route, Routes, type To } from 'react-router';
import { describe, expect, it, vi } from 'vitest';

import { DEVICE_ROUTE } from '@/lib/devicePath';

import { DeviceDetail } from './DeviceDetail';

const empty = { data: undefined, isLoading: false, isError: false };

// The CPU samples and the learned normal band a test gives the Overview charts.
const overview = vi.hoisted(() => ({
  previous: undefined as unknown,
  cpu: undefined as undefined | { data: { sampled_at: string; value: number }[] },
  band: undefined as undefined | Record<string, unknown>,
  asked: [] as (string | null)[],
}));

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

const auth = vi.hoisted(() => ({ feature_access: [] as string[] }));
vi.mock('@/api/auth', () => ({ useAuthStatus: () => ({ data: { ...auth, feature_visibility_hidden: ['traffic-analysis'] } }) }));
// The alert marks need a time range and a query client, which these server renders have none of.
vi.mock('./HostChart', async () => {
  const { TimeSeriesChart } = await import('@/lib/echart');
  return { HostChart: ({ hostId: _hostId, ...props }: { hostId?: number | null } & Record<string, unknown>) => <TimeSeriesChart series={[]} {...props} /> };
});
vi.mock('@/pages/Routing/routingHooks', () => ({ useCanReadRouting: () => false }));
vi.mock('@/lib/timeRange-context', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/timeRange-context')>()),
  useTimeRange: () => ({ range: '24h' }),
}));
vi.mock('@/api/deviceDetail', () => ({
  useComplianceResults: () => empty,
  useHostHealth: () => ({ ...empty, data: { host_id: 5, state: 'ok', reasons: [], alerts_open: 0, alerts_acked: 0, suppressed: false, suppressed_metrics: [], maintenance: [] } }),
  useInterfaceTimeSeries: () => empty,
  useIpamAddressContext: () => empty,
  useMetricQuery: (metric: string) =>
    metric === 'cpu_percent' && overview.cpu ? { ...empty, data: overview.cpu, previous: overview.previous } : empty,
  useMonitoringPollHistory: () => ({
    ...empty,
    data: { polls: [{ hostname: 'core-sw-01', ip_address: '192.0.2.10', device_type: 'cisco_ios' }] },
  }),
  useVendorStatus: () => empty,
}));
vi.mock('@/api/baselines', () => ({
  useBaselineChart: (_hostId: number, metric: string | null) => {
    overview.asked.push(metric);
    return { ...empty, data: metric === 'cpu_percent' ? overview.band : undefined };
  },
}));
vi.mock('@/pages/Circuits/DeviceCircuits', () => ({ DeviceCircuits: () => null }));
vi.mock('@/pages/Dcim/DeviceDcim', () => ({ DeviceDcim: () => null }));
vi.mock('@/pages/Monitoring/DhcpPoolsPanel', () => ({ DhcpPoolsPanel: () => null }));
vi.mock('@/pages/Monitoring/WirelessApsPanel', () => ({ WirelessApsPanel: () => null }));
vi.mock('@/pages/Software/DeviceLifecycle', () => ({ DeviceLifecycle: () => null }));
vi.mock('@/pages/Virtualization/HostClusters', () => ({ HostClusters: () => null }));
vi.mock('./DeviceInfoBar', () => ({ DeviceInfoBar: () => null }));
vi.mock('./HealthLineCard', () => ({ HealthLineCard: () => null }));
vi.mock('./HostDependencies', () => ({ HostDependencies: () => null }));
vi.mock('./PollHistory', () => ({ PollHistory: () => null }));
vi.mock('./PollNowButton', () => ({ PollNowButton: () => null }));
vi.mock('./SupportFileButton', () => ({ SupportFileButton: () => null }));
vi.mock('./CustomValuesCard', () => ({ CustomValuesCard: () => null }));
vi.mock('./GraphTemplatesSection', () => ({ GraphTemplatesSection: () => null }));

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

  it('shades the normal range learned for each hour on the Overview charts, and says what it is', () => {
    overview.asked = [];
    overview.cpu = { data: [{ sampled_at: '2026-01-05 09:00:00', value: 40 }, { sampled_at: '2026-01-05 11:00:00', value: 90 }] };
    const hour = { avg: 40, stddev: 5, lower: 30, upper: 50, sample_count: 200, any_day: true };
    overview.band = { sensitivity: 2, min_samples: 10, rule: { id: 1, name: 'Core CPU' }, hours: [], bands: Array(168).fill(hour) };
    const html = render(['/devices/5']);
    expect(overview.asked).toEqual(expect.arrayContaining(['cpu_percent', 'memory_percent', 'response_time_ms', 'packet_loss_pct']));
    expect(html).toContain('Shaded: the normal range learned for each hour, 2 standard deviations either side of the usual value, from the baseline rule Core CPU.');

    // No baseline learned: no shading and no caption.
    overview.band = { ...overview.band, bands: Array(168).fill(null) };
    expect(render(['/devices/5'])).not.toContain('Shaded:');
    overview.cpu = undefined;
    overview.band = undefined;
  });

  it('says under a chart what the period before holds while comparing', () => {
    overview.cpu = { data: [{ sampled_at: '2026-01-05 09:00:00', value: 40 }] };
    const window = { start: new Date('2026-01-03T12:00:00Z'), end: new Date('2026-01-04T12:00:00Z'), shiftMs: 86_400_000 };
    const before = (data: unknown[]) => ({ error: null, data: { ...window, result: { data } } });
    overview.previous = before([]);
    expect(render(['/devices/5'])).toContain('No samples in the period before, ');
    overview.previous = before([{ sampled_at: '2026-01-04 09:00:00', value: 10 }]);
    expect(render(['/devices/5'])).toContain('Dashed: the period before, ');
    overview.cpu = undefined;
    overview.previous = undefined;
  });

  it('opens a trace from or to the device, for a user who has the map', () => {
    expect(render(['/devices/5'])).not.toContain('/topology');
    auth.feature_access = ['topology'];
    const html = render(['/devices/5']);
    auth.feature_access = [];
    expect(html).toContain('href="/topology?trace_src=192.0.2.10"');
    expect(html).toContain('href="/topology?trace_dst=192.0.2.10"');
  });

  it('Show on map zooms in on the device and its neighbors (neighbors=1)', () => {
    auth.feature_access = ['topology'];
    const html = render(['/devices/5']);
    auth.feature_access = [];
    expect(html).toContain('href="/topology?host=5&amp;neighbors=1"');
  });

  it('Back returns to the page it came from, else to Devices', () => {
    expect(render(['/monitoring/alerts?severity=critical', '/devices/5'])).toContain('← Back');
    expect(render(['/devices/5'])).toContain('← Devices');
  });
});
