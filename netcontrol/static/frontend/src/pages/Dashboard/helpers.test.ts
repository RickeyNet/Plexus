import { describe, expect, it } from 'vitest';

import type { DeviceHealth, MetricSample } from '@/api/dashboard';
import { sortRows } from '@/lib/useTableSort';

import {
  panelHosts,
  DEVICE_COLUMN_COMPARATORS,
  DEVICE_COLUMN_FIRST_DIR,
  HEALTH_COLORS,
  HEALTH_LABELS,
  SEVERITY_ORDER,
  classifyDeviceHealth,
  countDeviceHealth,
  countPingOnly,
  dashboardFreshness,
  deviceRowKeys,
  deviceTieBreak,
  hasSnmpData,
  meanSampleValue,
  parsePanelQuery,
  pingOnlyHint,
  sampleValue,
} from './helpers';

const device = (over: Partial<DeviceHealth>): DeviceHealth => over as DeviceHealth;

describe('countDeviceHealth', () => {
  it('counts each device under its health status', () => {
    const counts = countDeviceHealth([
      device({ cpu_percent: 10, memory_percent: 20 }),
      device({ cpu_percent: 80 }),
      device({ cpu_percent: 95 }),
      device({ poll_status: 'error' }),
      device({}),
      device({ cpu_percent: 5 }),
      device({ poll_status: 'ok', icmp_alive: true }),
    ]);
    expect(counts).toEqual({ healthy: 2, warning: 1, critical: 1, down: 1, unknown: 1, reachable: 1 });
  });

  it('returns zeros for no devices', () => {
    expect(countDeviceHealth([])).toEqual({ healthy: 0, warning: 0, critical: 0, down: 0, unknown: 0, reachable: 0 });
  });
});

describe('classifyDeviceHealth: reachable', () => {
  it('is reachable when an ok poll has a live ping and no CPU or memory', () => {
    expect(classifyDeviceHealth(device({ poll_status: 'ok', icmp_alive: true }))).toBe('reachable');
    expect(classifyDeviceHealth(device({ poll_status: 'ok', icmp_alive: 1 }))).toBe('reachable');
  });

  it('stays healthy with CPU or memory, whatever the ping says', () => {
    expect(classifyDeviceHealth(device({ poll_status: 'ok', icmp_alive: true, cpu_percent: 10 }))).toBe('healthy');
    expect(classifyDeviceHealth(device({ poll_status: 'ok', icmp_alive: false, memory_percent: 10 }))).toBe('healthy');
  });

  it('stays unknown without a live ping or an ok poll', () => {
    expect(classifyDeviceHealth(device({ poll_status: 'ok', icmp_alive: false }))).toBe('unknown');
    expect(classifyDeviceHealth(device({ poll_status: 'ok', icmp_alive: 0 }))).toBe('unknown');
    expect(classifyDeviceHealth(device({ poll_status: 'ok', icmp_alive: null }))).toBe('unknown');
    expect(classifyDeviceHealth(device({ icmp_alive: true }))).toBe('unknown');
  });

  it('lets a warning or a failed poll win over the ping', () => {
    expect(classifyDeviceHealth(device({ poll_status: 'ok', icmp_alive: true, if_down_count: 1 }))).toBe('warning');
    // Down interfaces the alert scope does not count are not a warning.
    const unused = device({ poll_status: 'ok', icmp_alive: true, cpu_percent: 10, if_down_count: 20, if_down_alert_count: 0 });
    expect(classifyDeviceHealth(unused)).toBe('healthy');
    expect(classifyDeviceHealth({ ...unused, if_down_alert_count: 1 })).toBe('warning');
    expect(classifyDeviceHealth(device({ poll_status: 'ok', icmp_alive: true, packet_loss_pct: 60 }))).toBe('critical');
    expect(classifyDeviceHealth(device({ poll_status: 'error', icmp_alive: true }))).toBe('down');
  });
});

