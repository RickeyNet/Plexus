import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { describe, expect, it, vi } from 'vitest';

const state = vi.hoisted(() => ({
  asked: [] as { period: string; count: number }[],
  rows: [
    { host_id: 2, hostname: 'core-rtr1', if_index: 7, if_name: 'eth0', if_speed_mbps: 10000, utilization_pct: 75, peak_utilization_pct: 100, sample_count: 4 },
    { host_id: 1, hostname: 'edge-sw1', if_index: 1, if_name: 'Gi0/1', if_speed_mbps: 1000, utilization_pct: 40.04, peak_utilization_pct: 60, sample_count: 2 },
  ] as unknown[],
  loss: [
    { host_id: 5, hostname: 'wan-rtr1', ip_address: '192.0.2.5', value: 12.54, peak_value: 40, sample_count: 3 },
  ] as unknown[],
  response: [] as unknown[],
  flaps: [
    { host_id: 3, hostname: 'dist-sw2', if_index: 4, if_name: 'Gi1/0/4', flap_count: 7, last_change_at: '2026-12-18 03:20:37' },
  ] as unknown[],
  alerts: [
    { host_id: 6, hostname: 'fw-edge1', ip_address: '198.51.100.6', alert_count: 9, open_count: 2, critical_count: 1 },
  ] as unknown[],
}));

vi.mock('@/api/dashboard', () => ({
  useTopInterfaceUtilization: (a: { period: string; count: number }) => {
    state.asked.push(a);
    return { isPending: false, error: null, data: state.rows };
  },
  useTopDeviceLoss: () => ({ isPending: false, error: null, data: state.loss }),
  useTopDeviceResponseTime: () => ({ isPending: false, error: null, data: state.response }),
  useTopInterfaceFlaps: () => ({ isPending: false, error: null, data: state.flaps }),
  useTopDeviceAlerts: () => ({ isPending: false, error: null, data: state.alerts }),
}));

import { TopLists } from './TopLists';
import { flapRowKey } from './flapRowKey';

const render = (url: string) =>
  renderToStaticMarkup(
    <MemoryRouter initialEntries={[url]}>
      <TopLists />
    </MemoryRouter>,
  );

describe('TopLists', () => {
  it('lists the interfaces in the order given with their percentages', () => {
    const html = render('/top-lists');
    expect(html.indexOf('core-rtr1')).toBeLessThan(html.indexOf('edge-sw1'));
    expect(html).toContain('75.0%');
    expect(html).toContain('40.0%');
    expect(html).toContain('10 Gbps');
    expect(state.asked.at(-1)).toEqual({ period: '6h', count: 10 });
  });
  it('ranks the devices by loss and says so when nobody has a response time', () => {
    const html = render('/top-lists');
    expect(html).toContain('Devices by packet loss');
    expect(html).toContain('wan-rtr1');
    expect(html).toContain('12.5%');
    expect(html).toContain('192.0.2.5');
    expect(html).toContain('No response times in this period');
  });
  it('ranks flapping interfaces and the devices with the most alerts', () => {
    const html = render('/top-lists');
    expect(html).toContain('Flapping interfaces');
    expect(html).toContain('dist-sw2');
    expect(html).toContain('Gi1/0/4');
    expect(html).toContain('Devices with the most alerts');
    expect(html).toContain('fw-edge1');
    expect(html).toContain('198.51.100.6');
  });
  it('gives flapping rows of one device with no interface number distinct keys', () => {
    const row = { host_id: 3, hostname: 'dist-sw2', if_index: null, if_name: '', flap_count: 7, last_change_at: '2026-12-18 03:20:37' };
    expect(flapRowKey(row, 0)).not.toBe(flapRowKey(row, 1));
    expect(flapRowKey({ ...row, if_index: 4 }, 0)).toBe(flapRowKey({ ...row, if_index: 4 }, 1));
  });
  it('reads the count and period from the address, with a fallback for bad values', () => {
    render('/top-lists?count=50&period=24h');
    expect(state.asked.at(-1)).toEqual({ period: '24h', count: 50 });
    render('/top-lists?count=3&period=9d');
    expect(state.asked.at(-1)).toEqual({ period: '6h', count: 10 });
  });
  it('offers every count as an option, the chosen one selected', () => {
    const html = render('/top-lists?count=20');
    expect(html).toContain('Top 100');
    expect(html).toMatch(/<option value="20" selected="">Top 20<\/option>|<option selected="" value="20">/);
  });
});
