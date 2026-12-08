import { useState } from 'react';

import type { AlertFeedParams } from '@/api/vendorAlerts';
import { useDebouncedValue } from '@/lib/useDebouncedValue';

import { EMPTY_FEED_FILTER, feedServerParams, type AlertFeedFilter } from './alertFeed';

/**
 * The toolbar of an alert feed panel, shared by the Meraki and the vendor
 * feed panels: the filter the panel shows (it narrows the rows loaded at
 * once) and the parameters sent to the server, the search debounced so
 * typing does not send a request per keystroke.
 */
export function useAlertFeedFilter(): {
  filter: AlertFeedFilter;
  setFilter: (next: AlertFeedFilter) => void;
  params: AlertFeedParams;
} {
  const [filter, setFilter] = useState<AlertFeedFilter>(EMPTY_FEED_FILTER);
  const search = useDebouncedValue(filter.search);
  return { filter, setFilter, params: feedServerParams(filter, search) };
}
