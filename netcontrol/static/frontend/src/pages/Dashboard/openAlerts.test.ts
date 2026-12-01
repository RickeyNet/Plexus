import { describe, expect, it } from 'vitest';

import type { DashboardAlert } from '@/api/dashboard';

import { isCriticalAlert, withoutAcknowledged } from './openAlerts';

const alerts: DashboardAlert[] = [
  { id: 1, severity: 'critical', hostname: 'core-01', message: 'Host is down' },
  { id: 2, severity: 'warning', hostname: 'acc-01', message: 'CPU 82%' },
  { id: 3, severity: 'Error', hostname: 'edge-01', message: 'Packet loss 60%' },
];

describe('isCriticalAlert', () => {
  it('counts critical and error, in any case', () => {
    expect(alerts.map(isCriticalAlert)).toEqual([true, false, true]);
    expect(isCriticalAlert({})).toBe(false);
  });
});

describe('withoutAcknowledged', () => {
  it('returns everything when nothing was acknowledged here', () => {
    expect(withoutAcknowledged(alerts, 5, new Set())).toEqual({ alerts, criticalCount: 5 });
  });

  it('drops an acknowledged alert and lowers the critical count for a critical one', () => {
    const open = withoutAcknowledged(alerts, 5, new Set([1]));
    expect(open.alerts.map((a) => a.id)).toEqual([2, 3]);
    expect(open.criticalCount).toBe(4);
  });

  it('leaves the critical count alone for a warning', () => {
    expect(withoutAcknowledged(alerts, 5, new Set([2])).criticalCount).toBe(5);
  });

  it('does not lower the count for an alert the server no longer lists', () => {
    const open = withoutAcknowledged(alerts.slice(1), 1, new Set([1]));
    expect(open.alerts.map((a) => a.id)).toEqual([2, 3]);
    expect(open.criticalCount).toBe(1);
  });

  it('never goes below zero and keeps a missing count missing', () => {
    expect(withoutAcknowledged(alerts, 0, new Set([1, 3])).criticalCount).toBe(0);
    expect(withoutAcknowledged(alerts, undefined, new Set([1])).criticalCount).toBeUndefined();
  });

  it('keeps an alert that has no id', () => {
    const noId: DashboardAlert[] = [{ severity: 'critical', hostname: 'core-02' }];
    expect(withoutAcknowledged(noId, 1, new Set([1]))).toEqual({ alerts: noId, criticalCount: 1 });
  });
});
