import { useIsAdmin } from '@/api/auth';
import { useDhcpSyncConfig, useUpdateDhcpSyncConfig } from '@/api/ipam';
import { QueryError } from '@/components/QueryError';

import { SyncScheduleBar } from './SyncScheduleBar';

/** The DHCP server sync schedule. Admins change it; everyone else sees it. */
export function DhcpSyncSchedule() {
  const query = useDhcpSyncConfig();
  const update = useUpdateDhcpSyncConfig();
  const isAdmin = useIsAdmin();
  if (query.isError && query.data === undefined) {
    return <QueryError what="DHCP sync schedule" query={query} />;
  }
  const config = query.data?.config;
  if (!config) return null;
  return (
    <div style={{ marginBottom: '0.75rem' }}>
      <SyncScheduleBar
        key={`${config.enabled}-${config.interval_seconds}`}
        config={config}
        update={update}
        canEdit={isAdmin}
      />
    </div>
  );
}
