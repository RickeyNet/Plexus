import { useState } from 'react';

import { useVendorAlerts } from '@/api/vendorAlerts';

import { AlertFeedPanel } from './AlertFeedPanel';
import { vendorAlertRow } from './alertFeed';
import { useAlertFeedFilter } from './useAlertFeedFilter';
import { vendorAlertFeedText } from './vendorAlertFeeds';

/**
 * The alerts of one vendor alert feed (the Cato events feed, AWS, Azure),
 * raised on the server and closed by their recovery or the next complete
 * read. The words of each feed are in ``vendorAlertFeeds``; its settings and
 * Poll Now are under Monitoring > Configure > Rules (Kind: Vendor alert feeds).
 */
export function VendorAlertsPanel({ provider }: { provider: string }) {
  const [includeResolved, setIncludeResolved] = useState(false);
  const { filter, setFilter, params } = useAlertFeedFilter();
  const alerts = useVendorAlerts(provider, includeResolved, params);
  const text = vendorAlertFeedText(provider);

  return (
    <AlertFeedPanel
      title={text.title}
      description={text.description}
      what={text.title}
      emptyText={text.emptyText}
      rows={alerts.data?.alerts.map(vendorAlertRow)}
      total={alerts.data?.total}
      sources={alerts.data?.sources}
      filter={filter}
      onFilterChange={setFilter}
      query={alerts}
      includeResolved={includeResolved}
      onIncludeResolved={setIncludeResolved}
      subjectHeading={text.subjectHeading}
      sourceHeading={text.sourceHeading}
      viaHeading={text.viaHeading}
    />
  );
}
