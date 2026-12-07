import { useEffect, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';

import { DASHBOARD_REFRESH_MS } from '@/api/dashboard';
import { Badge } from '@/components/Badge';
import { BusyButton } from '@/components/BusyButton';
import { formatBackendTimestamp, formatRelativeTime } from '@/lib/datetime';

import { dashboardFreshness } from './helpers';

/** How often the "Updated ..." text is redrawn. */
const TICK_MS = 15_000;

interface Props {
  /** When the summary was last fetched (TanStack `dataUpdatedAt`; 0 for never). */
  updatedAt: number;
  /** The last refresh failed: the page shows the data it had before. */
  refreshFailed: boolean;
}

/**
 * "Updated 2m ago" and a Refresh button in the header. A failed refresh
 * keeps the page as it was, so without this an outage of the server would
 * look like a quiet network: the text turns into a warning when the last
 * refresh failed or the data is older than two refreshes.
 */
export function DataFreshness({ updatedAt, refreshFailed }: Props) {
  const qc = useQueryClient();
  // Busy only for a click: the automatic refresh does not spin the button.
  const [refreshing, setRefreshing] = useState(false);
  async function refresh() {
    setRefreshing(true);
    try {
      // Every query this page shows: the summary, the sources and each panel.
      await qc.refetchQueries({ type: 'active' });
    } finally {
      setRefreshing(false);
    }
  }
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), TICK_MS);
    return () => window.clearInterval(timer);
  }, []);
  // A fetch that just landed is newer than the last tick.
  const at = Math.max(now, updatedAt);
  const state = dashboardFreshness(updatedAt, at, refreshFailed, DASHBOARD_REFRESH_MS);
  const age = updatedAt > 0 ? formatRelativeTime(updatedAt, at) : null;
  const title = updatedAt > 0 ? `Data from ${formatBackendTimestamp(updatedAt)}` : undefined;

  return (
    <>
      <span role="status" title={title} style={{ fontSize: '0.8rem' }}>
        {state === 'fresh' ? (
          age && <span className="text-muted">Updated {age}</span>
        ) : (
          <Badge tone="warning" size="sm">
            {state === 'failed' ? 'Refresh failed' : 'Out of date'}
            {age ? `: data from ${age}` : ''}
          </Badge>
        )}
      </span>
      <BusyButton
        className="btn btn-sm btn-secondary"
        busy={refreshing}
        title="Reload every panel now"
        onClick={() => void refresh()}
      >
        Refresh
      </BusyButton>
    </>
  );
}