describe('health labels, colours and order', () => {
  it('has one label and colour per status and sorts worst first', () => {
    expect(Object.keys(HEALTH_LABELS).sort()).toEqual(Object.keys(SEVERITY_ORDER).sort());
    expect(Object.keys(HEALTH_COLORS).sort()).toEqual(Object.keys(SEVERITY_ORDER).sort());
    const order = Object.entries(SEVERITY_ORDER)
      .sort((a, b) => a[1] - b[1])
      .map(([k]) => k);
    expect(order).toEqual(['down', 'critical', 'warning', 'unknown', 'reachable', 'healthy']);
    expect(HEALTH_LABELS.reachable).toBe('Reachable');
  });

  it('gives reachable a colour of its own', () => {
    const others = (['healthy', 'warning', 'critical', 'unknown'] as const).map((k) => HEALTH_COLORS[k]);
    expect(others).not.toContain(HEALTH_COLORS.reachable);
  });
});

describe('SNMP data and the ping-only hint', () => {
  it('sees SNMP data in CPU, memory or interface counts', () => {
    expect(hasSnmpData(device({ cpu_percent: 0 }))).toBe(true);
    expect(hasSnmpData(device({ memory_percent: 5 }))).toBe(true);
    expect(hasSnmpData(device({ if_up_count: 4 }))).toBe(true);
    expect(hasSnmpData(device({ if_down_count: 1 }))).toBe(true);
    expect(hasSnmpData(device({ if_up_count: 0, if_down_count: 0, cpu_percent: null }))).toBe(false);
    expect(hasSnmpData(device({ poll_status: 'ok', icmp_alive: true }))).toBe(false);
  });

  it('counts the devices that answered the ping and gave no SNMP data', () => {
    const n = countPingOnly([
      device({ poll_status: 'ok', icmp_alive: true }), // reachable
      device({ poll_status: 'ok', icmp_alive: 1 }), // reachable (stored as an integer)
      device({ poll_status: 'ok' }), // unknown: no ping ran
      device({ poll_status: 'ok', icmp_alive: false }), // unknown: no ping reply
      device({ poll_status: 'ok', icmp_alive: true, if_up_count: 3 }), // interfaces from SNMP
      device({ poll_status: 'error' }), // down
      device({}), // no poll result
      device({ poll_status: 'ok', cpu_percent: 10 }), // healthy
    ]);
    expect(n).toBe(2);
  });

  it('words the hint for one device and for several', () => {
    expect(pingOnlyHint(1)).toBe('1 device answers ping only.');
    expect(pingOnlyHint(3)).toBe('3 devices answer ping only.');
  });
});

describe('deviceRowKeys', () => {
  it('keeps each device on the same key when the order changes', () => {
    const a = device({ host_id: 1, hostname: 'sw-a', ip_address: '192.0.2.1', cpu_percent: 10 });
    const b = device({ host_id: 2, hostname: 'sw-b', ip_address: '192.0.2.2', cpu_percent: 90 });
    const byName = sortRows([b, a], DEVICE_COLUMN_COMPARATORS, { key: 'hostname', dir: 'asc' });
    const byCpu = sortRows([a, b], DEVICE_COLUMN_COMPARATORS, { key: 'cpu', dir: 'desc' });
    const keyOf = (list: DeviceHealth[], d: DeviceHealth) => deviceRowKeys(list)[list.indexOf(d)];
    expect(keyOf(byName, a)).toBe(keyOf(byCpu, a));
    expect(keyOf(byName, b)).toBe(keyOf(byCpu, b));
  });

  it('keeps rows distinct when two devices without an id share name and address', () => {
    const keys = deviceRowKeys([
      device({ hostname: 'edge', ip_address: '198.51.100.7' }),
      device({ hostname: 'edge', ip_address: '198.51.100.7' }),
      device({}),
    ]);
    expect(new Set(keys).size).toBe(3);
  });
});

