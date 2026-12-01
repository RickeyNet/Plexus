import { describe, expect, it } from 'vitest';

import type { DeviceHealth } from '@/api/dashboard';

import {
  HEALTH_COLORS,
  HEALTH_LABELS,
  SEVERITY_ORDER,
  classifyDeviceHealth,
  countDeviceHealth,
  countPingOnly,
  hasSnmpData,
  pingOnlyHint,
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
