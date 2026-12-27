import { describe, expect, it } from 'vitest';

import {
  devicesListLink,
  parseDownFilter,
  parseMonitoredBy,
  parseProblems,
  summaryTiles,
} from './devicesList';

describe('Devices list URL', () => {
  it('builds the filtered list links', () => {
    expect(devicesListLink()).toBe('/monitoring');
    expect(devicesListLink({ problems: true })).toBe('/monitoring?problems=1');
    expect(devicesListLink({ down: 'vpn_down' })).toBe('/monitoring?down=vpn_down');
  });

  it('reads only valid values from the URL', () => {
    expect(parseProblems('1')).toBe(true);
    expect(parseProblems('true')).toBeNull();
    expect(parseDownFilter('if_down')).toBe('if_down');
    expect(parseDownFilter('cpu')).toBeNull();
    expect(parseMonitoredBy('ping')).toBe('ping');
    expect(parseMonitoredBy('')).toBeNull();
    expect(parseMonitoredBy('nobody')).toBeNull();
  });

  it('shows the number of devices that are Off, only when there are some', () => {
    const tile = summaryTiles({ monitored_hosts: 9, off_hosts: 3 }).find((t) => t.label === 'Not monitored');
    expect(tile).toMatchObject({ value: 3, to: '/monitoring?by=off' });
    expect(summaryTiles({ monitored_hosts: 9, off_hosts: 0 }).map((t) => t.label)).not.toContain('Not monitored');
    expect(summaryTiles(undefined).map((t) => t.label)).not.toContain('Not monitored');
  });

  it('links each count of the summary strip to the rows it counts', () => {
    const tiles = summaryTiles({ monitored_hosts: 9, interfaces_down: 2, vpn_tunnels_down: 0, open_alerts: 4, avg_cpu: 85 });
    const byLabel = Object.fromEntries(tiles.map((t) => [t.label, t]));
    expect(byLabel.Devices.to).toBe('/monitoring');
    expect(byLabel['IF Down']).toMatchObject({ value: 2, tone: 'warning', to: '/monitoring/devices/interfaces' });
    expect(byLabel['VPN Down']).toMatchObject({ value: 0, tone: undefined, to: '/monitoring?down=vpn_down' });
    expect(byLabel['Open Alerts']).toMatchObject({ value: 4, tone: 'danger', to: '/monitoring/alerts' });
    // Averages and totals of things with no list here stay text.
    expect(byLabel['Avg CPU']).toMatchObject({ value: '85%', tone: 'danger' });
    expect(byLabel['Avg CPU'].to).toBeUndefined();
    expect(byLabel['IF Up'].to).toBeUndefined();
    expect(summaryTiles(undefined).every((t) => t.value === '-')).toBe(true);
  });
});
