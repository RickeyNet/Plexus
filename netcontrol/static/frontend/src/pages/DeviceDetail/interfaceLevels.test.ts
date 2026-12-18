import { describe, expect, it } from 'vitest';

import type { InterfaceTimeSeriesEntry } from '@/api/deviceDetail';
import type { MonitoringAlert } from '@/api/monitoring';

import { formatPct, interfaceLoad, opticAlarms } from './interfaceLevels';

const row = (over: Partial<InterfaceTimeSeriesEntry>): InterfaceTimeSeriesEntry => ({
  if_index: 1,
  sampled_at: '2026-01-01T00:00:00Z',
  if_speed_mbps: 1000,
  in_rate_bps: 0,
  out_rate_bps: 0,
  utilization_pct: 0,
  ...over,
});

const alert = (message: string, over: Partial<MonitoringAlert> = {}): MonitoringAlert =>
  ({ id: 1, host_id: 1, metric: 'optic_level_alarm', severity: 'warning', message, acknowledged: false, ...over }) as MonitoringAlert;

describe('interfaceLoad', () => {
  it('takes the newest sample and the peak, whatever the order', () => {
    const l = interfaceLoad([
      row({ sampled_at: '2026-01-01T02:00:00Z', utilization_pct: 12.34, in_rate_bps: 5e8 }),
      row({ sampled_at: '2026-01-01T01:00:00Z', utilization_pct: 80 }),
    ]);
    expect(l).toMatchObject({ speedMbps: 1000, latestPct: 12.34, peakPct: 80, inBps: 5e8, samples: 2 });
    expect(formatPct(l.latestPct)).toBe('12.3%');
  });

  it('shows no percent when the speed is unknown', () => {
    const l = interfaceLoad([row({ if_speed_mbps: 0, utilization_pct: null, in_rate_bps: 1000 })]);
    expect(l).toMatchObject({ speedMbps: null, latestPct: null, peakPct: null, inBps: 1000 });
    expect(formatPct(null)).toBe('-');
  });

  it('keeps 0% as a reading, not as missing', () => {
    expect(interfaceLoad([row({ utilization_pct: 0 })]).latestPct).toBe(0);
  });

  it('has nothing without samples', () => {
    expect(interfaceLoad([])).toEqual({ speedMbps: null, latestPct: null, peakPct: null, inBps: null, outBps: null, samples: 0 });
  });
});

describe('opticAlarms', () => {
  it('matches the interface name as a whole token and skips cleared alarms', () => {
    const alerts = [
      alert('Optic on Te1/0/1 is in a critical alarm (receive power low) (-31.2 dBm)'),
      alert('Optic on Te1/0/10 is in a warning alarm'),
      alert('Optic on Te1/0/1 is in a warning alarm', { cleared_at: '2026-01-01T00:00:00Z' }),
      alert('Te1/0/1 is down', { metric: 'if_status' }),
    ];
    const hit = opticAlarms(alerts, 'Te1/0/1');
    expect(hit).toHaveLength(1);
    expect(hit[0].message).toContain('-31.2 dBm');
  });

  it('matches nothing for an empty name', () => {
    expect(opticAlarms([alert('Optic on x')], ' ')).toEqual([]);
  });
});
