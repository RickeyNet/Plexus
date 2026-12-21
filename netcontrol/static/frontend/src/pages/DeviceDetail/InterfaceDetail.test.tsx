import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { InterfaceTimeSeriesResult, MonitoringPoll } from '@/api/deviceDetail';
import type { MonitoringAlert } from '@/api/monitoring';

import { InterfaceDetail } from './InterfaceDetail';

const state = vi.hoisted(() => ({
  alerts: [] as unknown[],
  loading: false,
  opticsError: false,
  neighbors: [] as unknown[],
  neighborsError: false,
  chartProps: [] as Record<string, unknown>[],
  auth: { role: 'admin', feature_access: [] as string[] } as Record<string, unknown>,
}));

vi.mock('./HostChart', () => ({
  HostChart: (props: Record<string, unknown>) => {
    state.chartProps.push(props);
    return null;
  },
}));
vi.mock('./ErrorTrendingTab', () => ({ InterfaceErrors: () => null }));
vi.mock('./QosTab', () => ({ InterfaceQos: () => null }));
vi.mock('@/api/deviceDetail', () => ({
  useInterfaceErrorSummary: () => ({ data: undefined, isLoading: false }),
}));
vi.mock('@/api/deviceNeighbors', () => ({
  useDeviceNeighbors: () => ({
    data: state.neighborsError ? undefined : { host_id: 1, neighbors: state.neighbors },
    isLoading: false,
    isError: state.neighborsError,
  }),
}));
vi.mock('@/api/auth', () => ({ useAuthStatus: () => ({ data: state.auth }) }));
vi.mock('@/api/qos', () => ({ useHostQos: () => ({ data: undefined, isLoading: false }) }));
vi.mock('@/api/monitoring', () => ({
  useMonitoringAlerts: () => ({ data: state.opticsError ? undefined : { alerts: state.alerts }, isLoading: state.loading, isError: state.opticsError }),
}));

const poll = {
  if_details: [{ if_index: 7, name: 'Te1/0/1', status: 'up', speed_mbps: 10000 }],
} as unknown as MonitoringPoll;

const ifData = (rows: Record<string, unknown>[]) =>
  ({ data: rows.map((r) => ({ if_index: 7, sampled_at: '2026-01-01T00:00:00Z', ...r })) }) as unknown as InterfaceTimeSeriesResult;

function render(data: InterfaceTimeSeriesResult) {
  return renderToStaticMarkup(
    <MemoryRouter>
      <InterfaceDetail
        hostId={1}
        range="24h"
        name="Te1/0/1"
        ifData={data}
        latestPoll={poll}
        closeTo="/devices/1"
      />
    </MemoryRouter>,
  );
}

describe('InterfaceDetail load and optics', () => {
  beforeEach(() => {
    state.alerts = [];
    state.loading = false;
    state.opticsError = false;
    state.neighbors = [];
    state.neighborsError = false;
    state.chartProps = [];
    state.auth = { role: 'admin', feature_access: [] };
  });

  it('names the saved traffic chart after the interface', () => {
    render(ifData([{ in_rate_bps: 5, out_rate_bps: 6 }]));
    expect(state.chartProps).toHaveLength(1);
    expect(state.chartProps[0].downloadName).toBe('Traffic Te1/0/1');
  });

  it('shows speed, utilization percent and rates', () => {
    const html = render(ifData([{ if_speed_mbps: 10000, utilization_pct: 42.5, in_rate_bps: 4.25e9, out_rate_bps: 1e6 }]));
    expect(html).toContain('10 Gbps');
    expect(html).toContain('42.5%');
    expect(html).toContain('4.25 Gbps');
    expect(html).toContain('1.00 Mbps');
  });

  it('says so, with no percent, when the speed is unknown', () => {
    const html = render(ifData([{ if_speed_mbps: 0, utilization_pct: null, in_rate_bps: 5 }]));
    expect(html).toContain('Unknown');
    expect(html).toContain('reports no speed');
    expect(html).not.toContain('NaN');
  });

  it('lists the open optic alarm of this interface only', () => {
    state.alerts = [
      { id: 1, metric: 'optic_level_alarm', severity: 'critical', message: 'Optic on Te1/0/1 is in a critical alarm (-31.2 dBm)' },
      { id: 2, metric: 'optic_level_alarm', severity: 'warning', message: 'Optic on Te1/0/2 is in a warning alarm' },
    ] as MonitoringAlert[];
    const html = render(ifData([{ if_speed_mbps: 10000, utilization_pct: 1 }]));
    expect(html).toContain('-31.2 dBm');
    expect(html).not.toContain('Te1/0/2');
  });

  it('tells that no optic level is held when no alarm is open', () => {
    const html = render(ifData([{ if_speed_mbps: 10000, utilization_pct: 1 }]));
    expect(html).toContain('No optic alarm is open for this interface');
  });

  it('says the optic alarms could not be loaded instead of reporting none open', () => {
    state.opticsError = true;
    const html = render(ifData([{ if_speed_mbps: 10000, utilization_pct: 1 }]));
    expect(html).toContain('The optic alarms could not be loaded');
    expect(html).not.toContain('No optic alarm is open');
  });
});

describe('InterfaceDetail connected device', () => {
  const data = () => ifData([{ if_speed_mbps: 10000, utilization_pct: 1 }]);
  const neighbor = (o: Record<string, unknown>) => ({
    local_interface: 'TenGigabitEthernet1/0/1',
    neighbor_host_id: 5,
    neighbor_name: 'dist-sw-1',
    neighbor_ip: '192.0.2.5',
    neighbor_interface: 'Te1/0/24',
    protocol: 'lldp',
    ...o,
  });

  beforeEach(() => {
    state.alerts = [];
    state.loading = false;
    state.neighbors = [];
    state.neighborsError = false;
  });

  it('links a known readable neighbor on this port, matching the short port name', () => {
    state.neighbors = [neighbor({}), neighbor({ local_interface: 'Te1/0/2', neighbor_host_id: 6, neighbor_name: 'other-sw' })];
    const html = render(data());
    expect(html).toContain('href="/devices/5"');
    expect(html).toContain('dist-sw-1');
    expect(html).toContain('Te1/0/24');
    expect(html).toContain('LLDP');
    expect(html).not.toContain('other-sw');
  });

  it('shows an unknown peer by its announced name, unlinked', () => {
    state.neighbors = [neighbor({ neighbor_host_id: null, neighbor_name: 'phone-0042', neighbor_ip: '' })];
    const html = render(data());
    expect(html).toContain('phone-0042');
    expect(html).not.toMatch(/<a [^>]*>phone-0042/);
  });

  it('shows nothing of a peer the server left out as unreadable', () => {
    state.neighbors = [];
    const html = render(data());
    expect(html).toContain('No connected device is reported on this interface');
    expect(html).not.toContain('dist-sw-1');
  });

  it('says so when the neighbors cannot be loaded', () => {
    state.neighborsError = true;
    expect(render(data())).toContain('The connected device could not be loaded.');
  });

  it('offers Compare metrics only to a user who has the monitoring feature', () => {
    expect(render(data())).toContain('Compare metrics');
    state.auth = { role: 'user', feature_access: ['inventory'] };
    expect(render(data())).not.toContain('Compare metrics');
    state.auth = { role: 'user', feature_access: ['monitoring'] };
    expect(render(data())).toContain('Compare metrics');
  });
});
