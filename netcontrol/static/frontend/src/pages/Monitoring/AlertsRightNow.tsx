// Monitoring > Alerts, above the alert list: what is wrong at this moment,
// whether or not it raised an alert. The monitoring rows of the Dashboard's
// Needs attention card (devices unreachable or critical, interfaces down,
// down or degraded on integrations), from the same data and the same code
// (monitoringIssues), so the two pages cannot disagree. Renders nothing when
// nothing is wrong, while the summary loads or when it cannot load: the
// alert list below speaks for itself.

import { useMemo } from 'react';

import { useAuthStatus } from '@/api/auth';
import { useDashboard } from '@/api/dashboard';
import { IssueList } from '@/components/IssueList';
import { canUseFeature } from '@/lib/tabGating';
import { monitoringIssues } from '@/pages/Dashboard/criticalIssues';

export function AlertsRightNow() {
  const { data: auth } = useAuthStatus();
  // The summary is the Dashboard's (GET /api/dashboard, the dashboard
  // feature); its device and integration parts need monitoring, which this
  // page has. Without the dashboard feature it is not requested.
  const dashboard = useDashboard(canUseFeature('dashboard', auth));
  const data = dashboard.data;
  const issues = useMemo(
    () =>
      data
        ? monitoringIssues(data.device_health ?? [], data.topology, data.monitoring?.interface_down_alert_scope)
        : [],
    [data],
  );
  if (issues.length === 0) return null;

  return (
    <section className="card card-sm dashboard-issues" aria-label="Right now">
      <div className="dashboard-issues-header">
        <strong>Right now</strong>
        <span className="text-muted">
          {issues.length === 1 ? '1 issue' : `${issues.length} issues`} from the latest polls and collections
        </span>
      </div>
      <IssueList issues={issues} />
    </section>
  );
}
