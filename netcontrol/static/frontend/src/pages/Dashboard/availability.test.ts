import { describe, expect, it } from 'vitest';

import type { DeviceHealth } from '@/api/dashboard';
import type { AvailabilityHost } from '@/api/monitoring';

import {
  describeDownDevice,
  downDeviceName,
  downDeviceSummaryItems,
  downDevices,
  leastAvailable,
} from './availability';

const NOW = Date.parse('2026-03-10T12:00:00Z');

const device = (over: Partial<DeviceHealth>): DeviceHealth => ({ poll_status: 'error', ...over });

describe('downDevices', () => {
  it('lists only the devices whose last poll failed', () => {
    const rows = downDevices(
      [
        device({ host_id: 1, hostname: 'core-01', poll_status: 'ok', icmp_alive: true }),
        device({ host_id: 2, hostname: 'acc-01', cpu_percent: 99, poll_status: 'ok' }),
        device({ host_id: 3, hostname: 'acc-02' }),
      ],
      NOW,
    );
    expect(rows.map(downDeviceName)).toEqual(['acc-02']);
  });

  it('puts root causes first, then failed polls, then the devices behind a root cause', () => {
    const rows = downDevices(
      [
        device({ host_id: 1, hostname: 'acc-01', reachability: 'unreachable', unreachable_behind: ['dist-01'], down_since: '2026-03-10 11:00:00' }),
        device({ host_id: 2, hostname: 'lone-01', reachability: '' }),
        device({ host_id: 3, hostname: 'dist-01', reachability: 'down', down_since: '2026-03-10 10:00:00' }),
        device({ host_id: 4, hostname: 'edge-01', reachability: 'down', down_since: '2026-03-10 11:30:00' }),
      ],
      NOW,
    );
    expect(rows.map((r) => [downDeviceName(r), r.kind])).toEqual([
      ['edge-01', 'down'],
      ['dist-01', 'down'],
      ['lone-01', 'failing'],
      ['acc-01', 'unreachable'],
    ]);
  });

  it('reads the outage start as UTC and counts the devices behind a root cause', () => {
    const [root, behind] = downDevices(
      [
        device({ host_id: 1, hostname: 'dist-01', reachability: 'down', down_since: '2026-03-10 09:46:00' }),
        device({ host_id: 2, hostname: 'acc-01', reachability: 'unreachable', unreachable_behind: ['dist-01'], down_since: '2026-03-10 09:48:00' }),
        device({ host_id: 3, hostname: 'acc-02', reachability: 'unreachable', unreachable_behind: ['dist-01'], down_since: '2026-03-10 09:48:00' }),
      ],
      NOW,
    );
    expect(root.downSeconds).toBe(2 * 3600 + 14 * 60);
    expect(root.dependents).toBe(2);
    expect(describeDownDevice(root)).toBe('Down for 2h 14m; 2 devices behind it');
    expect(describeDownDevice(behind)).toBe('Unreachable behind dist-01 for 2h 12m');
  });

  it('describes a failed poll, and a device behind a host the user may not see', () => {
    const [failing, hidden] = downDevices(
      [
        device({ host_id: 1, ip_address: '192.0.2.7' }),
        device({ host_id: 2, hostname: 'acc-03', reachability: 'unreachable', unreachable_behind: [] }),
      ],
      NOW,
    );
    expect(downDeviceName(failing)).toBe('192.0.2.7');
    expect(describeDownDevice(failing)).toBe('Last poll failed');
    expect(hidden.downSeconds).toBeNull();
    expect(describeDownDevice(hidden)).toBe('Unreachable');
  });

  it('never shows a negative duration when the clocks disagree', () => {
    const [row] = downDevices([device({ host_id: 1, reachability: 'down', down_since: '2026-03-10 12:05:00' })], NOW);
    expect(row.downSeconds).toBe(0);
    expect(describeDownDevice(row)).toBe('Down for 0m');
  });
});

describe('downDeviceSummaryItems', () => {
  it('names a root cause with the devices behind it, and not those devices', () => {
    const rows = downDevices(
      [
        device({ host_id: 1, hostname: 'acc-01', reachability: 'unreachable', unreachable_behind: ['dist-01'] }),
        device({ host_id: 2, hostname: 'acc-02', reachability: 'unreachable', unreachable_behind: ['dist-01'] }),
        device({ host_id: 3, hostname: 'dist-01', reachability: 'down' }),
        device({ host_id: 4, hostname: 'lone-01', reachability: '' }),
      ],
      NOW,
    );
    expect(downDeviceSummaryItems(rows)).toEqual(['dist-01 (2 devices behind it)', 'lone-01']);
  });

  it('names an unreachable device whose root cause is not listed', () => {
    // A caller limited to some groups gets no name for a root cause outside them.
    const rows = downDevices(
      [
        device({ host_id: 1, hostname: 'acc-01', reachability: 'unreachable', unreachable_behind: [] }),
        device({ host_id: 2, hostname: 'acc-02', reachability: 'unreachable', unreachable_behind: ['dist-09'] }),
      ],
      NOW,
    );
    expect(downDeviceSummaryItems(rows)).toEqual(['acc-01', 'acc-02']);
  });

  it('matches a root cause that has no hostname by its address', () => {
    const rows = downDevices(
      [
        device({ host_id: 1, hostname: 'acc-01', reachability: 'unreachable', unreachable_behind: ['192.0.2.10'] }),
        device({ host_id: 2, ip_address: '192.0.2.10', reachability: 'down' }),
      ],
      NOW,
    );
    expect(downDeviceSummaryItems(rows)).toEqual(['192.0.2.10 (1 device behind it)']);
  });
});

describe('leastAvailable', () => {
  const host = (host_id: number, hostname: string, uptime_pct: number | null): AvailabilityHost => ({
    host_id,
    hostname,
    uptime_pct,
  });

  it('keeps only hosts that were down, worst first, up to the limit', () => {
    const hosts = [
      host(1, 'core-01', 100),
      host(2, 'acc-02', 99.5),
      host(3, 'acc-01', 99.5),
      host(4, 'edge-01', 42),
      host(5, 'new-01', null),
    ];
    expect(leastAvailable(hosts, 5).map((h) => h.hostname)).toEqual(['edge-01', 'acc-01', 'acc-02']);
    expect(leastAvailable(hosts, 1).map((h) => h.hostname)).toEqual(['edge-01']);
  });

  it('is empty without a summary', () => {
    expect(leastAvailable(undefined, 5)).toEqual([]);
  });
});