describe('Devices table sorting', () => {
  const down = device({ host_id: 1, hostname: 'sw-b', poll_status: 'error' });
  const warn = device({ host_id: 2, hostname: 'sw-10', poll_status: 'ok', cpu_percent: 80, if_down_count: 2 });
  const ok = device({ host_id: 3, hostname: 'sw-2', poll_status: 'ok', cpu_percent: 10, if_down_count: 0 });
  const noCpu = device({ host_id: 4, hostname: 'sw-a', poll_status: 'ok', icmp_alive: true });
  const all = [ok, noCpu, warn, down];
  const order = (key: keyof typeof DEVICE_COLUMN_COMPARATORS, dir: 'asc' | 'desc') =>
    sortRows(all, DEVICE_COLUMN_COMPARATORS, { key, dir }, deviceTieBreak).map((d) => d.host_id);

  it('puts the worst status first when ascending', () => {
    expect(order('status', 'asc')).toEqual([1, 2, 4, 3]);
  });

  it('sorts host names naturally (sw-2 before sw-10)', () => {
    expect(order('hostname', 'asc')).toEqual([3, 2, 4, 1]);
  });

  it('ranks the highest CPU and the most interfaces down first, with no value last by name', () => {
    expect(order('cpu', DEVICE_COLUMN_FIRST_DIR.cpu!)).toEqual([2, 3, 4, 1]);
    expect(order('interfaces', DEVICE_COLUMN_FIRST_DIR.interfaces!)).toEqual([2, 3, 4, 1]);
  });

  it('starts the date and load columns at the top, the text columns ascending', () => {
    expect(DEVICE_COLUMN_FIRST_DIR.polled).toBe('desc');
    expect(DEVICE_COLUMN_FIRST_DIR.hostname).toBeUndefined();
  });
});

describe('dashboardFreshness', () => {
  const REFRESH = 60_000;
  const NOW = 1_000_000_000;

  it('is fresh within two refreshes', () => {
    expect(dashboardFreshness(NOW - 30_000, NOW, false, REFRESH)).toBe('fresh');
    expect(dashboardFreshness(NOW - 2 * REFRESH, NOW, false, REFRESH)).toBe('fresh');
  });

  it('is stale once two refreshes and the slack have passed', () => {
    expect(dashboardFreshness(NOW - 2 * REFRESH - 16_000, NOW, false, REFRESH)).toBe('stale');
  });

  it('says a failed refresh first, whatever the age', () => {
    expect(dashboardFreshness(NOW - 1_000, NOW, true, REFRESH)).toBe('failed');
  });

  it('is never stale before the first fetch', () => {
    expect(dashboardFreshness(0, NOW, false, REFRESH)).toBe('fresh');
  });
});

describe('sampleValue / meanSampleValue', () => {
  const sample = (over: Partial<MetricSample>): MetricSample => over;

  it('prefers the bucket average and gives null for a sample with no value', () => {
    expect(sampleValue(sample({ val_avg: 4, value: 9 }))).toBe(4);
    expect(sampleValue(sample({ value: 9 }))).toBe(9);
    expect(sampleValue(sample({ val_avg: null, value: null }))).toBeNull();
  });

  it('leaves samples with no value out of the mean', () => {
    expect(meanSampleValue([sample({ value: 80 }), sample({ value: null }), sample({ val_avg: 60 })])).toBe(70);
  });

  it('gives null rather than 0 when no sample carries a value', () => {
    expect(meanSampleValue([sample({}), sample({ value: null })])).toBeNull();
    expect(meanSampleValue([])).toBeNull();
  });
});

describe('parsePanelQuery', () => {
  it('reads the stored query', () => {
    expect(parsePanelQuery('{"metric": "cpu_percent", "host": "*"}')).toEqual({ metric: 'cpu_percent', host: '*' });
  });

  it('is empty for text that holds no object', () => {
    expect(parsePanelQuery(undefined)).toEqual({});
    expect(parsePanelQuery('null')).toEqual({});
    expect(parsePanelQuery('[1]')).toEqual({});
    expect(parsePanelQuery('{')).toEqual({});
  });
});

describe('panelHosts', () => {
  it('lists each host of the samples once, with its id', () => {
    const items: MetricSample[] = [
      { hostname: 'core-sw-1', host_id: 1, value: 1 },
      { hostname: 'core-sw-1', host_id: 1, value: 2 },
      { host_id: 4, value: 3 },
    ];
    expect(panelHosts(items)).toEqual([
      { hostId: 1, name: 'core-sw-1' },
      { hostId: 4, name: 'host-4' },
    ]);
  });
});
