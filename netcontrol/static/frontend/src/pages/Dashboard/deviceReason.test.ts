import { describe, expect, it } from 'vitest';

import type { DeviceHealth } from '@/api/dashboard';
import type { HealthReason } from '@/api/monitoring';

import { deviceWhy } from './deviceReason';

// Invented devices.
const REASON: HealthReason = {
  kind: 'interface_down',
  severity: 'warning',
  since: null,
  message: 'Interface Gi0/2 is down',
  subject: { type: 'interface', id: null, name: 'Gi0/2' },
  alert_id: null,
  alert_type: '',
  metric: '',
  value: null,
  threshold: null,
  rule_id: null,
  rule_name: '',
  acknowledged: false,
};

describe('deviceWhy', () => {
  it("puts the server's top reason first", () => {
    const d: DeviceHealth = {
      host_id: 1,
      poll_status: 'ok',
      cpu_percent: 97,
      health: { state: 'warning', top_reason: REASON, reason_count: 1, alerts_open: 0, alerts_acked: 0, suppressed: false, maintenance: false },
    };
    expect(deviceWhy(d)).toMatch(/^Interface Gi0\/2 is down/);
  });

  it('says a failed poll, and the values over their thresholds', () => {
    expect(deviceWhy({ host_id: 2, poll_status: 'error' })).toBe('Last poll failed');
    expect(deviceWhy({ host_id: 3, poll_status: 'ok', cpu_percent: 80, memory_percent: 96, if_down_count: 2 })).toBe(
      'CPU 80% (warning from 75%), Memory 96% (critical from 95%), 2 interfaces down',
    );
  });

  it('is empty for a healthy device', () => {
    expect(deviceWhy({ host_id: 4, poll_status: 'ok', cpu_percent: 10 })).toBe('');
  });
});
