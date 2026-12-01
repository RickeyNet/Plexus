import { describe, expect, it } from 'vitest';

import type { DeviceHealth } from '@/api/dashboard';

import { USAGE_THRESHOLDS, classifyDeviceHealth } from './helpers';
import {
  formatErrorRate,
  formatUsagePct,
  hasUsageData,
  interfaceLabel,
  topDevicesBy,
  usageStatus,
} from './topDevices';

function dev(host_id: number, hostname: string, cpu?: number | null, memory?: number | null): DeviceHealth {
  return { host_id, hostname, ip_address: `192.0.2.${host_id}`, poll_status: 'ok', cpu_percent: cpu, memory_percent: memory };
}

describe('topDevicesBy', () => {
  it('lists only devices with a value, highest first, ties by name, at most the limit', () => {
    const devices = [
      dev(1, 'sw-c.example.com', 40, 10),
      dev(2, 'sw-a.example.com', 92, null),
      dev(3, 'sw-b.example.com', 40, 50),
      dev(4, 'ping-only.example.com', null, null),
      dev(5, 'sw-d.example.com', 80, 96),
      dev(6, 'sw-e.example.com', 5, 1),
      dev(7, 'sw-f.example.com', 3, 2),
    ];
    expect(topDevicesBy(devices, 'cpu').map((r) => [r.name, r.value])).toEqual([
      ['sw-a.example.com', 92],
      ['sw-d.example.com', 80],
      ['sw-b.example.com', 40],
      ['sw-c.example.com', 40],
      ['sw-e.example.com', 5],
    ]);
    expect(topDevicesBy(devices, 'memory', 2).map((r) => r.name)).toEqual(['sw-d.example.com', 'sw-b.example.com']);
    expect(topDevicesBy([dev(1, 'a', null, null)], 'cpu')).toEqual([]);
  });

  it('names a device without a hostname by its address', () => {
    const [row] = topDevicesBy([{ host_id: 9, ip_address: '198.51.100.9', cpu_percent: 12 }], 'cpu');
    expect(row.name).toBe('198.51.100.9');
  });

  it('rates each row against the dashboard health levels', () => {
    const rows = topDevicesBy([dev(1, 'a', 95), dev(2, 'b', 75), dev(3, 'c', 74.9)], 'cpu');
    expect(rows.map((r) => r.status)).toEqual(['critical', 'warning', 'healthy']);
  });
});

describe('usageStatus', () => {
  it('uses the levels classifyDeviceHealth rates a device by', () => {
    for (const metric of ['cpu', 'memory'] as const) {
      const key = metric === 'cpu' ? 'cpu_percent' : 'memory_percent';
      const { warning, critical } = USAGE_THRESHOLDS[metric];
      for (const value of [warning - 0.1, warning, critical - 0.1, critical]) {
        const health = classifyDeviceHealth({ poll_status: 'ok', [key]: value });
        expect(usageStatus(metric, value)).toBe(health);
      }
    }
  });
});

describe('hasUsageData', () => {
  it('is true when some device reports CPU or memory', () => {
    expect(hasUsageData([dev(1, 'a'), dev(2, 'b', null, 3)])).toBe(true);
    expect(hasUsageData([dev(1, 'a'), { host_id: 2, if_up_count: 4 }])).toBe(false);
    expect(hasUsageData([])).toBe(false);
  });
});

describe('formatting', () => {
  it('formats percentages', () => {
    expect(formatUsagePct(87.4)).toBe('87%');
    expect(formatUsagePct(4.46)).toBe('4.5%');
    expect(formatUsagePct(0)).toBe('0%');
  });

  it('formats error rates', () => {
    expect(formatErrorRate(12.44)).toBe('12.4/s');
    expect(formatErrorRate(0.05)).toBe('0.05/s');
    expect(formatErrorRate(1234.5)).toBe('1230/s');
    expect(formatErrorRate(0.0004)).toBe('<0.001/s');
  });

  it('labels an interface by name, else by index', () => {
    expect(interfaceLabel({ if_name: 'Gi0/1', if_index: 1 })).toBe('Gi0/1');
    expect(interfaceLabel({ if_name: '', if_index: 7 })).toBe('ifIndex 7');
    expect(interfaceLabel({ if_name: '', if_index: null })).toBe('Unknown interface');
  });
});
