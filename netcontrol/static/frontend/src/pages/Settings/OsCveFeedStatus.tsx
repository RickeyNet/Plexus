import { useOsCveFeeds, useSetOsCveFeedsEnabled, useSyncOsCveFeeds } from '@/api/osCveFeeds';
import { Badge } from '@/components/Badge';
import { BusyButton } from '@/components/BusyButton';
import { Callout } from '@/components/Callout';
import { DataTable } from '@/components/DataTable';
import { GuideLink } from '@/components/GuideLink';
import { LoadingState } from '@/components/LoadingState';
import { QueryError } from '@/components/QueryError';
import { formatBackendDateTime } from '@/lib/datetime';
import { feedState, sandboxState, visibleFeeds } from '@/lib/osCveFeeds';

import { CheckboxField } from './FormFields';

/**
 * The vendor security feeds of the Linux package and Windows build CVE checks
 * (docs/os-cve-feeds.md): which are wanted, when each was downloaded, the
 * last error, the download switch and a sync now. Shared by the Ubuntu host
 * monitor and the server agent sections.
 */
export function OsCveFeedStatus() {
  const query = useOsCveFeeds();
  const toggle = useSetOsCveFeedsEnabled();
  const sync = useSyncOsCveFeeds();
  const data = query.data;
  const rows = data ? visibleFeeds(data.feeds) : [];
  return (
    <div className="stack stack-sm" role="group" aria-label="Package CVE feeds">
      <h4>Package CVE feeds</h4>
      <p>
        Plexus checks reported Linux packages and Windows builds against each vendor&apos;s security data.{' '}
        <GuideLink guide="Linux-Package-CVE-Feeds">How the feeds are downloaded and checked</GuideLink>
      </p>
      {query.isError && !data && <QueryError what="package CVE feeds" query={query} />}
      {!data && !query.isError && <LoadingState />}
      {toggle.isError && <QueryError what="the feed download setting" error={toggle.error} onRetry={() => toggle.reset()} />}
      {sync.isError && <Callout tone="danger">The sync could not start: {(sync.error as Error).message}</Callout>}
      {data && (
        <>
          <CheckboxField
            label="Download vendor security feeds"
            checked={data.enabled}
            disabled={toggle.isPending}
            onChange={(enabled) => toggle.mutate(enabled)}
            help={data.enabled
              ? `Wanted feeds are refreshed every ${data.refresh_hours} hours; a feed older than ${data.max_age_hours} hours is not used.`
              : 'Off: package CVEs show as turned off on every host.'}
          />
          <p>
            Feed parser sandbox:{' '}
            <Badge tone={sandboxState(data.sandbox).tone}>{sandboxState(data.sandbox).text}</Badge>
          </p>
          {!rows.length && <p>No host has reported its packages yet, so no feed is downloaded.</p>}
          {!!rows.length && (
            <DataTable compact aria-label="Package CVE feeds">
              <thead><tr><th>Feed</th><th>State</th><th>Downloaded</th><th>Last attempt</th><th>CVE entries</th><th>Error</th></tr></thead>
              <tbody>{rows.map((feed) => {
                const state = feedState(feed);
                return (
                  <tr key={feed.feed}>
                    <td>{feed.label}{!feed.wanted && <> <Badge size="sm">No host</Badge></>}</td>
                    <td><Badge tone={state.tone}>{state.label}</Badge></td>
                    <td>{feed.fetched_at ? formatBackendDateTime(feed.fetched_at) : 'Never'}</td>
                    <td>{feed.attempted_at ? formatBackendDateTime(feed.attempted_at) : 'Never'}</td>
                    <td>{feed.definitions.toLocaleString()}{feed.rejected > 0 && ` (${feed.rejected.toLocaleString()} rejected)`}</td>
                    <td>{feed.error || '-'}</td>
                  </tr>
                );
              })}</tbody>
            </DataTable>
          )}
          <div className="toolbar">
            <BusyButton
              className="btn btn-sm btn-secondary"
              busy={sync.isPending || data.running}
              busyLabel="Syncing…"
              disabled={!data.enabled || !rows.some((feed) => feed.wanted)}
              onClick={() => sync.mutate()}
            >
              Sync feeds now
            </BusyButton>
          </div>
        </>
      )}
    </div>
  );
}
