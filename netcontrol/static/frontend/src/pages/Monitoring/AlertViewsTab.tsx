import { AlertsRightNow } from './AlertsRightNow';
import { AlertsTab } from './AlertsTab';
import { IncidentsPanel } from './IncidentsPanel';
import { ALERTS_NOTE } from './monitoringTabs';

/**
 * Monitoring -> Alerts (/monitoring/alerts), the one place for what is
 * wrong: what is down right now, the incidents (alerts of one event on one
 * line, each with its own page), then one list of every alert, the vendor
 * feeds' and the Cato checks' included, narrowed by its Source filter. The
 * old Vendor alerts sub-tab (/monitoring/alerts/vendor) redirects here; the
 * feed settings and Poll / Run buttons are under Configure > Rules (Kind: Vendor alert feeds).
 */
export function AlertViewsTab() {
  return (
    <div className="stack stack-sm">
      <p className="text-muted" style={{ margin: 0, fontSize: 'var(--text-sm)' }}>
        {ALERTS_NOTE}
      </p>
      <AlertsRightNow />
      <IncidentsPanel />
      <AlertsTab />
    </div>
  );
}
