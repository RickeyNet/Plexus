import { Link } from 'react-router';

import { dashboardHeadline } from './headline';
import type { DeviceHealth } from '@/api/dashboard';

interface Props {
  /** True while the dashboard data is still loading. */
  loading?: boolean;
  devices?: readonly DeviceHealth[];
  criticalAlertCount?: number;
  /** The user may open Monitoring, where the Show devices button leads. */
  canOpenDevices?: boolean;
}

/** The new interface's one-sentence Dashboard opener; the page shows it only with the switch on. */
export function DashboardHeadline({ loading = false, devices = [], criticalAlertCount = 0, canOpenDevices = true }: Props) {
  if (loading) {
    return <div className="skeleton dashboard-headline-skeleton" aria-hidden="true" data-testid="dashboard-headline-loading" />;
  }
  const headline = dashboardHeadline(devices, criticalAlertCount, canOpenDevices);
  if (!headline) return null;
  return (
    <section
      className={`dashboard-headline${headline.attention ? '' : ' dashboard-headline-clear'}`}
      aria-label="Dashboard summary"
    >
      <p className="dashboard-headline-text" role="status">
        {headline.text}
      </p>
      {headline.action && (
        <Link className="btn btn-primary" to={headline.action.to}>
          {headline.action.label}
        </Link>
      )}
    </section>
  );
}
