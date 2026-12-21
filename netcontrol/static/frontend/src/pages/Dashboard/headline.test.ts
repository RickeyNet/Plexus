import { describe, expect, it } from 'vitest';

import type { DeviceHealth } from '@/api/dashboard';

import { dashboardHeadline, devicesNeedingAttention } from './headline';

const ok = (id: number): DeviceHealth => ({ host_id: id, hostname: `sw-${id}`, poll_status: 'ok', cpu_percent: 10, memory_percent: 20 });
const down = (id: number): DeviceHealth => ({ host_id: id, hostname: `sw-${id}`, poll_status: 'error' });
const hot = (id: number): DeviceHealth => ({ host_id: id, hostname: `sw-${id}`, poll_status: 'ok', cpu_percent: 99, memory_percent: 20 });

describe('dashboardHeadline', () => {
  it('counts devices that are down, critical or warning, with an action to the list', () => {
    const devices = [ok(1), ok(2), down(3), hot(4)];
    expect(devicesNeedingAttention(devices)).toBe(2);
    const h = dashboardHeadline(devices);
    expect(h?.text).toBe('2 of 4 devices need attention');
    expect(h?.attention).toBe(true);
    expect(h?.action?.label).toBe('Show devices');
    expect(h?.action?.to).toContain('problems=1');
  });

  it('leaves the devices button off when the user cannot open Monitoring', () => {
    const h = dashboardHeadline([down(1)], 0, false);
    expect(h?.text).toBe('1 of 1 device needs attention');
    expect(h?.action).toBeUndefined();
  });

  it('uses the singular for one device', () => {
    expect(dashboardHeadline([down(1)])?.text).toBe('1 of 1 device needs attention');
  });

  it('says all clear when nothing is wrong', () => {
    const h = dashboardHeadline([ok(1), ok(2)]);
    expect(h?.text).toBe('All clear: nothing needs attention across 2 devices');
    expect(h?.attention).toBe(false);
    expect(h?.action).toBeUndefined();
  });

  it('falls back to critical alerts when every device is fine', () => {
    expect(dashboardHeadline([ok(1)], 3)?.text).toBe('3 critical alerts are open');
    expect(dashboardHeadline([ok(1)], 1)?.text).toBe('1 critical alert is open');
  });

  it('shows nothing when no device is watched yet', () => {
    expect(dashboardHeadline([])).toBeNull();
  });
});
