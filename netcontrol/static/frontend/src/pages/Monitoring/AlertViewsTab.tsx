import { lazyNamed } from '@/lib/lazyNamed';

import { AlertsRightNow } from './AlertsRightNow';
import { AlertsTab } from './AlertsTab';
import { ALERTS_BASE, ALERT_VIEWS } from './monitoringTabs';
import { MonitoringSubTabs } from './MonitoringSubTabs';

// Alerts, the first sub-tab, ships with the tab; Vendor alerts is its own
// chunk, fetched when first opened.
const VendorAlertsTab = lazyNamed(() => import('./VendorAlertsTab'), 'VendorAlertsTab');

/**
 * Monitoring -> Alerts, the one place for what is wrong: what is down right
 * now and the alerts raised on inventory devices (/monitoring/alerts), and
 * the alerts the vendors report themselves (/monitoring/alerts/vendor).
 */
export function AlertViewsTab() {
  return (
    <MonitoringSubTabs base={ALERTS_BASE} tabs={ALERT_VIEWS} aria-label="Alert views">
      {(view) => (
        <>
          {view === 'alerts' && (
            <div className="stack stack-sm">
              <AlertsRightNow />
              <AlertsTab />
            </div>
          )}
          {view === 'vendor' && <VendorAlertsTab />}
        </>
      )}
    </MonitoringSubTabs>
  );
}
