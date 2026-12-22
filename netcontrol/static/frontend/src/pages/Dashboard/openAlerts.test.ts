import { describe, expect, it } from 'vitest';

import type { DashboardAlert } from '@/api/dashboard';

import { ALERT_ROWS, alertsBeyondCard, isCriticalAlert, withoutAcknowledged } from './openAlerts';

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

  it('lowers the count of all open alerts for each acknowledged alert still listed', () => {
    expect(withoutAcknowledged(alerts, 5, new Set(), 40).totalCount).toBe(40);
    expect(withoutAcknowledged(alerts, 5, new Set([1, 2]), 40).totalCount).toBe(38);
    expect(withoutAcknowledged(alerts.slice(1), 1, new Set([1]), 40).totalCount).toBe(40);
    expect(withoutAcknowledged(alerts, 5, new Set([1]), 0).totalCount).toBe(0);
    expect(withoutAcknowledged(alerts, 5, new Set([1])).totalCount).toBeUndefined();
  });

  it('keeps an alert that has no id', () => {
    const noId: DashboardAlert[] = [{ severity: 'critical', hostname: 'core-02' }];
    expect(withoutAcknowledged(noId, 1, new Set([1]))).toEqual({ alerts: noId, criticalCount: 1 });
  });
});

describe('alertsBeyondCard', () => {
  const many = (n: number): DashboardAlert[] => Array.from({ length: n }, (_, i) => ({ id: i + 1 }));

  it('is null while the card lists every open alert', () => {
    expect(alertsBeyondCard([], undefined)).toBeNull();
    expect(alertsBeyondCard(alerts, 3)).toBeNull();
    expect(alertsBeyondCard(many(ALERT_ROWS), ALERT_ROWS)).toBeNull();
  });

  it('gives the count of all open alerts once there are more than the card lists', () => {
    expect(alertsBeyondCard(many(ALERT_ROWS + 1), ALERT_ROWS + 1)).toBe(ALERT_ROWS + 1);
    // The server lists the newest 50 and counts every one.
    expect(alertsBeyondCard(many(50), 1234)).toBe(1234);
  });

  it('goes by the alerts listed when the server gave no count, or a lower one', () => {
    expect(alertsBeyondCard(many(50), undefined)).toBe(50);
    expect(alertsBeyondCard(many(50), 30)).toBe(50);
  });
});
