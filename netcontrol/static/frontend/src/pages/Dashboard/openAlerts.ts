import type { DashboardAlert } from '@/api/dashboard';

// The open alerts the Dashboard shows, after the user acknowledged some of
// them here. The server keeps the dashboard summary for a few seconds, so an
// acknowledged alert can come back in the next answer; the page leaves it
// out until the server does. Pure, so it is unit tested (openAlerts.test.ts).

/** The severities the Needs attention banner counts as critical alerts. */
export function isCriticalAlert(alert: DashboardAlert): boolean {
  const severity = (alert.severity ?? '').toLowerCase();
  return severity === 'critical' || severity === 'error';
}

export interface OpenAlerts {
  alerts: DashboardAlert[];
  /** Every critical open alert, or undefined when the server gave no count. */
  criticalCount: number | undefined;
  /** Every open alert, or undefined when the server gave no count. */
  totalCount: number | undefined;
}

/**
 * `alerts` and the server's counts (the critical ones, and all of them)
 * without the alerts acknowledged on this page. Only an acknowledged alert
 * that is still listed lowers a count: once the server leaves it out, its
 * counts no longer include it.
 */
export function withoutAcknowledged(
  alerts: readonly DashboardAlert[],
  criticalCount: number | undefined,
  acknowledged: ReadonlySet<number>,
  totalCount?: number,
): OpenAlerts {
  if (acknowledged.size === 0) return { alerts: [...alerts], criticalCount, totalCount };
  const kept: DashboardAlert[] = [];
  let hidden = 0;
  let hiddenCritical = 0;
  for (const alert of alerts) {
    if (alert.id != null && acknowledged.has(alert.id)) {
      hidden++;
      if (isCriticalAlert(alert)) hiddenCritical++;
    } else {
      kept.push(alert);
    }
  }
  return {
    alerts: kept,
    criticalCount: criticalCount == null ? undefined : Math.max(0, criticalCount - hiddenCritical),
    totalCount: totalCount == null ? undefined : Math.max(0, totalCount - hidden),
  };
}

/** Alert rows of the Dashboard's Active Alerts card; the rest are in Monitoring > Alerts. */
export const ALERT_ROWS = 20;

/**
 * How many open alerts there are when the card cannot list them all, for its
 * "View all" link; null when every one is listed. `totalCount` is the
 * server's count: `alerts` holds only the newest.
 */
export function alertsBeyondCard(alerts: readonly DashboardAlert[], totalCount: number | undefined): number | null {
  const total = Math.max(totalCount ?? 0, alerts.length);
  return total > ALERT_ROWS ? total : null;
}
