import { useState } from 'react';

import { useMerakiAlerts } from '@/api/merakiAlerts';

import { AlertFeedPanel } from './AlertFeedPanel';
import { merakiAlertRow } from './alertFeed';
import { useAlertFeedFilter } from './useAlertFeedFilter';

/**
 * Meraki alerts from the assurance-alert poll and the webhook receiver,
 * deduplicated across both. Raised on the server like other monitoring
 * alerts; the poll and webhook settings and Poll Now are under Monitoring >
 * Configure > Rules (Kind: Vendor alert feeds).
 */
export function MerakiAlertsPanel() {
  const [includeResolved, setIncludeResolved] = useState(false);
  const { filter, setFilter, params } = useAlertFeedFilter();
  const alerts = useMerakiAlerts(includeResolved, params);

  return (
    <AlertFeedPanel
      title="Meraki alerts"
      description={
        'Alerts from the Meraki dashboard, polled every minute and, when the webhook receiver is set up, pushed as ' +
        'they happen. The same alert from both paths is one row; it closes when Meraki resolves it.'
      }
      what="Meraki alerts"
      emptyText="No Meraki alerts - add a Meraki organization with an API key under Topology."
      rows={alerts.data?.alerts.map(merakiAlertRow)}
      total={alerts.data?.total}
      sources={alerts.data?.sources}
      filter={filter}
      onFilterChange={setFilter}
      query={alerts}
      includeResolved={includeResolved}
      onIncludeResolved={setIncludeResolved}
    />
  );
}
