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
}

/**
 * `alerts` and the server's critical count without the alerts acknowledged
 * on this page. Only an acknowledged alert that is still listed lowers the
 * count: once the server leaves it out, its count no longer includes it.
 */
export function withoutAcknowledged(
  alerts: readonly DashboardAlert[],
  criticalCount: number | undefined,
  acknowledged: ReadonlySet<number>,
): OpenAlerts {
  if (acknowledged.size === 0) return { alerts: [...alerts], criticalCount };
  const kept: DashboardAlert[] = [];
  let hiddenCritical = 0;
  for (const alert of alerts) {
    if (alert.id != null && acknowledged.has(alert.id)) {
      if (isCriticalAlert(alert)) hiddenCritical++;
    } else {
      kept.push(alert);
    }
  }
  return {
    alerts: kept,
    criticalCount: criticalCount == null ? undefined : Math.max(0, criticalCount - hiddenCritical),
  };
}
